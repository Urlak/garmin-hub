"""Read-only MCP server (mcp 2.x MCPServer, Streamable HTTP) backed by local SQLite."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from garmin_hub.analytics import (
    _normalize_pr_sport,
    compute_activity_hrr,
    compute_baselines,
    compute_health_signals,
    compute_sleep_intelligence,
    compute_sport_hrr_summary,
    compute_window_comparison,
    enrich_activity,
    is_training_activity,
    select_latest_vo2_max,
)
from garmin_hub.db import (
    connect_db,
    get_sync_state,
    get_year_review,
    init_db,
    list_available_years,
    load_activity_details_map,
    load_hr_meta_and_resting,
    load_hr_values_for_dates,
    load_workout_reviews_by_activity,
    next_date_iso,
    user_today,
)
from garmin_hub.year_review import build_year_review_llm_context, compute_year_review_stats
from garmin_hub.snapshot import (
    ACTIVITY_SNAPSHOT_FIELDS,
    DAILY_SERIES_FIELDS,
    build_activity_details_payload,
    build_snapshot,
    build_system_status,
    load_hr_zone_bounds,
    refresh_snapshot_meta,
)

RAW_DAILY_JSON_FIELDS = (
    "sleep_need_factors_json",
    "sleep_score_qualifiers_json",
    "bb_events_json",
)
DAILY_METRICS_MCP_FIELDS = tuple(f for f in DAILY_SERIES_FIELDS if f not in RAW_DAILY_JSON_FIELDS)

SLEEP_COLUMNS = (
    "date_iso",
    "sleep_seconds",
    "deep_sleep_seconds",
    "light_sleep_seconds",
    "rem_sleep_seconds",
    "awake_sleep_seconds",
    "sleep_score",
    "sleep_start_ts",
    "sleep_end_ts",
    "spo2_avg",
    "spo2_min",
    "respiration_avg",
    "sleep_need_min",
    "next_sleep_need_min",
    "sleep_avg_hr",
    "sleep_avg_stress",
    "sleep_awake_count",
    "sleep_nap_seconds",
    "breathing_disruption",
    "hr_nadir_ts",
    "hr_nadir_offset_pct",
)

RECOVERY_COLUMNS = (
    "date_iso",
    "body_battery_high",
    "body_battery_low",
    "body_battery_latest",
    "body_battery_charged",
    "body_battery_drained",
    "hrv_last_night",
    "hrv_weekly_avg",
    "hrv_status",
    "hrv_baseline_low",
    "hrv_baseline_upper",
    "hrv_5min_high",
    "resting_hr",
    "min_hr",
    "max_hr",
    "stress_avg",
    "stress_rest_pct",
    "stress_high_pct",
    "respiration_avg",
    "spo2_min",
    "sleep_avg_stress",
    "breathing_disruption",
    "hr_dip_pct",
    "hr_nadir_offset_pct",
    "wear_hours",
    "total_kcal",
)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _parse_iso_date(raw: str | None) -> dt.date | None:
    if not raw:
        return None
    try:
        return dt.date.fromisoformat(raw[:10])
    except ValueError as exc:
        raise ValueError(f"Invalid ISO date {raw!r}; expected YYYY-MM-DD") from exc


def _resolve_date_range(
    start_date: str | None,
    end_date: str | None,
    days: int,
    *,
    max_days: int = 90,
    today: dt.date | None = None,
) -> tuple[dt.date, dt.date]:
    end = _parse_iso_date(end_date) or today or dt.date.today()
    if start_date:
        start = _parse_iso_date(start_date)
        assert start is not None
        if start > end:
            raise ValueError(f"start_date ({start}) must be <= end_date ({end})")
        if (end - start).days + 1 > max_days:
            start = end - dt.timedelta(days=max_days - 1)
    else:
        span = _clamp(days, 1, max_days)
        start = end - dt.timedelta(days=span - 1)
    return start, end


def _strip_nulls(row: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if v is not None}


def _compact_overview_for_mcp(snap: dict[str, Any]) -> dict[str, Any]:
    """Strip UI-only chart series, raw JSON strings, duplicates, and null keys for compact MCP context."""
    today_raw = snap.get("today")
    today_compact = (
        {
            k: v
            for k, v in today_raw.items()
            if v is not None and k not in RAW_DAILY_JSON_FIELDS
        }
        if isinstance(today_raw, Mapping)
        else today_raw
    )

    insights_raw = snap.get("insights")
    insights_compact: Any = insights_raw
    if isinstance(insights_raw, Mapping):
        insights_copy = {k: v for k, v in insights_raw.items() if k != "hr_zones_profile"}
        sleep_intel = insights_copy.get("sleep_intelligence")
        if isinstance(sleep_intel, Mapping):
            sleep_copy = dict(sleep_intel)
            hr_curve = sleep_copy.get("hr_curve")
            if isinstance(hr_curve, Mapping):
                sleep_copy["hr_curve"] = {
                    k: hr_curve[k]
                    for k in ("min_bpm", "min_time", "bed_time", "wake_time", "status")
                    if k in hr_curve and hr_curve[k] is not None
                }
            sched = sleep_copy.get("schedule_7d")
            if isinstance(sched, Mapping):
                sched_copy = {k: v for k, v in sched.items() if k != "axis_labels"}
                nights = sched_copy.get("nights")
                if isinstance(nights, list):
                    sched_copy["nights"] = [
                        {k: v for k, v in n.items() if k not in ("left_pct", "width_pct")}
                        if isinstance(n, Mapping)
                        else n
                        for n in nights
                    ]
                sleep_copy["schedule_7d"] = sched_copy
            insights_copy["sleep_intelligence"] = sleep_copy
        insights_compact = insights_copy

    return {
        "schema_version": snap["schema_version"],
        "meta": snap["meta"],
        "today": today_compact,
        "baselines": snap["baselines"],
        "insights": insights_compact,
        "llm_brief": snap["llm_brief"],
    }


def create_mcp_server(
    db_path: Path,
    *,
    api_key_expires_at: str = "",
    user_height_cm: float | None = None,
    user_birth_year: int | None = None,
    user_gender: str | None = None,
    snapshot_path: Path | None = None,
    hrr_loader: Callable[[Any, list[Any]], dict[str, dict[str, Any] | None]] | None = None,
) -> MCPServer:
    """Create a read-only MCPServer whose tools read exclusively from local SQLite / snapshot."""
    mcp = MCPServer(
        name="garmin-hub",
        instructions=(
            "Read-only Garmin Connect health and training metrics from the local SQLite archive. "
            "Never calls Garmin upstream APIs. All date ranges are bounded to keep context compact."
        ),
    )
    _db_initialized = False

    @contextmanager
    def _open_db() -> Generator[Any, None, None]:
        nonlocal _db_initialized
        if not _db_initialized:
            conn = connect_db(db_path)
            try:
                init_db(conn)
                _db_initialized = True
                yield conn
            finally:
                conn.close()
        else:
            conn = connect_db(db_path, read_only=True)
            try:
                yield conn
            finally:
                conn.close()

    @mcp.tool()
    def garmin_get_overview() -> dict[str, Any]:
        """Return compact sync metadata, latest daily metrics, VO2 max, baselines, insights, and latest LLM brief."""
        if snapshot_path is not None and snapshot_path.exists():
            cached = json.loads(snapshot_path.read_text(encoding="utf-8"))
            with _open_db() as conn:
                state = get_sync_state(conn)
            meta = dict(cached.get("meta") or {})
            meta["last_error"] = state.get("last_error") or None
            meta["last_attempt_at"] = state.get("last_attempt_at") or meta.get("last_attempt_at")
            snap = refresh_snapshot_meta(
                {**cached, "meta": meta},
                api_key_expires_at=api_key_expires_at,
            )
            return _compact_overview_for_mcp(snap)

        with _open_db() as conn:
            snap = build_snapshot(
                conn,
                api_key_expires_at=api_key_expires_at,
                user_height_cm=user_height_cm,
                user_birth_year=user_birth_year,
                user_gender=user_gender,
            )
        return _compact_overview_for_mcp(snap)

    @mcp.tool()
    def garmin_get_daily_metrics(
        start_date: str | None = None,
        end_date: str | None = None,
        days: int = 14,
    ) -> dict[str, Any]:
        """Return daily health summaries for a date range (bounded to max 90 days)."""
        with _open_db() as conn:
            start, end = _resolve_date_range(start_date, end_date, days, max_days=90, today=user_today(conn))
            rows = conn.execute(
                f"""
                SELECT {", ".join(DAILY_METRICS_MCP_FIELDS)}
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                ORDER BY date_iso ASC
                """,
                (start.isoformat(), end.isoformat()),
            ).fetchall()
        return {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "count": len(rows),
            "days": [_strip_nulls(dict(row)) for row in rows],
        }

    @mcp.tool()
    def garmin_get_sleep(
        start_date: str | None = None,
        end_date: str | None = None,
        days: int = 14,
    ) -> dict[str, Any]:
        """Return recent sleep durations, stages, scores, bed/wake times, and regularity (max 90 days per call)."""
        with _open_db() as conn:
            start, end = _resolve_date_range(start_date, end_date, days, max_days=90, today=user_today(conn))
            earliest_90d = (end - dt.timedelta(days=89)).isoformat()
            rows = conn.execute(
                f"""
                SELECT {", ".join(SLEEP_COLUMNS)}
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                ORDER BY date_iso ASC
                """,
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            baseline_rows = conn.execute(
                f"""
                SELECT {", ".join(DAILY_SERIES_FIELDS)}
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                """,
                (earliest_90d, end.isoformat()),
            ).fetchall()
        baseline_dicts = [dict(r) for r in baseline_rows]
        baselines = compute_baselines(baseline_dicts, today=end)
        sleep_intel = compute_sleep_intelligence(baseline_dicts, today=end)
        return {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "count": len(rows),
            "sleep_regularity_std_min": baselines["sleep_regularity_std_min"],
            "sleep_delta_min": baselines["sleep_delta_min"],
            "sleep_intelligence": sleep_intel,
            "days": [_strip_nulls(dict(row)) for row in rows],
        }

    @mcp.tool()
    def garmin_get_recovery(
        start_date: str | None = None,
        end_date: str | None = None,
        days: int = 14,
    ) -> dict[str, Any]:
        """Return recent Body Battery, HRV, resting HR, stress, and recovery baselines (max 90 days per call)."""
        with _open_db() as conn:
            start, end = _resolve_date_range(start_date, end_date, days, max_days=90, today=user_today(conn))
            earliest_90d = (end - dt.timedelta(days=89)).isoformat()
            rows = conn.execute(
                f"""
                SELECT {", ".join(RECOVERY_COLUMNS)}
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                ORDER BY date_iso ASC
                """,
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            baseline_rows = conn.execute(
                f"""
                SELECT {", ".join(DAILY_SERIES_FIELDS)}
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                """,
                (earliest_90d, end.isoformat()),
            ).fetchall()
        baseline_dicts = [dict(r) for r in baseline_rows]
        baselines = compute_baselines(baseline_dicts, today=end)
        health_signals = compute_health_signals(baseline_dicts, today=end)
        return {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "count": len(rows),
            "rhr_delta": baselines["rhr_delta"],
            "hrv_delta_pct": baselines["hrv_delta_pct"],
            "medians_7d": baselines["medians_7d"],
            "medians_28d": baselines["medians_28d"],
            "health_signals": health_signals,
            "days": [_strip_nulls(dict(row)) for row in rows],
        }

    @mcp.tool()
    def garmin_get_vo2_max(limit: int = 20) -> dict[str, Any]:
        """Return the latest VO2 max / fitness age summary and sparse historical readings (max 100)."""
        bounded_limit = _clamp(limit, 1, 100)
        with _open_db() as conn:
            rows = conn.execute(
                """
                SELECT date_iso, vo2_max_running, vo2_max_cycling, vo2_max_generic,
                       fitness_age, achievable_fitness_age, source_endpoint
                FROM vo2_max_records
                ORDER BY date_iso DESC
                LIMIT ?
                """,
                (bounded_limit,),
            ).fetchall()
            today = user_today(conn)
        records = [dict(row) for row in rows]
        return {
            "latest": select_latest_vo2_max(records, today=today),
            "count": len(records),
            "records": records,
        }

    @mcp.tool()
    def garmin_list_activities(
        days: int = 30,
        activity_type: str | None = None,
        limit: int = 30,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        """List workouts from SQLite with optional start_date/end_date pagination, activity_type filter, detail/FIT flags, HRR, and review flags (max 100 items)."""
        bounded_limit = _clamp(limit, 1, 100)

        with _open_db() as conn:
            today = user_today(conn)
            if start_date or end_date:
                end = _parse_iso_date(end_date) or today
                if start_date:
                    start = _parse_iso_date(start_date)
                    assert start is not None
                    if start > end:
                        raise ValueError(f"start_date ({start}) must be <= end_date ({end})")
                else:
                    start = end - dt.timedelta(days=_clamp(days, 1, 365) - 1)
                start_iso = start.isoformat()
                end_iso: str | None = end.isoformat()
                date_clause = "date_iso >= ? AND date_iso <= ?"
                params: list[Any] = [start_iso, end_iso]
            else:
                bounded_days = _clamp(days, 1, 365)
                start_iso = (today - dt.timedelta(days=bounded_days - 1)).isoformat()
                end_iso = None
                date_clause = "date_iso >= ?"
                params = [start_iso]
            type_clause = ""
            if activity_type and activity_type.strip():
                type_clause = "AND LOWER(activity_type) = LOWER(?)"
                params.append(activity_type.strip())
            params.append(bounded_limit)
            rows = conn.execute(
                f"""
                SELECT {", ".join(ACTIVITY_SNAPSHOT_FIELDS)}, start_time_utc, raw_json
                FROM activities
                WHERE {date_clause} {type_clause}
                ORDER BY COALESCE(start_time_utc, start_time_local, date_iso) DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            hr_bounds = load_hr_zone_bounds(conn)
            details_map = load_activity_details_map(conn, [str(r["activity_id"]) for r in rows])
            reviews_map = load_workout_reviews_by_activity(conn)
            hrr_map = hrr_loader(conn, list(rows)) if hrr_loader is not None else {}
        activities: list[dict[str, Any]] = []
        for row in rows:
            aid = str(row["activity_id"])
            enriched = enrich_activity(
                dict(row),
                hr_zone_bounds=hr_bounds,
                hrr=hrr_map.get(aid),
                detail_row=details_map.get(aid),
            )
            enriched["has_workout_review"] = aid in reviews_map
            activities.append(enriched)
        return {
            "since": start_iso,
            "until": end_iso,
            "activity_type": activity_type,
            "count": len(activities),
            "activities": activities,
        }

    @mcp.tool()
    def garmin_get_activity_details(activity_id: str) -> dict[str, Any]:
        """Return cached activity details (splits, biomechanics, stamina/RPE, deltas), FIT summary (without raw series), and saved AI workout review."""
        aid = str(activity_id).strip()
        with _open_db() as conn:
            payload = build_activity_details_payload(conn, aid, include_fit_series=False)
            if payload is None:
                return {"found": False, "activity_id": aid}
            workout_review = load_workout_reviews_by_activity(conn).get(aid)
        return {"found": True, **payload, "workout_review": workout_review}

    @mcp.tool()
    def garmin_get_trends(window_days: int = 7, baseline_days: int = 28) -> dict[str, Any]:
        """Return deterministic medians, deltas, and sleep regularity comparing recent window to baseline."""
        bounded_window = _clamp(window_days, 1, 90)
        bounded_baseline = _clamp(baseline_days, 7, 365)
        lookback = max(bounded_baseline, bounded_window, 90)
        hrr_lookback = max(lookback, 180)

        with _open_db() as conn:
            today = user_today(conn)
            start_iso = (today - dt.timedelta(days=lookback - 1)).isoformat()
            hrr_start_iso = (today - dt.timedelta(days=hrr_lookback - 1)).isoformat()
            rows = conn.execute(
                """
                SELECT date_iso, resting_hr, hrv_last_night, sleep_seconds, steps,
                       body_battery_high, sleep_start_ts
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                ORDER BY date_iso ASC
                """,
                (start_iso, today.isoformat()),
            ).fetchall()
            act_rows = conn.execute(
                """
                SELECT activity_id, date_iso, start_time_utc, start_time_local, activity_type,
                       duration_s, elevation_gain_m, avg_hr, max_hr, training_load, raw_json
                FROM activities
                WHERE date_iso BETWEEN ? AND ?
                """,
                (hrr_start_iso, today.isoformat()),
            ).fetchall()
            cardio_rows = [
                dict(r)
                for r in act_rows
                if is_training_activity(dict(r))
                and _normalize_pr_sport(r["activity_type"]) != "strength_training"
            ]
            if hrr_loader is not None:
                hrr_by_id = hrr_loader(conn, cardio_rows)
                cardio_enriched = [{**r, "hrr": hrr_by_id.get(str(r["activity_id"]))} for r in cardio_rows]
            else:
                cardio_dates = [str(r["date_iso"]) for r in cardio_rows if r.get("date_iso")]
                hr_meta, resting_map = load_hr_meta_and_resting(conn, cardio_dates) if cardio_dates else ({}, {})
                hr_dates_needed: set[str] = set()
                for r in cardio_rows:
                    d_iso = str(r.get("date_iso") or "")
                    d_next = next_date_iso(d_iso) or ""
                    if d_iso and d_iso in hr_meta:
                        hr_dates_needed.add(d_iso)
                    if d_next and d_next in hr_meta:
                        hr_dates_needed.add(d_next)
                hr_values_map = load_hr_values_for_dates(conn, sorted(hr_dates_needed)) if hr_dates_needed else {}
                cardio_enriched = []
                for r in cardio_rows:
                    d_iso = str(r.get("date_iso") or "")
                    d_next = next_date_iso(d_iso) or ""
                    merged_vals = list(hr_values_map.get(d_iso, ()))
                    if d_next and d_next in hr_values_map:
                        merged_vals.extend(hr_values_map[d_next])
                    hrr = compute_activity_hrr(r, merged_vals or None, resting_hr=resting_map.get(d_iso))
                    cardio_enriched.append({**r, "hrr": hrr})
        row_dicts = [dict(row) for row in rows]
        baselines = compute_baselines(row_dicts, today=today)
        comparison = compute_window_comparison(
            row_dicts,
            today=today,
            window_days=bounded_window,
            baseline_days=bounded_baseline,
        )
        return {
            "window_days": bounded_window,
            "baseline_days": bounded_baseline,
            "comparison": comparison,
            "baselines": baselines,
            "hrr_trends": compute_sport_hrr_summary(cardio_enriched),
        }

    @mcp.tool()
    def garmin_get_llm_briefs(limit: int = 7) -> dict[str, Any]:
        """Return recent successful AI daily briefs stored in llm_runs (max 30)."""
        bounded_limit = _clamp(limit, 1, 30)
        with _open_db() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, window_days, provider, model, summary_json
                FROM llm_runs
                WHERE status = 'ok' AND summary_json IS NOT NULL
                ORDER BY id DESC
                LIMIT ?
                """,
                (bounded_limit,),
            ).fetchall()
        briefs: list[dict[str, Any]] = []
        for row in rows:
            try:
                summary = json.loads(row["summary_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            briefs.append(
                {
                    "id": row["id"],
                    "created_at": row["created_at"],
                    "window_days": row["window_days"],
                    "provider": row["provider"],
                    "model": row["model"],
                    "summary": summary,
                }
            )
        return {"count": len(briefs), "briefs": briefs}

    @mcp.tool()
    def garmin_get_system_status(limit: int = 20, level: str | None = None) -> dict[str, Any]:
        """Return system health diagnosis, API key expiry, sync/LLM status, and recent service event logs."""
        bounded_limit = _clamp(limit, 1, 100)
        with _open_db() as conn:
            return build_system_status(
                conn,
                api_key_expires_at=api_key_expires_at,
                event_limit=bounded_limit,
                event_level=level,
            )

    @mcp.tool()
    def garmin_get_year_review(year: int | None = None) -> dict[str, Any]:
        """Return a compact personalized Year in Review digest (without the 365-day heatmap array)."""
        with _open_db() as conn:
            today = user_today(conn)
            available = list_available_years(conn, today=today)
            target_year = int(year) if year is not None else (available[0] if available else today.year)
            target_year = _clamp(target_year, 2000, 2100)
            saved = get_year_review(conn, target_year)
            if saved is not None:
                stats = saved["stats"]
                ai_review = saved["ai_review"]
                computed_at = saved["computed_at"]
            else:
                stats = compute_year_review_stats(conn, target_year, today=today)
                ai_review = None
                computed_at = None
        digest = build_year_review_llm_context(stats)
        return {
            "year": target_year,
            "available_years": available,
            "computed_at": computed_at,
            **digest,
            "ai_review": ai_review,
        }

    return mcp


def create_mcp_http_app(mcp_server: MCPServer) -> Starlette:
    """Build stateless Streamable HTTP Starlette app mounted at /mcp."""
    return mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
