"""Provider-agnostic LLM daily brief generator and model benchmark helpers."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from garmin_hub.analytics import (
    DAILY_STATUS_VALUES,
    _easy_hard_from_zones,
    classify_vo2_max,
    compute_active_minutes,
    compute_activity_hrr,
    compute_acwr,
    compute_baselines,
    compute_daily_load_target,
    compute_daily_status,
    compute_readiness,
    compute_sport_context,
    compute_sport_hrr_summary,
    compute_weight_analytics,
    enrich_activity,
    format_minutes_hm,
    has_core_daily_metrics,
    parse_activity_detail,
    select_latest_vo2_max,
)
from garmin_hub.db import (
    get_activity_detail,
    insert_llm_run,
    load_hr_values_for_dates,
    next_date_iso,
    user_now,
    user_today,
)
from garmin_hub.snapshot import ACTIVITY_SNAPSHOT_FIELDS, DAILY_SERIES_FIELDS, build_insights_bundle

SUPPORTED_PROVIDERS = (
    "openrouter",
    "deepseek",
    "openai",
    "ollama",
    "openai_compatible",
    "gemini",
)

DEFAULT_BASE_URLS: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "openai": "https://api.openai.com/v1",
    "ollama": "http://127.0.0.1:11434/v1",
}

PROVIDER_ENV_KEYS: dict[str, str] = {
    "openrouter": "OPENROUTER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
}

# Reference USD per 1M tokens (input, output). Provider-reported cost (e.g. OpenRouter usage.cost) takes precedence.
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4o-mini": (0.15, 0.60),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.0-flash": (0.10, 0.40),
    "claude-3.5-haiku": (0.80, 4.00),
    "claude-haiku-4.5": (1.00, 5.00),
}

_TODAY_CONTEXT_FIELDS = (
    "date_iso",
    "resting_hr",
    "hrv_last_night",
    "hrv_status",
    "sleep_score",
    "body_battery_high",
    "body_battery_low",
    "body_battery_latest",
    "body_battery_charged",
    "body_battery_drained",
    "stress_avg",
    "spo2_avg",
)

_DAILY_CONTEXT_FIELDS = (
    "date_iso",
    "steps",
    "resting_hr",
    "hrv_last_night",
    "sleep_score",
    "body_battery_high",
    "body_battery_low",
    "stress_avg",
    "active_minutes",
    "floors_ascended",
)

_VALID_BADGES = frozenset({"green", "yellow", "red"})
_STATUS_TO_BADGE: dict[str, str] = {
    "Rest": "red",
    "Take it easy": "yellow",
    "Moderate": "green",
    "Push": "green",
}
_STATUS_LOOKUP: dict[str, str] = {s.lower(): s for s in DAILY_STATUS_VALUES}
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_LARGE_MINUTES_RE = re.compile(
    r"(?<![A-Za-z0-9/])([+-−]?)\s*(\d{3,4})\s*(?:min(?:utes?|s)?)\b(?!\s*(?:/\s*(?:wk|week|d|day)|per\s+(?:wk|week|day)))",
    re.IGNORECASE,
)


def _fmt_hm_from_seconds(seconds: Any) -> str | None:
    if seconds is None or isinstance(seconds, bool):
        return None
    try:
        return format_minutes_hm(float(seconds) / 60.0)
    except (TypeError, ValueError):
        return None


def _fmt_sleep_debt_human(debt_min: Any) -> str | None:
    if debt_min is None or isinstance(debt_min, bool):
        return None
    try:
        val = int(round(float(debt_min)))
    except (TypeError, ValueError):
        return None
    if val < 0:
        hm = format_minutes_hm(abs(val))
        nights = abs(val) / 480.0
        if nights >= 0.3:
            return f"-{hm} (~{nights:.1f} nights short)"
        return f"-{hm} short"
    if val == 0:
        return "On track"
    return f"+{format_minutes_hm(val)} surplus"


def _humanize_large_sleep_minutes(text: str) -> str:
    """Convert accidental large raw minute counts (>= 180 min) into human Xh Ym strings."""
    if not text:
        return text

    def _replace(match: re.Match[str]) -> str:
        sign = match.group(1) or ""
        count = int(match.group(2))
        if count < 180:
            return match.group(0)
        hm = format_minutes_hm(count)
        return f"{sign}{hm}" if hm else match.group(0)

    return _LARGE_MINUTES_RE.sub(_replace, text)


@dataclass(frozen=True)
class LlmRunResult:
    provider: str
    model: str
    status: str
    summary: dict[str, Any] | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    latency_ms: int
    prompt_hash: str
    error_text: str | None = None


def _is_local_url(url: str) -> bool:
    if not url:
        return False
    host = (urlparse(url).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_api_key(
    provider: str,
    explicit_key: str = "",
    *,
    base_url: str = "",
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve API key: explicit arg -> provider env var -> LLM_API_KEY (optional for Ollama/localhost)."""
    norm_provider = provider.strip().lower()
    if explicit_key.strip():
        return explicit_key.strip()

    source = os.environ if env is None else env
    provider_var = PROVIDER_ENV_KEYS.get(norm_provider)
    if provider_var and source.get(provider_var, "").strip():
        return source[provider_var].strip()

    fallback = source.get("LLM_API_KEY", "").strip()
    if fallback:
        return fallback

    effective_base = base_url.strip() or DEFAULT_BASE_URLS.get(norm_provider, "")
    if norm_provider == "ollama" or _is_local_url(effective_base):
        return ""

    hint = f"{provider_var} or LLM_API_KEY" if provider_var else "LLM_API_KEY"
    raise ValueError(f"Missing API key for provider {norm_provider!r}. Set {hint}.")


def estimate_cost_usd(
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    *,
    provider_cost: float | None = None,
) -> float | None:
    """Prefer provider-reported cost; fall back to MODEL_PRICING_PER_1M reference rates."""
    if provider_cost is not None:
        try:
            cost = float(provider_cost)
        except (TypeError, ValueError):
            cost = math.nan
        if math.isfinite(cost) and cost >= 0:
            return round(cost, 6)

    if input_tokens is None or output_tokens is None:
        return None

    norm_model = model.strip().lower().split("/")[-1]
    rates = MODEL_PRICING_PER_1M.get(norm_model)
    if rates is None:
        for key, candidate in MODEL_PRICING_PER_1M.items():
            if key in norm_model:
                rates = candidate
                break
    if rates is None:
        return None

    in_rate, out_rate = rates
    return round((input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0, 6)


def estimate_prompt_tokens(system_prompt: str, user_prompt: str) -> int:
    """Rough char-based token estimate (~4 chars/token) for offline dry-run checks."""
    return max(1, (len(system_prompt) + len(user_prompt) + 3) // 4)


def compute_prompt_hash(system_prompt: str, user_prompt: str) -> str:
    digest = hashlib.sha256(f"{system_prompt}\n---\n{user_prompt}".encode("utf-8")).hexdigest()
    return digest[:16]


def _compact_dict(data: Mapping[str, Any], fields: Sequence[str] | None = None) -> dict[str, Any]:
    keys = fields if fields is not None else tuple(data.keys())
    return {k: data[k] for k in keys if data.get(k) is not None}


def build_analysis_context(
    conn: sqlite3.Connection,
    *,
    window_days: int = 14,
    today: dt.date | None = None,
    now: dt.datetime | None = None,
    user_gender: str | None = None,
    user_birth_year: int | None = None,
    user_height_cm: float | None = None,
    target_activity_id: str | None = None,
) -> dict[str, Any]:
    """Build compact, PII-free numeric context from local SQLite (no activity names or GPS)."""
    bounded_window = max(1, min(90, int(window_days)))
    local_now = user_now(conn, now=now)
    local_hour = local_now.hour
    is_before_evening = local_hour < 18
    if local_hour < 12:
        period = "morning"
    elif local_hour < 15:
        period = "midday"
    elif local_hour < 18:
        period = "afternoon"
    else:
        period = "evening"
    time_of_day = {
        "local_hour": local_hour,
        "period": period,
        "is_before_evening": is_before_evening,
    }
    target_today = today if today is not None else local_now.date()
    baseline_start = (target_today - dt.timedelta(days=max(bounded_window, 90) - 1)).isoformat()
    window_start = (target_today - dt.timedelta(days=bounded_window - 1)).isoformat()
    acwr_load_start = (target_today - dt.timedelta(days=max(bounded_window, 90) + 60)).isoformat()

    daily_rows = conn.execute(
        f"""
        SELECT {", ".join(DAILY_SERIES_FIELDS)}
        FROM daily_metrics
        WHERE date_iso BETWEEN ? AND ?
        ORDER BY date_iso ASC
        """,
        (baseline_start, target_today.isoformat()),
    ).fetchall()
    daily_dicts = [
        {**dict(row), "active_minutes": compute_active_minutes(dict(row))}
        for row in daily_rows
    ]

    vo2_rows = conn.execute(
        """
        SELECT date_iso, vo2_max_running, vo2_max_cycling, vo2_max_generic,
               fitness_age, achievable_fitness_age, source_endpoint
        FROM vo2_max_records
        ORDER BY date_iso DESC
        """
    ).fetchall()
    vo2_latest = select_latest_vo2_max([dict(row) for row in vo2_rows], today=target_today)

    load_rows = conn.execute(
        """
        SELECT date_iso, activity_type, duration_s, distance_m, avg_hr, training_load, raw_json
        FROM activities
        WHERE date_iso BETWEEN ? AND ?
        """,
        (acwr_load_start, target_today.isoformat()),
    ).fetchall()
    load_dicts = [dict(row) for row in load_rows]

    act_rows = conn.execute(
        f"""
        SELECT {", ".join(ACTIVITY_SNAPSHOT_FIELDS)}, start_time_utc, raw_json
        FROM activities
        WHERE date_iso BETWEEN ? AND ?
        ORDER BY COALESCE(start_time_utc, start_time_local, date_iso) DESC
        LIMIT 10
        """,
        (window_start, target_today.isoformat()),
    ).fetchall()
    history_90d_start = (target_today - dt.timedelta(days=95)).isoformat()
    sport_hist_rows = list(
        conn.execute(
            f"""
            SELECT {", ".join(ACTIVITY_SNAPSHOT_FIELDS)}, start_time_utc, raw_json
            FROM activities
            WHERE date_iso BETWEEN ? AND ?
            ORDER BY COALESCE(start_time_utc, start_time_local, date_iso) DESC
            """,
            (history_90d_start, target_today.isoformat()),
        ).fetchall()
    )
    target_id_clean = str(target_activity_id).strip() if target_activity_id else ""
    if target_id_clean and not any(str(r["activity_id"] or "") == target_id_clean for r in sport_hist_rows):
        extra_row = conn.execute(
            f"""
            SELECT {", ".join(ACTIVITY_SNAPSHOT_FIELDS)}, start_time_utc, raw_json
            FROM activities
            WHERE activity_id = ?
            LIMIT 1
            """,
            (target_id_clean,),
        ).fetchone()
        if extra_row is None:
            raise LookupError(f"Activity {target_id_clean} not found")
        sport_hist_rows.insert(0, extra_row)

    insights, weight_goal_kg, hr_bounds = build_insights_bundle(
        conn,
        daily_dicts,
        load_dicts,
        today=target_today,
        vo2_rows=[dict(row) for row in vo2_rows],
        user_height_cm=user_height_cm,
        user_birth_year=user_birth_year,
        user_gender=user_gender,
    )
    prof = insights.get("user_profile") or {}
    baselines = compute_baselines(daily_dicts, today=target_today)
    readiness = compute_readiness(daily_dicts, load_dicts, today=target_today, baselines=baselines)
    acwr = compute_acwr(load_dicts, today=target_today)
    weight = compute_weight_analytics(
        daily_dicts,
        today=target_today,
        goal_kg=weight_goal_kg,
        user_profile=prof or None,
    )

    core_daily = [row for row in daily_dicts if has_core_daily_metrics(row)]
    latest_daily = core_daily[-1] if core_daily else (daily_dicts[-1] if daily_dicts else {})
    today_ctx = _compact_dict(latest_daily, _TODAY_CONTEXT_FIELDS)
    sleep_dur = _fmt_hm_from_seconds(latest_daily.get("sleep_seconds"))
    if sleep_dur is not None:
        today_ctx["sleep_duration"] = sleep_dur
    if readiness.get("score") is not None:
        ready_ctx: dict[str, Any] = {"score": readiness["score"], "label": readiness.get("label")}
        if readiness.get("confidence") != "high":
            ready_ctx["confidence"] = readiness.get("confidence")
            ready_ctx["coverage_pct"] = readiness.get("coverage_pct")
        today_ctx["readiness"] = ready_ctx
    if acwr:
        today_ctx["acwr"] = _compact_dict(acwr, ("ratio", "status", "acute_7d", "chronic_28d_weekly"))
    pmc = insights.get("pmc") or {}
    if pmc.get("ctl") is not None or pmc.get("atl") is not None:
        today_ctx["pmc"] = _compact_dict(
            pmc, ("ctl", "atl", "tsb", "ramp_rate_7d", "ramp_warning", "form_status", "confidence")
        )
    load_target = compute_daily_load_target(daily_dicts, load_dicts, readiness, pmc, today=target_today)
    if load_target is not None:
        lt_ctx = _compact_dict(
            load_target,
            ("min_load", "max_load", "actual_load", "status", "band_label", "days_on_target_7d", "tracked_days_7d"),
        )
        if is_before_evening and load_target.get("status") == "under":
            actual_val = int(load_target.get("actual_load") or 0)
            min_val = int(load_target.get("min_load") or 0)
            max_val = int(load_target.get("max_load") or 0)
            lt_ctx["status"] = "remaining_budget"
            lt_ctx["remaining_min"] = max(0, min_val - actual_val)
            lt_ctx["remaining_max"] = max(0, max_val - actual_val)
            lt_ctx["note"] = "day in progress — 0 or partial load is remaining daily budget, not an anomaly"
        today_ctx["today_load_target"] = lt_ctx
    daily_status = compute_daily_status(
        daily_dicts,
        acwr,
        insights["sleep_intelligence"],
        insights["health_signals"],
        insights["data_coverage"],
        baselines,
        today=target_today,
    )
    today_ctx["daily_status"] = {
        "status": daily_status["status"],
        "badge_tone": daily_status["badge_tone"],
        "reasons": daily_status["reasons"],
    }
    if weight:
        today_ctx["weight"] = _compact_dict(
            weight,
            (
                "value",
                "recorded_date",
                "days_ago",
                "delta_30d",
                "goal_kg",
                "to_goal_kg",
                "ema_kg",
                "weekly_rate_kg",
                "tdee_7d_median",
                "implied_daily_kcal_delta",
                "eta_days",
                "eta_status",
                "bmi",
                "goal_bmi",
                "bmr_est_kcal",
            ),
        )
    if vo2_latest:
        fa_age = (insights.get("fitness_age") or {}).get("chronological_age")
        vo2_cat = classify_vo2_max(
            vo2_latest.get("value"),
            gender=prof.get("gender"),
            age_years=prof.get("age_years") if prof.get("age_years") is not None else fa_age,
        )
        vo2_ctx = _compact_dict(
            vo2_latest, ("value", "sport", "recorded_date", "days_ago", "fitness_age")
        )
        if vo2_cat is not None:
            vo2_ctx["category"] = vo2_cat
        today_ctx["vo2_max"] = vo2_ctx

    dc = insights.get("data_coverage") or {}
    unavailable_domains = list(dc.get("unavailable_domains") or [])
    hs = insights["health_signals"]
    si = insights["sleep_intelligence"]
    fa = insights["fitness_age"]
    cl = insights["cardio_load"]
    flagged_signals = [
        {"key": s["key"], "value": s["value"], "baseline": s["baseline"], "note": s["note"]}
        for s in hs.get("signals", [])
        if s.get("status") == "flagged"
    ]
    compact_insights: dict[str, Any] = {
        "data_coverage": {
            "wear_pattern": dc.get("wear_pattern"),
            "unavailable_domains": unavailable_domains,
        },
        "health_signals": {
            "status": hs.get("status"),
            "anomaly_count": hs.get("anomaly_count"),
            "available_count": hs.get("available_count"),
            "total_count": hs.get("total_count"),
            "flagged": flagged_signals,
        },
        "monotony_7d": cl.get("monotony_7d"),
        "streaks": cl.get("streaks"),
    }
    if "sleep" not in unavailable_domains:
        sleep_ctx: dict[str, Any] = {}
        if si.get("verdict") is not None:
            sleep_ctx["verdict"] = si["verdict"]
        debt_human = _fmt_sleep_debt_human(si.get("sleep_debt_7d_min"))
        if debt_human is not None:
            sleep_ctx["sleep_debt_7d"] = debt_human
        next_need_human = format_minutes_hm(si.get("next_sleep_need_min"))
        if next_need_human is not None:
            sleep_ctx["next_sleep_need"] = next_need_human
        if si.get("sleep_efficiency_pct") is not None:
            sleep_ctx["sleep_efficiency_pct"] = si["sleep_efficiency_pct"]
        jetlag_human = format_minutes_hm(si.get("social_jetlag_min"))
        if jetlag_human is not None:
            sleep_ctx["weekend_sleep_shift"] = jetlag_human
        if si.get("sleep_need_drivers"):
            sleep_ctx["sleep_need_drivers"] = list(si["sleep_need_drivers"])
        if si.get("weak_components"):
            sleep_ctx["weak_components"] = list(si["weak_components"])
        if si.get("is_stale_sleep"):
            sleep_ctx["is_stale_sleep"] = True
            if si.get("as_of_date"):
                sleep_ctx["as_of_date"] = si["as_of_date"]
        latest_nadir = next(
            (r.get("hr_nadir_offset_pct") for r in reversed(core_daily) if r.get("hr_nadir_offset_pct") is not None),
            None,
        )
        if latest_nadir is not None:
            sleep_ctx["hr_nadir_offset_pct"] = latest_nadir
        if sleep_ctx:
            compact_insights["sleep"] = sleep_ctx
    latest_hr_dip = next(
        (r.get("hr_dip_pct") for r in reversed(core_daily) if r.get("hr_dip_pct") is not None),
        None,
    )
    if latest_hr_dip is not None:
        compact_insights["hr_dip_pct"] = latest_hr_dip
    if cl.get("bb_drivers_7d"):
        compact_insights["bb_drivers_7d"] = cl["bb_drivers_7d"]
    hrv_corridor = _compact_dict(
        latest_daily, ("hrv_baseline_low", "hrv_baseline_upper", "hrv_status")
    )
    if hrv_corridor:
        compact_insights["hrv_corridor"] = hrv_corridor
    if fa:
        compact_insights["fitness_age"] = _compact_dict(
            fa, ("fitness_age", "chronological_age", "achievable_fitness_age")
        )
    if cl.get("zone_mix_30d"):
        zm = cl["zone_mix_30d"]
        compact_insights["zone_mix_30d"] = {"easy_pct": zm["easy_pct"], "hard_pct": zm["hard_pct"]}
    if cl.get("cardio_efficiency"):
        compact_insights["cardio_efficiency"] = cl["cardio_efficiency"]

    recent_days: list[dict[str, Any]] = []
    today_iso = target_today.isoformat()
    for row in core_daily:
        day_str = str(row.get("date_iso", ""))
        if day_str < window_start:
            continue
        fields = (
            tuple(f for f in _DAILY_CONTEXT_FIELDS if f not in {"steps", "active_minutes", "floors_ascended"})
            if day_str == today_iso
            else _DAILY_CONTEXT_FIELDS
        )
        day_item = _compact_dict(row, fields)
        day_sleep = _fmt_hm_from_seconds(row.get("sleep_seconds"))
        if day_sleep is not None:
            day_item["sleep_duration"] = day_sleep
        recent_days.append(day_item)

    def _fmt_pace(sec_per_km: Any) -> str | None:
        if sec_per_km is None or isinstance(sec_per_km, bool):
            return None
        try:
            total = int(round(float(sec_per_km)))
        except (TypeError, ValueError):
            return None
        if total <= 0:
            return None
        mins, secs = divmod(total, 60)
        return f"{mins}:{secs:02d}/km"

    hr_dates_needed: set[str] = set()
    for row in sport_hist_rows:
        d_str = str(row["date_iso"] or "")
        if d_str:
            hr_dates_needed.add(d_str)
            d_nxt = next_date_iso(d_str)
            if d_nxt:
                hr_dates_needed.add(d_nxt)
    hr_values_map = load_hr_values_for_dates(conn, sorted(hr_dates_needed)) if hr_dates_needed else {}
    resting_by_date = {
        str(r["date_iso"]): float(r["resting_hr"])
        for r in daily_dicts
        if r.get("date_iso") and r.get("resting_hr") is not None
    }

    def _enrich_with_hrr(row_dict: dict[str, Any]) -> dict[str, Any]:
        d_iso = str(row_dict.get("date_iso") or "")
        d_nxt = next_date_iso(d_iso) or ""
        merged = list(hr_values_map.get(d_iso, ()))
        if d_nxt and d_nxt in hr_values_map:
            merged.extend(hr_values_map[d_nxt])
        hrr = compute_activity_hrr(row_dict, merged or None, resting_hr=resting_by_date.get(d_iso))
        return enrich_activity(row_dict, hr_zone_bounds=hr_bounds, hrr=hrr)

    enriched_by_id: dict[str, dict[str, Any]] = {}
    enriched_hist: list[dict[str, Any]] = []
    for row in sport_hist_rows:
        enr = _enrich_with_hrr(dict(row))
        enriched_hist.append(enr)
        enriched_by_id[str(enr.get("activity_id") or "")] = enr

    hrr_summary = compute_sport_hrr_summary(enriched_hist)
    compact_hrr_trends = {
        sp: _compact_dict(
            st,
            ("recent_median_2m_bpm", "baseline_median_2m_bpm", "delta_bpm", "trend", "count"),
        )
        for sp, st in hrr_summary.items()
        if int(st.get("count") or 0) >= 3
    }
    if compact_hrr_trends:
        compact_insights["hrr_trends"] = compact_hrr_trends

    recent_activities: list[dict[str, Any]] = []
    for row in act_rows:
        act_id = str(row["activity_id"] or "")
        enriched = enriched_by_id.get(act_id) or _enrich_with_hrr(dict(row))
        dur_s = enriched.get("moving_duration_s") or enriched.get("duration_s")
        dist_m = enriched.get("distance_m")
        easy_pct, hard_pct = _easy_hard_from_zones(enriched.get("hr_zones"))
        hrr = enriched.get("hrr") if isinstance(enriched.get("hrr"), Mapping) else None
        is_str = str(enriched.get("activity_type") or "").strip().lower() == "strength_training"
        is_cd = bool(hrr and hrr.get("cooldown_detected"))
        suppress_hrr = is_str or is_cd
        item: dict[str, Any] = {
            "date_iso": enriched.get("date_iso"),
            "activity_type": enriched.get("activity_type"),
            "effort_tag": enriched.get("effort_tag"),
            "duration": _fmt_hm_from_seconds(dur_s),
            "distance_km": round(float(dist_m) / 1000.0, 2) if dist_m is not None else None,
            "pace": _fmt_pace(enriched.get("avg_pace_sec_per_km")),
            "cadence_spm": enriched.get("cadence_spm"),
            "stride_cm": enriched.get("stride_length_cm"),
            "climb_rate_m_per_h": enriched.get("vam_m_per_h"),
            "avg_hr": enriched.get("avg_hr"),
            "max_hr": enriched.get("max_hr"),
            "easy_pct": None if is_str else easy_pct,
            "hard_pct": None if is_str else hard_pct,
            "aerobic_te": enriched.get("aerobic_te"),
            "anaerobic_te": enriched.get("anaerobic_te"),
            "training_load": enriched.get("training_load"),
            "diff_body_battery": enriched.get("diff_body_battery"),
            "hrr_2m_bpm": None if (suppress_hrr or not hrr) else hrr.get("hrr_2m_bpm"),
            "hrr_rating": None if (suppress_hrr or not hrr) else hrr.get("rating"),
            "cooldown_detected": True if is_cd else None,
        }
        recent_activities.append(_compact_dict(item))

    latest_training_raw = compute_sport_context(
        enriched_hist,
        today=target_today,
        target_activity_id=target_id_clean or None,
        max_age_days=2,
        pmc=pmc,
        vo2_latest=vo2_latest,
        daily_status=daily_status,
        sleep_intel=si if "sleep" not in unavailable_domains else None,
        hr_profile=insights.get("hr_profile"),
    )
    latest_training_ctx: dict[str, Any] | None = None
    if latest_training_raw is not None:
        lt_hrr = latest_training_raw.get("hrr") if isinstance(latest_training_raw.get("hrr"), Mapping) else None
        lt_phys = latest_training_raw.get("physiology") if isinstance(latest_training_raw.get("physiology"), Mapping) else {}
        prev_raw = latest_training_raw.get("prev_same_sport_avg")
        prev_ctx: dict[str, Any] | None = None
        if isinstance(prev_raw, Mapping):
            prev_ctx = _compact_dict(
                {
                    "avg_hr": prev_raw.get("avg_hr"),
                    "pace": _fmt_pace(prev_raw.get("avg_pace_sec_per_km")),
                    "cadence_spm": prev_raw.get("cadence_spm"),
                    "climb_rate_m_per_h": prev_raw.get("vam_m_per_h"),
                    "hrr_2m_bpm": prev_raw.get("hrr_2m_bpm"),
                }
            )
        phys_ctx: dict[str, Any] = _compact_dict(
            lt_phys, ("ctl", "vo2_max", "vo2_category", "daily_status")
        )
        debt_lt = _fmt_sleep_debt_human(lt_phys.get("sleep_debt_7d_min"))
        if debt_lt is not None:
            phys_ctx["sleep_debt_7d"] = debt_lt
        lt_is_strength = (
            str(latest_training_raw.get("sport") or "").strip().lower() == "strength_training"
            or str(latest_training_raw.get("activity_type") or "").strip().lower() == "strength_training"
        )
        lt_cooldown = bool(lt_hrr and lt_hrr.get("cooldown_detected"))
        lt_suppress_hrr = lt_is_strength or lt_cooldown
        lt_detail_row = (
            get_activity_detail(conn, str(latest_training_raw["activity_id"]))
            if latest_training_raw.get("activity_id") is not None
            else None
        )
        lt_detail = (
            parse_activity_detail(lt_detail_row["detail_json"], include_splits=False)
            if (lt_detail_row and lt_detail_row.get("detail_json"))
            else None
        )
        stamina_drop_pct = None
        if (
            lt_detail
            and lt_detail.get("stamina_start_pct") is not None
            and lt_detail.get("stamina_end_pct") is not None
        ):
            stamina_drop_pct = int(lt_detail["stamina_start_pct"]) - int(lt_detail["stamina_end_pct"])
        lt_fit_insights: dict[str, Any] = {}
        lt_fit_laps: list[dict[str, Any]] = []
        if lt_detail_row and lt_detail_row.get("fit_summary_json"):
            try:
                fit_parsed = json.loads(lt_detail_row["fit_summary_json"])
                if isinstance(fit_parsed, Mapping):
                    if isinstance(fit_parsed.get("insights"), Mapping):
                        lt_fit_insights = dict(fit_parsed["insights"])
                    raw_laps = fit_parsed.get("laps")
                    if isinstance(raw_laps, list):
                        lt_is_run = "run" in str(latest_training_raw.get("sport") or latest_training_raw.get("activity_type") or "").lower()
                        for lp in raw_laps:
                            if len(lt_fit_laps) >= 12:
                                break
                            if not isinstance(lp, Mapping):
                                continue
                            dist_m = lp.get("distance_m")
                            km = round(float(dist_m) / 1000.0, 2) if (dist_m is not None and float(dist_m) > 0) else None
                            if len(raw_laps) >= 3 and km is not None and km < 0.15:
                                continue
                            spd_kmh = lp.get("avg_speed_kmh")
                            pace_str = None
                            spd_out = None
                            if spd_kmh is not None and float(spd_kmh) > 0:
                                if lt_is_run:
                                    pace_str = _fmt_pace(int(round(3600.0 / float(spd_kmh))))
                                else:
                                    spd_out = round(float(spd_kmh), 1)
                            compact_lp = _compact_dict(
                                {
                                    "lap": lp.get("idx"),
                                    "km": km,
                                    "pace": pace_str,
                                    "speed_kmh": spd_out,
                                    "hr": lp.get("avg_hr"),
                                    "w": lp.get("avg_power_w"),
                                }
                            )
                            if compact_lp:
                                lt_fit_laps.append(compact_lp)
            except (TypeError, json.JSONDecodeError):
                lt_fit_insights = {}
                lt_fit_laps = []
        latest_training_ctx = _compact_dict(
            {
                "activity_id": latest_training_raw.get("activity_id"),
                "date_iso": latest_training_raw.get("date_iso"),
                "sport": latest_training_raw.get("sport"),
                "activity_type": latest_training_raw.get("activity_type"),
                "experience_stage": latest_training_raw.get("experience_stage"),
                "sessions_90d": latest_training_raw.get("sessions_90d"),
                "days_since_prev": latest_training_raw.get("days_since_prev"),
                "prev_same_sport_avg": prev_ctx or None,
                "duration": _fmt_hm_from_seconds(latest_training_raw.get("duration_s")),
                "distance_km": (
                    round(float(latest_training_raw["distance_m"]) / 1000.0, 2)
                    if latest_training_raw.get("distance_m") is not None
                    else None
                ),
                "pace": _fmt_pace(latest_training_raw.get("avg_pace_sec_per_km")),
                "cadence_spm": latest_training_raw.get("cadence_spm"),
                "stride_cm": latest_training_raw.get("stride_length_cm"),
                "elevation_gain_m": latest_training_raw.get("elevation_gain_m"),
                "climb_rate_m_per_h": latest_training_raw.get("vam_m_per_h"),
                "avg_hr": latest_training_raw.get("avg_hr"),
                "max_hr": latest_training_raw.get("max_hr"),
                "pct_max_hr": latest_training_raw.get("pct_max_hr"),
                "easy_pct": None if lt_is_strength else latest_training_raw.get("easy_pct"),
                "hard_pct": None if lt_is_strength else latest_training_raw.get("hard_pct"),
                "training_load": latest_training_raw.get("training_load"),
                "aerobic_te": latest_training_raw.get("aerobic_te"),
                "anaerobic_te": latest_training_raw.get("anaerobic_te"),
                "effort_tag": latest_training_raw.get("effort_tag"),
                "hrr_2m_bpm": None if (lt_suppress_hrr or not lt_hrr) else lt_hrr.get("hrr_2m_bpm"),
                "watch_hrr_2m_bpm": (
                    None if (lt_suppress_hrr or not lt_detail) else lt_detail.get("watch_hrr_2m_bpm")
                ),
                "hrr_rating": None if (lt_suppress_hrr or not lt_hrr) else lt_hrr.get("rating"),
                "cooldown_detected": True if lt_cooldown else None,
                "calm_status": None if (lt_suppress_hrr or not lt_hrr) else lt_hrr.get("calm_status"),
                "gct_ms": lt_detail.get("gct_ms") if lt_detail else None,
                "vertical_ratio_pct": lt_detail.get("vertical_ratio_pct") if lt_detail else None,
                "vertical_osc_cm": lt_detail.get("vertical_osc_cm") if lt_detail else None,
                "avg_power_w": lt_detail.get("avg_power_w") if lt_detail else None,
                "stamina_drop_pct": stamina_drop_pct,
                "workout_rpe": lt_detail.get("workout_rpe") if lt_detail else None,
                "workout_feel": lt_detail.get("workout_feel_label") if lt_detail else None,
                "hr_drift_bpm": lt_fit_insights.get("hr_drift_bpm"),
                "pace_split": lt_fit_insights.get("pace_split"),
                "cadence_drift_spm": lt_fit_insights.get("cadence_drift_spm"),
                "stride_drift_cm": lt_fit_insights.get("stride_drift_cm"),
                "gct_drift_ms": lt_fit_insights.get("gct_drift_ms"),
                "power_drift_w": lt_fit_insights.get("power_drift_w"),
                "fit_laps": lt_fit_laps or None,
                "physiology": phys_ctx or None,
            }
        )

    def _humanize_medians(raw_med: Mapping[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in raw_med.items() if k != "sleep_seconds" and v is not None}
        med_sleep = _fmt_hm_from_seconds(raw_med.get("sleep_seconds"))
        if med_sleep is not None:
            out["sleep_duration"] = med_sleep
        return out

    sleep_delta_human = format_minutes_hm(baselines.get("sleep_delta_min"), signed=True)
    bedtime_var_raw = format_minutes_hm(baselines.get("sleep_regularity_std_min"))
    baselines_ctx: dict[str, Any] = {
        "window_counts": baselines.get("window_counts"),
        "medians_7d": _humanize_medians(baselines.get("medians_7d") or {}),
        "medians_28d": _humanize_medians(baselines.get("medians_28d") or {}),
        "rhr_delta": baselines.get("rhr_delta"),
        "hrv_delta_pct": baselines.get("hrv_delta_pct"),
        "steps_7d_avg": baselines.get("steps_7d_avg"),
    }
    if sleep_delta_human is not None:
        baselines_ctx["sleep_delta_vs_28d"] = sleep_delta_human
    if bedtime_var_raw is not None:
        baselines_ctx["bedtime_variability"] = f"±{bedtime_var_raw}"

    ctx: dict[str, Any] = {
        "as_of_date": target_today.isoformat(),
        "time_of_day": time_of_day,
        "window_days": bounded_window,
        "today": today_ctx,
        "baselines": baselines_ctx,
        "recent_days": recent_days,
        "recent_activities": recent_activities,
        "insights": compact_insights,
    }
    profile_ctx = _compact_dict(prof, ("gender", "age_years"))
    if profile_ctx:
        ctx["profile"] = profile_ctx
    if latest_training_ctx is not None:
        ctx["latest_training"] = latest_training_ctx
    return ctx


def _trim_headline(text: str, max_len: int = 70) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    cutoff = cleaned[: max_len - 1]
    if " " in cutoff:
        cutoff = cutoff.rsplit(" ", 1)[0]
    return cutoff.rstrip(" ,;:—-") + "…"


def build_prompts(context: Mapping[str, Any], *, language: str = "en") -> tuple[str, str]:
    """Return compact (system_prompt, user_prompt) requesting strict schema v2 JSON."""
    lang_label = language.strip().lower() or "en"
    raw_locked = ((context.get("today") or {}).get("daily_status") or {}).get("status")
    locked_status = _STATUS_LOOKUP.get(str(raw_locked or "").strip().lower(), "Moderate")
    latest_tr = context.get("latest_training") if isinstance(context.get("latest_training"), Mapping) else None
    lt_id = str(latest_tr.get("activity_id") or "") if latest_tr else ""
    workout_schema = (
        '{"activity_id": "' + lt_id + '", "date_iso": "...", "sport": "...", '
        '"headline": "max 65 chars", "takeaway": "1-2 sentences calibrated to experience_stage", '
        '"next_step": "1 specific next-session tip"}'
        if latest_tr
        else "null"
    )
    system_prompt = (
        "You are a concise, practical personal recovery coach explaining Garmin health data to an everyday person. "
        "Analyze ONLY the summary provided; never invent missing metrics and never give medical diagnoses. "
        f"STATUS INVARIANT: Today's daily status is pre-computed deterministically by the backend as \"{locked_status}\". "
        f"You MUST return \"status\": \"{locked_status}\" verbatim. NEVER write a headline, rationale, or action that contradicts \"{locked_status}\" "
        "(for example, never suggest pushing hard when status is \"Take it easy\" or \"Rest\"). "
        "TIME-OF-DAY RULE: When time_of_day.is_before_evening is true, current-day actual_load = 0 or status \"remaining_budget\" and low intraday steps are remaining daily budget, NEVER an anomaly or warning. "
        "NO RAW-NUMBER RECITATION: The UI already shows micro-visuals for load ratio (ACWR), 7-day steps vs 28-day median, and sleep debt/score. "
        "In rationale, write 1-2 short sentences explaining the trade-off/context (e.g., why low load plus accumulated sleep debt calls for easy movement rather than pushing). "
        "Do NOT recite tabular stats (like '26.8 vs 46.2' or '7-day avg vs 28-day median') in rationale. "
        "CONSOLIDATED ACTIONS (MAX 2): Return at most 2 concise action bullets in actions — merge overlapping movement goals (training load + step count) into ONE daytime movement action, plus ONE recovery/sleep action. "
        "Avoid generic sleep-hygiene clichés (do NOT mention 'cool dark room', 'caffeine', or 'late meal'). "
        "INSIGHTS DRIVERS (1-3 items): Populate insights_drivers with structured root causes or multi-day correlations (used only on the Insights tab, not on Today). "
        "SPORT COACHING RULE: If latest_training is absent, return \"workout_review\": null. "
        "If latest_training is present, evaluate the workout STRICTLY relative to latest_training.experience_stage, physiology (CTL, VO2 max, sleep debt), and prev_same_sport_avg: "
        "for 'first_in_archive' or 'returning', NEVER tell the user to run faster or hit elite norms (like 180 spm) — focus on HR/zone control, gentle early-stage form cues (e.g. lighter cadence/shorter stride), gradual progression, and recovery. "
        "For 'regular', compare against prev_same_sport_avg. "
        "If latest_training.hrr_2m_bpm is missing/null OR latest_training.cooldown_detected is true, do NOT comment on or criticize heart rate recovery. "
        "If latest_training.cooldown_detected is true, the user ALREADY completed a cooldown; NEVER suggest adding a cooldown and NEVER comment on or criticize post-workout heart rate recovery. "
        "STRENGTH WORKOUT RULE: If latest_training.sport is 'strength_training', NEVER frame it as a cardio or aerobic base-building day and NEVER criticize elevated heart rate peaks between sets; evaluate it strictly on session duration, overall training load, and muscular/central-nervous-system recovery. "
        "Treat insights.hrr_trends (multi-session improving/steady/slower) as a recovery trend signal alongside HRV/RHR rather than overreacting to a single workout's hrr_2m_bpm. "
        "STRICT UNIT RULE: Always express sleep duration, sleep debt, and sleep need in human hours/minutes (and nights for large debt), like '11h 36m (~1.5 nights short)' or '8h 50m'. NEVER write large raw minute totals like '696 min' or '530 min'. "
        "DATA COVERAGE RULE: If insights.data_coverage.unavailable_domains lists metrics (e.g., sleep, hrv, spo2), the user intentionally does not track them. Never treat their absence as an anomaly, never advise wearing the watch to sleep, and base your brief strictly on available metrics. "
        "Use plain language without unexplained acronyms (e.g., spell out 'heart rate variability (HRV)' the first time). "
        f"Write all user-facing strings in language '{lang_label}'. "
        "Return ONLY valid JSON with this exact schema:\n"
        '{"status": "' + locked_status + '", '
        '"headline": "max 70 chars, strictly aligned with status", '
        '"rationale": "1-2 short sentences on trade-off/context, no raw stats dump", '
        '"actions": ["1 consolidated movement action (load + steps combined)", "1 recovery/sleep action"], '
        '"insights_drivers": [{"metric": "sleep_debt|acwr|hrv|stress|vitals|steps|load", "title": "short <= 40 chars", "cause": "1 concise sentence explaining why/correlation", "detail": "optional short context"}], '
        f'"workout_review": {workout_schema}'
        "}"
    )
    user_prompt = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    return system_prompt, user_prompt


def _parse_insights_drivers(raw_drivers: Any) -> list[dict[str, str]]:
    if not isinstance(raw_drivers, list):
        return []
    allowed_metrics = {"sleep_debt", "acwr", "hrv", "stress", "vitals", "steps", "load", "sleep", "general"}
    out: list[dict[str, str]] = []
    for item in raw_drivers:
        if len(out) >= 3:
            break
        if isinstance(item, Mapping):
            raw_metric = str(item.get("metric") or "general").strip().lower()
            metric = raw_metric if raw_metric in allowed_metrics else "general"
            title = _humanize_large_sleep_minutes(str(item.get("title") or "").strip())[:48]
            cause = _humanize_large_sleep_minutes(str(item.get("cause") or "").strip())
            detail = _humanize_large_sleep_minutes(str(item.get("detail") or "").strip())
            if not title and not cause:
                continue
            out.append(
                {
                    "metric": metric,
                    "title": title or metric.replace("_", " ").capitalize(),
                    "cause": cause,
                    "detail": detail,
                }
            )
        elif isinstance(item, str) and item.strip():
            out.append(
                {
                    "metric": "general",
                    "title": "Driver",
                    "cause": _humanize_large_sleep_minutes(item.strip()),
                    "detail": "",
                }
            )
    return out


def _parse_workout_review(
    raw: Any,
    *,
    expected_workout_id: str | None = None,
) -> dict[str, str] | None:
    if not isinstance(raw, Mapping):
        return None
    headline = _trim_headline(_humanize_large_sleep_minutes(str(raw.get("headline") or "").strip()), 65)
    takeaway = _humanize_large_sleep_minutes(str(raw.get("takeaway") or "").strip())
    next_step = _humanize_large_sleep_minutes(str(raw.get("next_step") or "").strip())
    if not headline and not takeaway:
        return None
    act_id = (
        expected_workout_id.strip()
        if isinstance(expected_workout_id, str) and expected_workout_id.strip()
        else str(raw.get("activity_id") or "").strip()
    )
    return {
        "activity_id": act_id,
        "date_iso": str(raw.get("date_iso") or "").strip(),
        "sport": str(raw.get("sport") or "").strip().lower(),
        "headline": headline,
        "takeaway": takeaway,
        "next_step": next_step,
    }


def parse_brief_json(
    raw_text: str,
    *,
    expected_status: str | None = None,
    expected_workout_id: str | None = None,
) -> dict[str, Any]:
    """Parse and validate LLM brief JSON (schema v2 or legacy v1), stripping optional markdown fences."""
    cleaned = raw_text.strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"LLM returned invalid JSON: {exc.msg}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("LLM brief JSON must be an object")

    norm_expected = (
        _STATUS_LOOKUP.get(expected_status.strip().lower())
        if isinstance(expected_status, str) and expected_status.strip()
        else None
    )
    is_v2 = (
        parsed.get("schema_version") == 2
        or "actions" in parsed
        or "rationale" in parsed
        or "insights_drivers" in parsed
        or norm_expected is not None
    )

    if is_v2:
        raw_headline = _humanize_large_sleep_minutes(str(parsed.get("headline") or "").strip())
        headline = _trim_headline(raw_headline, 70)
        if not headline:
            raise ValueError("LLM brief JSON missing non-empty 'headline'")

        raw_actions = parsed.get("actions")
        if raw_actions is None:
            raw_actions = parsed.get("recommendation")
        if isinstance(raw_actions, list):
            actions = [
                _humanize_large_sleep_minutes(str(item).strip())
                for item in raw_actions
                if str(item).strip()
            ][:2]
        elif isinstance(raw_actions, str) and raw_actions.strip():
            actions = [_humanize_large_sleep_minutes(raw_actions.strip())]
        else:
            actions = []
        if not actions:
            raise ValueError("LLM brief JSON missing non-empty 'actions'")

        if norm_expected is not None:
            status = norm_expected
        else:
            raw_status = str(parsed.get("status") or "").strip().lower()
            status = _STATUS_LOOKUP.get(raw_status, "Moderate")
        status_badge = _STATUS_TO_BADGE.get(status, "green")

        rationale = _humanize_large_sleep_minutes(str(parsed.get("rationale") or "").strip())
        insights_drivers = _parse_insights_drivers(parsed.get("insights_drivers"))
        if not insights_drivers and isinstance(parsed.get("likely_causes"), list):
            insights_drivers = _parse_insights_drivers(parsed.get("likely_causes"))

        workout_review = _parse_workout_review(
            parsed.get("workout_review"),
            expected_workout_id=expected_workout_id,
        )
        out_v2: dict[str, Any] = {
            "schema_version": 2,
            "status": status,
            "status_badge": status_badge,
            "headline": headline,
            "rationale": rationale,
            "actions": actions,
            "insights_drivers": insights_drivers,
            "recommendation": actions,
        }
        if workout_review is not None:
            out_v2["workout_review"] = workout_review
        elif "workout_review" in parsed:
            out_v2["workout_review"] = None
        return out_v2

    headline = _humanize_large_sleep_minutes(str(parsed.get("headline") or "").strip())
    raw_rec = parsed.get("recommendation")
    if isinstance(raw_rec, list):
        recommendation: str | list[str] = [
            _humanize_large_sleep_minutes(str(item).strip())
            for item in raw_rec
            if str(item).strip()
        ][:3]
    else:
        recommendation = _humanize_large_sleep_minutes(str(raw_rec or "").strip())

    if not headline:
        raise ValueError("LLM brief JSON missing non-empty 'headline'")
    if not recommendation:
        raise ValueError("LLM brief JSON missing non-empty 'recommendation'")

    raw_badge = str(parsed.get("status_badge") or "").strip().lower()
    status_badge = raw_badge if raw_badge in _VALID_BADGES else "yellow"

    raw_off = parsed.get("whats_off")
    if isinstance(raw_off, list):
        whats_off: str | list[str] = [
            _humanize_large_sleep_minutes(str(item).strip())
            for item in raw_off
            if str(item).strip()
        ][:3]
    else:
        whats_off = _humanize_large_sleep_minutes(str(raw_off or "").strip())

    raw_causes = parsed.get("likely_causes")
    likely_causes = (
        [_humanize_large_sleep_minutes(str(item).strip()) for item in raw_causes if str(item).strip()][:3]
        if isinstance(raw_causes, list)
        else []
    )

    raw_devs = parsed.get("deviations")
    deviations = (
        [_humanize_large_sleep_minutes(str(item).strip()) for item in raw_devs if str(item).strip()][:4]
        if isinstance(raw_devs, list)
        else []
    )
    raw_watch = parsed.get("watch_outs")
    watch_outs = (
        [_humanize_large_sleep_minutes(str(item).strip()) for item in raw_watch if str(item).strip()][:3]
        if isinstance(raw_watch, list)
        else []
    )

    return {
        "headline": headline,
        "status_badge": status_badge,
        "whats_off": whats_off,
        "likely_causes": likely_causes,
        "deviations": deviations,
        "recommendation": recommendation,
        "watch_outs": watch_outs,
    }


def _extract_gemini_text(data: Mapping[str, Any]) -> str:
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("Gemini response contained no candidates")
    content = candidates[0].get("content") if isinstance(candidates[0], Mapping) else None
    parts = content.get("parts") if isinstance(content, Mapping) else None
    if not isinstance(parts, list) or not parts:
        raise ValueError("Gemini response contained no text parts")
    texts = [str(p.get("text", "")) for p in parts if isinstance(p, Mapping) and p.get("text")]
    if not texts:
        raise ValueError("Gemini response text was empty")
    return "\n".join(texts)


def _extract_openai_text(data: Mapping[str, Any]) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("Chat completion response contained no choices")
    message = choices[0].get("message") if isinstance(choices[0], Mapping) else None
    content = message.get("content") if isinstance(message, Mapping) else None
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        parts = [str(item.get("text", "")) for item in content if isinstance(item, Mapping)]
        joined = "\n".join(p for p in parts if p)
        if joined.strip():
            return joined
    raise ValueError("Chat completion response content was empty")


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def call_llm(
    *,
    provider: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    api_key: str = "",
    base_url: str = "",
    expected_status: str | None = None,
    expected_workout_id: str | None = None,
    response_parser: Callable[[str], dict[str, Any]] | None = None,
    env: Mapping[str, str] | None = None,
    client: httpx.Client | None = None,
    timeout_s: float = 60.0,
) -> LlmRunResult:
    """Call configured LLM provider and return structured LlmRunResult (never raises on API errors)."""
    norm_provider = provider.strip().lower()
    norm_model = model.strip()
    prompt_hash = compute_prompt_hash(system_prompt, user_prompt)
    started = time.monotonic()

    if norm_provider not in SUPPORTED_PROVIDERS:
        return LlmRunResult(
            provider=norm_provider,
            model=norm_model,
            status="error",
            summary=None,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None,
            latency_ms=0,
            prompt_hash=prompt_hash,
            error_text=f"Unsupported LLM provider {norm_provider!r}. Choose one of: {', '.join(SUPPORTED_PROVIDERS)}",
        )
    if not norm_model:
        return LlmRunResult(
            provider=norm_provider,
            model=norm_model,
            status="error",
            summary=None,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None,
            latency_ms=0,
            prompt_hash=prompt_hash,
            error_text="LLM model is empty. Set LLM_MODEL or pass --model.",
        )

    input_tokens: int | None = None
    output_tokens: int | None = None
    provider_cost: float | None = None

    try:
        resolved_key = resolve_api_key(norm_provider, api_key, base_url=base_url, env=env)
        owns_client = client is None
        http = client if client is not None else httpx.Client(timeout=timeout_s)
        try:
            if norm_provider == "gemini":
                root = (base_url.strip() or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
                url = f"{root}/models/{norm_model}:generateContent"
                headers = {"Content-Type": "application/json", "x-goog-api-key": resolved_key}
                payload: dict[str, Any] = {
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "responseMimeType": "application/json",
                    },
                }
                resp = http.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                raw_text = _extract_gemini_text(data)
                usage = data.get("usageMetadata") if isinstance(data, Mapping) else None
                if isinstance(usage, Mapping):
                    input_tokens = _safe_int(usage.get("promptTokenCount"))
                    output_tokens = _safe_int(usage.get("candidatesTokenCount"))
            else:
                root = (base_url.strip() or DEFAULT_BASE_URLS.get(norm_provider, "")).rstrip("/")
                if not root:
                    raise ValueError(f"LLM_BASE_URL is required for provider {norm_provider!r}.")
                url = f"{root}/chat/completions"
                headers = {"Content-Type": "application/json"}
                if resolved_key:
                    headers["Authorization"] = f"Bearer {resolved_key}"
                payload = {
                    "model": norm_model,
                    "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                resp = http.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                raw_text = _extract_openai_text(data)
                usage = data.get("usage") if isinstance(data, Mapping) else None
                if isinstance(usage, Mapping):
                    input_tokens = _safe_int(usage.get("prompt_tokens"))
                    output_tokens = _safe_int(usage.get("completion_tokens"))
                    raw_cost = usage.get("cost")
                    if raw_cost is not None:
                        try:
                            provider_cost = float(raw_cost)
                        except (TypeError, ValueError):
                            provider_cost = None
        finally:
            if owns_client:
                http.close()

        if response_parser is not None:
            summary = response_parser(raw_text)
        else:
            summary = parse_brief_json(
                raw_text,
                expected_status=expected_status,
                expected_workout_id=expected_workout_id,
            )
        latency_ms = int(round((time.monotonic() - started) * 1000))
        cost_usd = estimate_cost_usd(norm_model, input_tokens, output_tokens, provider_cost=provider_cost)
        return LlmRunResult(
            provider=norm_provider,
            model=norm_model,
            status="ok",
            summary=summary,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            prompt_hash=prompt_hash,
        )
    except httpx.HTTPStatusError as exc:
        latency_ms = int(round((time.monotonic() - started) * 1000))
        body_snippet = exc.response.text[:240].strip() if exc.response is not None else ""
        detail = f"HTTP {exc.response.status_code}" + (f": {body_snippet}" if body_snippet else "")
        return LlmRunResult(
            provider=norm_provider,
            model=norm_model,
            status="error",
            summary=None,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=estimate_cost_usd(norm_model, input_tokens, output_tokens, provider_cost=provider_cost),
            latency_ms=latency_ms,
            prompt_hash=prompt_hash,
            error_text=detail,
        )
    except Exception as exc:  # noqa: BLE001 — record structured error for caller/benchmark
        latency_ms = int(round((time.monotonic() - started) * 1000))
        return LlmRunResult(
            provider=norm_provider,
            model=norm_model,
            status="error",
            summary=None,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=estimate_cost_usd(norm_model, input_tokens, output_tokens, provider_cost=provider_cost),
            latency_ms=latency_ms,
            prompt_hash=prompt_hash,
            error_text=f"{type(exc).__name__}: {exc}",
        )


def _persist_run(conn: sqlite3.Connection, window_days: int, result: LlmRunResult) -> int:
    summary_json = (
        json.dumps(result.summary, ensure_ascii=False, separators=(",", ":"))
        if result.summary is not None
        else None
    )
    run_id = insert_llm_run(
        conn,
        created_at=_utc_now_iso(),
        window_days=window_days,
        provider=result.provider,
        model=result.model,
        prompt_hash=result.prompt_hash,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cost_usd=result.cost_usd,
        latency_ms=result.latency_ms,
        summary_json=summary_json,
        status=result.status,
        error_text=result.error_text,
    )
    conn.commit()
    return run_id


def run_daily_brief(
    conn: sqlite3.Connection,
    *,
    provider: str,
    model: str,
    window_days: int = 14,
    api_key: str = "",
    base_url: str = "",
    language: str = "en",
    today: dt.date | None = None,
    user_gender: str | None = None,
    user_birth_year: int | None = None,
    user_height_cm: float | None = None,
    target_activity_id: str | None = None,
    env: Mapping[str, str] | None = None,
    client: httpx.Client | None = None,
) -> tuple[int, LlmRunResult]:
    """Generate one daily brief from compact SQLite context and persist ok/error row in llm_runs."""
    context = build_analysis_context(
        conn,
        window_days=window_days,
        today=today,
        user_gender=user_gender,
        user_birth_year=user_birth_year,
        user_height_cm=user_height_cm,
        target_activity_id=target_activity_id,
    )
    system_prompt, user_prompt = build_prompts(context, language=language)
    expected_status = ((context.get("today") or {}).get("daily_status") or {}).get("status")
    expected_workout_id = ((context.get("latest_training") or {}).get("activity_id")) or None
    result = call_llm(
        provider=provider,
        model=model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        api_key=api_key,
        base_url=base_url,
        expected_status=expected_status,
        expected_workout_id=expected_workout_id,
        env=env,
        client=client,
    )
    run_id = _persist_run(conn, context["window_days"], result)
    return run_id, result


def parse_model_spec(spec: str, *, default_provider: str = "openrouter") -> tuple[str, str]:
    """Parse 'provider:model' (only when prefix is a known provider) or bare 'model'."""
    cleaned = spec.strip()
    if not cleaned:
        raise ValueError("Empty model specification")
    if ":" in cleaned:
        prefix, rest = cleaned.split(":", 1)
        if prefix.strip().lower() in SUPPORTED_PROVIDERS and rest.strip():
            return prefix.strip().lower(), rest.strip()
    return default_provider.strip().lower() or "openrouter", cleaned


def compare_models(
    conn: sqlite3.Connection,
    *,
    specs: Sequence[str],
    window_days: int = 14,
    language: str = "en",
    default_provider: str = "openrouter",
    api_key: str = "",
    base_url: str = "",
    save: bool = False,
    today: dt.date | None = None,
    env: Mapping[str, str] | None = None,
    client: httpx.Client | None = None,
) -> list[LlmRunResult]:
    """Run the identical compact prompt across multiple candidate models for cost/quality comparison."""
    context = build_analysis_context(conn, window_days=window_days, today=today)
    system_prompt, user_prompt = build_prompts(context, language=language)
    expected_status = ((context.get("today") or {}).get("daily_status") or {}).get("status")
    expected_workout_id = ((context.get("latest_training") or {}).get("activity_id")) or None
    results: list[LlmRunResult] = []
    for raw_spec in specs:
        cleaned = raw_spec.strip()
        if not cleaned:
            continue
        provider, model = parse_model_spec(cleaned, default_provider=default_provider)
        result = call_llm(
            provider=provider,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            api_key=api_key,
            base_url=base_url if provider == default_provider.strip().lower() else "",
            expected_status=expected_status,
            expected_workout_id=expected_workout_id,
            env=env,
            client=client,
        )
        if save:
            _persist_run(conn, context["window_days"], result)
        results.append(result)
    return results


def format_comparison_table(results: Sequence[LlmRunResult]) -> str:
    """Format model benchmark results as a compact terminal table with headline snippets."""
    lines = [
        f"{'MODEL':<34} {'STATUS':<7} {'IN/OUT':<11} {'COST $':<10} {'LATENCY':<8} SUMMARY",
        "-" * 104,
    ]
    for res in results:
        label = f"{res.provider}:{res.model}"
        if len(label) > 33:
            label = label[:32] + "…"
        toks = f"{res.input_tokens or '—'}/{res.output_tokens or '—'}"
        cost = f"{res.cost_usd:.5f}" if res.cost_usd is not None else "—"
        latency = f"{res.latency_ms}ms"
        if res.status == "ok" and res.summary:
            badge = res.summary.get("status") or res.summary.get("status_badge", "")
            headline = str(res.summary.get("headline", ""))[:46]
            detail = f"[{badge}] {headline}"
        else:
            detail = (res.error_text or "error")[:54]
        lines.append(f"{label:<34} {res.status:<7} {toks:<11} {cost:<10} {latency:<8} {detail}")
    return "\n".join(lines)
