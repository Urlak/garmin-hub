"""Atomic builder and writer for data/garmin.json (schema v1)."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from garmin_hub.analytics import (
    _normalize_pr_sport,
    build_day_energy_timeline,
    build_nocturnal_hr_curve,
    compute_active_minutes,
    compute_activity_detail_deltas,
    compute_acwr,
    compute_baselines,
    compute_cardio_and_load,
    compute_daily_acwr_series,
    compute_daily_load_target,
    compute_daily_pmc_series,
    compute_daily_readiness_series,
    compute_daily_status,
    compute_daily_weight_ema_series,
    compute_data_coverage,
    compute_health_signals,
    compute_pmc,
    compute_readiness,
    compute_sleep_intelligence,
    compute_sleep_schedule_7d,
    compute_weight_analytics,
    enrich_activity,
    has_core_daily_metrics,
    parse_activity_detail,
    parse_fitness_age_levers,
    parse_hr_profile,
    parse_hr_zone_bounds,
    parse_user_profile,
    select_latest_vo2_max,
    vo2_max_norms,
)
from garmin_hub.db import (
    get_activity_detail,
    get_sync_state,
    get_user_tz_offset_minutes,
    list_service_events,
    user_today,
)

SCHEMA_VERSION = 1
KEY_WARNING_DAYS = 30

DAILY_SERIES_FIELDS = (
    "date_iso",
    "steps",
    "step_goal",
    "distance_m",
    "active_kcal",
    "resting_hr",
    "min_hr",
    "max_hr",
    "body_battery_high",
    "body_battery_low",
    "body_battery_latest",
    "body_battery_charged",
    "body_battery_drained",
    "stress_avg",
    "sleep_seconds",
    "deep_sleep_seconds",
    "light_sleep_seconds",
    "rem_sleep_seconds",
    "awake_sleep_seconds",
    "sleep_score",
    "sleep_start_ts",
    "sleep_end_ts",
    "hrv_last_night",
    "hrv_weekly_avg",
    "hrv_status",
    "spo2_avg",
    "floors_ascended",
    "floors_descended",
    "floors_goal",
    "intensity_moderate_min",
    "intensity_vigorous_min",
    "intensity_goal_min",
    "weight_kg",
    "respiration_avg",
    "spo2_min",
    "stress_rest_pct",
    "stress_high_pct",
    "sleep_need_min",
    "next_sleep_need_min",
    "sleep_avg_hr",
    "sleep_avg_stress",
    "sleep_awake_count",
    "sleep_nap_seconds",
    "breathing_disruption",
    "hrv_baseline_low",
    "hrv_baseline_upper",
    "hrv_5min_high",
    "total_kcal",
    "resting_kcal",
    "wear_hours",
    "sleep_need_factors_json",
    "sleep_score_qualifiers_json",
    "bb_events_json",
    "hr_dip_pct",
    "hr_nadir_ts",
    "hr_nadir_offset_pct",
)

ACTIVITY_SNAPSHOT_FIELDS = (
    "activity_id",
    "date_iso",
    "start_time_local",
    "activity_type",
    "name",
    "duration_s",
    "distance_m",
    "avg_hr",
    "max_hr",
    "calories",
    "elevation_gain_m",
    "vo2_max",
    "training_load",
    "aerobic_te",
    "anaerobic_te",
    "diff_body_battery",
)


def _utc_now(now: dt.datetime | None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.UTC)
    return now if now.tzinfo is not None else now.replace(tzinfo=dt.UTC)


def _to_iso_z(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.UTC)


def _compute_key_expiry(expires_at: str, today: dt.date) -> tuple[str | None, int | None, bool]:
    cleaned = expires_at.strip()
    if not cleaned or cleaned.upper() == "YYYY-MM-DD":
        return None, None, False
    try:
        expiry_date = dt.date.fromisoformat(cleaned[:10])
    except ValueError:
        return cleaned, None, False
    days_left = (expiry_date - today).days
    return expiry_date.isoformat(), days_left, days_left < KEY_WARNING_DAYS


def _load_latest_llm_brief(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT created_at, model, summary_json
        FROM llm_runs
        WHERE status = 'ok' AND summary_json IS NOT NULL
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    try:
        parsed = json.loads(row["summary_json"])
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return {
        "created_at": row["created_at"],
        "model": row["model"],
        **parsed,
    }


def _load_latest_raw_json(conn: sqlite3.Connection, endpoint: str) -> Any | None:
    row = conn.execute(
        "SELECT payload_json FROM raw_snapshots WHERE endpoint = ? ORDER BY fetched_at DESC LIMIT 1",
        (endpoint,),
    ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row["payload_json"])
    except (TypeError, json.JSONDecodeError):
        return None


def load_hr_zone_bounds(conn: sqlite3.Connection) -> dict[int, dict[str, int]]:
    """Load personal HR zone bpm bounds from latest heart_rate_zones raw snapshot (empty dict if absent)."""
    return parse_hr_zone_bounds(_load_latest_raw_json(conn, "heart_rate_zones"))


def load_weight_goal_kg(conn: sqlite3.Connection, state: dict[str, str] | None = None) -> float | None:
    raw = (state if state is not None else get_sync_state(conn)).get("weight_goal_kg")
    if not raw:
        return None
    try:
        val = float(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def _tz_offset_from_hr_payload(hr_payload: Mapping[str, Any]) -> int | None:
    loc_raw = hr_payload.get("startTimestampLocal")
    gmt_raw = hr_payload.get("startTimestampGMT")
    if not (isinstance(loc_raw, str) and isinstance(gmt_raw, str)):
        return None
    try:
        loc_dt = dt.datetime.fromisoformat(loc_raw.strip().rstrip("Z")).replace(tzinfo=None)
        gmt_dt = dt.datetime.fromisoformat(gmt_raw.strip().rstrip("Z")).replace(tzinfo=None)
    except ValueError:
        return None
    minutes = round((loc_dt - gmt_dt).total_seconds() / 60.0)
    if not (-720 <= minutes <= 840) or minutes % 15 != 0:
        return None
    return int(minutes)


def _load_sleep_hr_curve(conn: sqlite3.Connection, sleep_intel: Mapping[str, Any]) -> dict[str, Any] | None:
    as_of = sleep_intel.get("as_of_date")
    start_ts = sleep_intel.get("sleep_start_ts")
    end_ts = sleep_intel.get("sleep_end_ts")
    if not (isinstance(as_of, str) and start_ts is not None and end_ts is not None):
        return None
    row = conn.execute(
        "SELECT payload_json FROM raw_snapshots WHERE endpoint = 'daily_heart_rate' AND date_iso = ?",
        (as_of,),
    ).fetchone()
    if row is None:
        return None
    try:
        hr_payload = json.loads(row["payload_json"])
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(hr_payload, Mapping):
        return None
    tz_offset = _tz_offset_from_hr_payload(hr_payload)
    if tz_offset is None:
        tz_offset = get_user_tz_offset_minutes(conn)
    return build_nocturnal_hr_curve(
        hr_payload.get("heartRateValues"),
        start_ts,
        end_ts,
        tz_offset_minutes=tz_offset,
        sleep_timestamps_are_local=True,
    )


def build_insights_bundle(
    conn: sqlite3.Connection,
    daily_dicts: list[dict[str, Any]],
    activity_rows: list[Any],
    *,
    today: dt.date,
    state: dict[str, str] | None = None,
    vo2_rows: Sequence[Mapping[str, Any]] | None = None,
    user_height_cm: float | None = None,
    user_birth_year: int | None = None,
    user_gender: str | None = None,
) -> tuple[dict[str, Any], float | None, dict[int, dict[str, int]]]:
    """Compute unified insights dict, optional target weight_kg, and HR zone bpm bounds."""
    hr_profile = parse_hr_profile(_load_latest_raw_json(conn, "heart_rate_zones"))
    hr_bounds = hr_profile["zones"]
    weight_goal_kg = load_weight_goal_kg(conn, state=state)
    fitness_age = parse_fitness_age_levers(_load_latest_raw_json(conn, "fitness_age"))
    user_profile = parse_user_profile(_load_latest_raw_json(conn, "user_profile"), today=today)
    if user_height_cm is not None or user_birth_year is not None or user_gender is not None:
        merged = (
            dict(user_profile)
            if user_profile is not None
            else {"gender": None, "height_cm": None, "age_years": None}
        )
        if user_height_cm is not None:
            merged["height_cm"] = round(float(user_height_cm), 1)
        if user_birth_year is not None:
            age_years = today.year - int(user_birth_year)
            if age_years > 0:
                merged["age_years"] = age_years
        if user_gender is not None:
            merged["gender"] = user_gender.strip().lower()
        user_profile = merged
    if hr_profile["max_hr_used"] is None and user_profile is not None:
        prof_age = user_profile.get("age_years")
        if prof_age is not None and float(prof_age) > 0:
            hr_profile = {
                **hr_profile,
                "max_hr_used": int(round(208.0 - 0.7 * float(prof_age))),
                "max_hr_source": "tanaka_est",
            }
    activity_dicts = [dict(r) for r in activity_rows]
    if vo2_rows is None:
        fetched_vo2 = conn.execute(
            """
            SELECT date_iso, vo2_max_running, vo2_max_cycling, vo2_max_generic
            FROM vo2_max_records
            ORDER BY date_iso DESC
            """
        ).fetchall()
        vo2_dicts = [dict(r) for r in fetched_vo2]
    else:
        vo2_dicts = [dict(r) for r in vo2_rows]
    sleep_intel = compute_sleep_intelligence(daily_dicts, today=today)
    sleep_intel["hr_curve"] = _load_sleep_hr_curve(conn, sleep_intel)
    sleep_intel["schedule_7d"] = compute_sleep_schedule_7d(daily_dicts, sleep_intel, today=today)
    insights = {
        "data_coverage": compute_data_coverage(daily_dicts, vo2_dicts, activity_dicts, today=today),
        "health_signals": compute_health_signals(daily_dicts, today=today),
        "sleep_intelligence": sleep_intel,
        "fitness_age": fitness_age,
        "cardio_load": compute_cardio_and_load(daily_dicts, activity_dicts, today=today, hr_zone_bounds=hr_bounds),
        "pmc": compute_pmc(activity_dicts, today=today),
        "hr_zones_profile": hr_bounds,
        "hr_profile": hr_profile,
        "user_profile": user_profile,
    }
    return insights, weight_goal_kg, hr_bounds


def _project_row(row: sqlite3.Row, fields: tuple[str, ...]) -> dict[str, Any]:
    return {key: row[key] for key in fields}


def refresh_snapshot_meta(
    payload: dict[str, Any],
    *,
    api_key_expires_at: str = "",
    stale_after_hours: float = 6.0,
    now: dt.datetime | None = None,
    today: dt.date | None = None,
    user_height_cm: float | None = None,
    user_birth_year: int | None = None,
    user_gender: str | None = None,
) -> dict[str, Any]:
    """Recompute staleness and API key expiry flags on a cached snapshot payload."""
    current_dt = _utc_now(now)
    meta = dict(payload.get("meta") or {})
    raw_offset = meta.get("user_tz_offset_minutes")
    if today is not None:
        target_today = today
    elif isinstance(raw_offset, int) and not isinstance(raw_offset, bool) and -720 <= raw_offset <= 840:
        target_today = current_dt.astimezone(dt.timezone(dt.timedelta(minutes=raw_offset))).date()
    else:
        target_today = dt.date.today() if now is None else current_dt.date()
    last_sync_dt = _parse_iso_utc(meta.get("last_sync_ok_at"))
    if last_sync_dt is None:
        meta["stale"] = True
        meta["stale_hours"] = None
    else:
        stale_hours = round(max(0.0, (current_dt - last_sync_dt).total_seconds() / 3600.0), 2)
        meta["stale_hours"] = stale_hours
        meta["stale"] = stale_hours > stale_after_hours

    expires_iso, days_left, key_warning = _compute_key_expiry(
        api_key_expires_at or str(meta.get("api_key_expires_at") or ""),
        target_today,
    )
    meta["api_key_expires_at"] = expires_iso
    meta["api_key_days_left"] = days_left
    meta["api_key_warning"] = key_warning
    return {**payload, "meta": meta}


def build_snapshot(
    conn: sqlite3.Connection,
    *,
    api_key_expires_at: str = "",
    stale_after_hours: float = 6.0,
    now: dt.datetime | None = None,
    today: dt.date | None = None,
    user_height_cm: float | None = None,
    user_birth_year: int | None = None,
    user_gender: str | None = None,
) -> dict[str, Any]:
    """Build compact schema v1 garmin.json payload from local SQLite only."""
    current_dt = _utc_now(now)
    tz_offset = get_user_tz_offset_minutes(conn)
    if today is not None:
        target_today = today
    elif now is not None:
        target_today = (
            current_dt.astimezone(dt.timezone(dt.timedelta(minutes=tz_offset))).date()
            if tz_offset is not None
            else current_dt.date()
        )
    else:
        target_today = user_today(conn)
    state = get_sync_state(conn)

    last_sync_ok_at = state.get("last_sync_ok_at") or None
    last_attempt_at = state.get("last_attempt_at") or None
    last_error = state.get("last_error") or None

    last_sync_dt = _parse_iso_utc(last_sync_ok_at)
    if last_sync_dt is None:
        stale = True
        stale_hours: float | None = None
    else:
        stale_hours = round(max(0.0, (current_dt - last_sync_dt).total_seconds() / 3600.0), 2)
        stale = stale_hours > stale_after_hours

    expires_iso, days_left, key_warning = _compute_key_expiry(api_key_expires_at, target_today)

    earliest_90d = (target_today - dt.timedelta(days=89)).isoformat()
    acwr_load_start = (target_today - dt.timedelta(days=89 + 60)).isoformat()
    daily_rows = conn.execute(
        f"""
        SELECT {", ".join(DAILY_SERIES_FIELDS)}
        FROM daily_metrics
        WHERE date_iso >= ? AND date_iso <= ?
        ORDER BY date_iso ASC
        """,
        (earliest_90d, target_today.isoformat()),
    ).fetchall()
    daily_dicts = [_project_row(row, DAILY_SERIES_FIELDS) for row in daily_rows]

    vo2_rows = conn.execute(
        """
        SELECT date_iso, vo2_max_running, vo2_max_cycling, vo2_max_generic,
               fitness_age, achievable_fitness_age, source_endpoint
        FROM vo2_max_records
        ORDER BY date_iso DESC
        """
    ).fetchall()
    vo2_latest = select_latest_vo2_max([dict(row) for row in vo2_rows], today=target_today)

    activity_rows = conn.execute(
        f"""
        SELECT {", ".join(ACTIVITY_SNAPSHOT_FIELDS)}, raw_json
        FROM activities
        ORDER BY COALESCE(start_time_utc, start_time_local, date_iso) DESC
        LIMIT 10
        """
    ).fetchall()

    earliest_30d = (target_today - dt.timedelta(days=29)).isoformat()
    earliest_7d = (target_today - dt.timedelta(days=6)).isoformat()

    load_window_activities = conn.execute(
        """
        SELECT date_iso, activity_type, duration_s, distance_m, avg_hr, training_load, raw_json
        FROM activities
        WHERE date_iso >= ? AND date_iso <= ?
        """,
        (acwr_load_start, target_today.isoformat()),
    ).fetchall()
    load_dicts = [dict(row) for row in load_window_activities]

    insights, weight_goal_kg, hr_bounds = build_insights_bundle(
        conn,
        daily_dicts,
        load_dicts,
        today=target_today,
        state=state,
        vo2_rows=[dict(row) for row in vo2_rows],
        user_height_cm=user_height_cm,
        user_birth_year=user_birth_year,
        user_gender=user_gender,
    )
    if vo2_latest is not None:
        prof = insights.get("user_profile") or {}
        fa_age = (insights.get("fitness_age") or {}).get("chronological_age")
        norms = vo2_max_norms(
            vo2_latest.get("value"),
            gender=prof.get("gender"),
            age_years=prof.get("age_years") if prof.get("age_years") is not None else fa_age,
        )
        vo2_latest["category"] = norms["category"] if norms is not None else None
        vo2_latest["norms"] = norms
    recent_activities = [enrich_activity(dict(row), hr_zone_bounds=hr_bounds) for row in activity_rows]

    baselines = compute_baselines(daily_dicts, today=target_today)
    readiness_latest = compute_readiness(daily_dicts, load_dicts, today=target_today, baselines=baselines)
    acwr_latest = compute_acwr(load_dicts, today=target_today)
    pmc_latest = insights["pmc"]
    weight_latest = compute_weight_analytics(
        daily_dicts,
        today=target_today,
        goal_kg=weight_goal_kg,
        user_profile=insights.get("user_profile"),
    )

    date_keys = [str(r["date_iso"]) for r in daily_dicts]
    readiness_series = compute_daily_readiness_series(daily_dicts, load_dicts, baselines)
    acwr_series = compute_daily_acwr_series(load_dicts, date_keys)
    pmc_series = compute_daily_pmc_series(load_dicts, date_keys)
    weight_ema_series = compute_daily_weight_ema_series(daily_dicts)
    enriched_daily = [
        {
            **row,
            "active_minutes": compute_active_minutes(row),
            "readiness_est": readiness_series.get(str(row["date_iso"])),
            "acwr": acwr_series.get(str(row["date_iso"])),
            "ctl": pmc_series.get(str(row["date_iso"]), {}).get("ctl"),
            "atl": pmc_series.get(str(row["date_iso"]), {}).get("atl"),
            "tsb": pmc_series.get(str(row["date_iso"]), {}).get("tsb"),
            "weight_ema": weight_ema_series.get(str(row["date_iso"])),
        }
        for row in daily_dicts
    ]

    series_30d = [row for row in enriched_daily if row["date_iso"] >= earliest_30d]
    series_7d = [row for row in enriched_daily if row["date_iso"] >= earliest_7d]
    vo2_series = [
        {"date_iso": str(r["date_iso"]), "value": float(val)}
        for r in reversed(vo2_rows)
        if (val := r["vo2_max_generic"] if r["vo2_max_generic"] is not None else (r["vo2_max_running"] if r["vo2_max_running"] is not None else r["vo2_max_cycling"])) is not None
    ][-24:]

    core_daily = [row for row in enriched_daily if has_core_daily_metrics(row)]
    latest_daily = core_daily[-1] if core_daily else (enriched_daily[-1] if enriched_daily else None)
    today_summary: dict[str, Any] = dict(latest_daily) if latest_daily is not None else {}
    today_summary["vo2_max"] = vo2_latest
    today_summary["weight"] = weight_latest
    today_summary["readiness"] = readiness_latest
    today_summary["acwr"] = acwr_latest
    today_summary["pmc"] = pmc_latest
    today_summary["load_target"] = compute_daily_load_target(
        daily_dicts,
        load_dicts,
        readiness_latest,
        pmc_latest,
        today=target_today,
    )
    today_summary["daily_status"] = compute_daily_status(
        daily_dicts,
        acwr_latest,
        insights["sleep_intelligence"],
        insights["health_signals"],
        insights["data_coverage"],
        baselines,
        today=target_today,
    )
    fallback_bb_events = latest_daily.get("bb_events_json") if latest_daily is not None else None
    fallback_bb_date = str(latest_daily.get("date_iso") or "") if latest_daily is not None else None
    today_summary["energy_timeline"] = build_day_energy_timeline(
        _load_latest_raw_json(conn, "daily_body_battery"),
        fallback_bb_events,
        target_date_iso=target_today.isoformat(),
        fallback_date_iso=fallback_bb_date,
        tz_offset_minutes=tz_offset,
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "meta": {
            "generated_at": _to_iso_z(current_dt),
            "last_sync_ok_at": last_sync_ok_at,
            "last_attempt_at": last_attempt_at,
            "stale": stale,
            "stale_hours": stale_hours,
            "last_error": last_error,
            "api_key_expires_at": expires_iso,
            "api_key_days_left": days_left,
            "api_key_warning": key_warning,
            "user_tz_offset_minutes": tz_offset,
        },
        "today": today_summary,
        "baselines": baselines,
        "series": {
            "last_7d": series_7d,
            "last_30d": series_30d,
            "vo2": vo2_series,
        },
        "recent_activities": recent_activities,
        "insights": insights,
        "llm_brief": _load_latest_llm_brief(conn),
    }


def build_system_status(
    conn: sqlite3.Connection,
    *,
    api_key_expires_at: str = "",
    stale_after_hours: float = 6.0,
    sync_silent_after_hours: float = 3.0,
    event_limit: int = 20,
    event_level: str | None = None,
    now: dt.datetime | None = None,
    today: dt.date | None = None,
    user_height_cm: float | None = None,
    user_birth_year: int | None = None,
    user_gender: str | None = None,
) -> dict[str, Any]:
    """Build operational health diagnosis, API key expiry check, and recent service events."""
    current_dt = _utc_now(now)
    tz_offset = get_user_tz_offset_minutes(conn)
    if today is not None:
        target_today = today
    elif now is not None:
        target_today = (
            current_dt.astimezone(dt.timezone(dt.timedelta(minutes=tz_offset))).date()
            if tz_offset is not None
            else current_dt.date()
        )
    else:
        target_today = user_today(conn)

    state = get_sync_state(conn)
    last_sync_ok_at = state.get("last_sync_ok_at") or None
    last_attempt_at = state.get("last_attempt_at") or None
    last_error = state.get("last_error") or None

    last_sync_dt = _parse_iso_utc(last_sync_ok_at)
    if last_sync_dt is None:
        stale = True
        stale_hours: float | None = None
    else:
        stale_hours = round(max(0.0, (current_dt - last_sync_dt).total_seconds() / 3600.0), 2)
        stale = stale_hours > stale_after_hours

    last_attempt_dt = _parse_iso_utc(last_attempt_at)
    attempt_age_hours = (
        round(max(0.0, (current_dt - last_attempt_dt).total_seconds() / 3600.0), 2)
        if last_attempt_dt is not None
        else None
    )

    expires_iso, days_left, key_warning = _compute_key_expiry(api_key_expires_at, target_today)
    key_expired = days_left is not None and days_left <= 0

    llm_row = conn.execute(
        """
        SELECT id, created_at, provider, model, status, cost_usd, latency_ms, error_text
        FROM llm_runs
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    latest_llm = (
        {
            "id": int(llm_row["id"]),
            "created_at": llm_row["created_at"],
            "provider": llm_row["provider"],
            "model": llm_row["model"],
            "status": llm_row["status"],
            "cost_usd": llm_row["cost_usd"],
            "latency_ms": llm_row["latency_ms"],
            "error_text": llm_row["error_text"],
        }
        if llm_row is not None
        else None
    )

    issues: list[dict[str, str]] = []
    if key_expired:
        issues.append(
            {
                "code": "api_key_expired",
                "severity": "error",
                "message": f"Garmin Personal API key expired on {expires_iso}.",
            }
        )
    elif key_warning:
        issues.append(
            {
                "code": "api_key_expiring_soon",
                "severity": "warning",
                "message": f"Garmin Personal API key expires in {days_left} days ({expires_iso}).",
            }
        )
    if last_error:
        issues.append(
            {
                "code": "last_sync_failed",
                "severity": "error",
                "message": last_error,
            }
        )
    if stale:
        issues.append(
            {
                "code": "sync_stale",
                "severity": "error" if stale_hours is None or stale_hours >= 24 else "warning",
                "message": (
                    f"Last successful sync was {stale_hours}h ago."
                    if stale_hours is not None
                    else "No successful sync recorded yet."
                ),
            }
        )
    if attempt_age_hours is not None and attempt_age_hours > sync_silent_after_hours:
        issues.append(
            {
                "code": "sync_silent",
                "severity": "warning",
                "message": f"No sync attempt for {attempt_age_hours}h; check that `garmin-hub serve` is running.",
            }
        )
    if latest_llm is not None and latest_llm["status"] != "ok":
        issues.append(
            {
                "code": "last_llm_failed",
                "severity": "warning",
                "message": f"Last LLM brief failed ({latest_llm['provider']}:{latest_llm['model']}): {latest_llm['error_text'] or 'unknown error'}",
            }
        )

    if any(item["severity"] == "error" for item in issues):
        overall_status = "error"
    elif issues:
        overall_status = "warning"
    else:
        overall_status = "ok"

    counts = {
        "daily_metrics": int(conn.execute("SELECT COUNT(*) FROM daily_metrics").fetchone()[0]),
        "activities": int(conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0]),
        "llm_runs": int(conn.execute("SELECT COUNT(*) FROM llm_runs").fetchone()[0]),
        "service_events": int(conn.execute("SELECT COUNT(*) FROM service_events").fetchone()[0]),
    }

    return {
        "checked_at": _to_iso_z(current_dt),
        "overall_status": overall_status,
        "issues": issues,
        "sync": {
            "last_sync_ok_at": last_sync_ok_at,
            "last_attempt_at": last_attempt_at,
            "stale": stale,
            "stale_hours": stale_hours,
            "last_error": last_error,
            "user_tz_offset_minutes": tz_offset,
        },
        "api_key": {
            "expires_at": expires_iso,
            "days_left": days_left,
            "warning": key_warning,
            "expired": key_expired,
        },
        "llm": latest_llm,
        "counts": counts,
        "recent_events": list_service_events(conn, limit=event_limit, level=event_level),
    }


def build_activity_details_payload(
    conn: sqlite3.Connection,
    activity_id: str,
    *,
    include_fit_series: bool = True,
) -> dict[str, Any] | None:
    """Build non-PII/non-GPS activity details, same-sport deltas, and optional FIT summary."""
    act_row = conn.execute(
        "SELECT activity_id, activity_type, date_iso, start_time_utc, start_time_local FROM activities WHERE activity_id = ?",
        (str(activity_id),),
    ).fetchone()
    if act_row is None:
        return None
    detail_row = get_activity_detail(conn, str(activity_id))
    target_sport = _normalize_pr_sport(act_row["activity_type"])
    target_date = str(act_row["date_iso"] or "")
    target_ts = str(act_row["start_time_utc"] or act_row["start_time_local"] or target_date)
    prior_rows = conn.execute(
        """
        SELECT a.activity_id, a.activity_type, a.date_iso, a.start_time_utc, a.start_time_local, d.detail_json
        FROM activities a
        JOIN activity_details d ON d.activity_id = a.activity_id
        WHERE a.activity_id != ? AND d.detail_json IS NOT NULL AND a.date_iso <= ?
        ORDER BY COALESCE(a.start_time_utc, a.start_time_local, a.date_iso) DESC
        LIMIT 40
        """,
        (str(activity_id), target_date),
    ).fetchall()

    detail = (
        parse_activity_detail(detail_row["detail_json"], include_splits=True)
        if (detail_row and detail_row.get("detail_json"))
        else None
    )
    fit_payload: dict[str, Any] | None = None
    if detail_row and detail_row.get("fit_summary_json"):
        try:
            parsed_fit = json.loads(detail_row["fit_summary_json"])
            if isinstance(parsed_fit, dict):
                if include_fit_series:
                    fit_payload = parsed_fit
                else:
                    fit_payload = {k: v for k, v in parsed_fit.items() if k != "series"}
        except (TypeError, json.JSONDecodeError):
            fit_payload = None

    prior_summaries: list[dict[str, Any]] = []
    for prow in prior_rows:
        if _normalize_pr_sport(prow["activity_type"]) != target_sport:
            continue
        p_ts = str(prow["start_time_utc"] or prow["start_time_local"] or prow["date_iso"] or "")
        if str(prow["date_iso"] or "") == target_date and p_ts >= target_ts:
            continue
        parsed = parse_activity_detail(prow["detail_json"], include_splits=False)
        if parsed is not None:
            prior_summaries.append(parsed)
        if len(prior_summaries) >= 10:
            break

    deltas = compute_activity_detail_deltas(detail, prior_summaries)
    return {
        "activity_id": str(activity_id),
        "has_detail": bool(detail),
        "has_fit": fit_payload is not None,
        "fit_status": detail_row.get("fit_status") if detail_row else None,
        "detail_fetched_at": detail_row.get("detail_fetched_at") if detail_row else None,
        "fit_fetched_at": detail_row.get("fit_fetched_at") if detail_row else None,
        "detail": detail,
        "deltas": deltas,
        "fit": fit_payload,
    }


def write_snapshot_atomic(snapshot: dict[str, Any], output_path: Path) -> Path:
    """Atomically write UTF-8 JSON snapshot via sibling temp file and os.replace."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{output_path.name}.", suffix=".tmp", dir=output_path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(snapshot, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp_path, output_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return output_path
