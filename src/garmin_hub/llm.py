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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from garmin_hub.analytics import (
    classify_vo2_max,
    compute_active_minutes,
    compute_acwr,
    compute_baselines,
    compute_daily_load_target,
    compute_readiness,
    compute_weight_analytics,
    enrich_activity,
    format_minutes_hm,
    has_core_daily_metrics,
    select_latest_vo2_max,
)
from garmin_hub.db import insert_llm_run, user_today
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
    user_gender: str | None = None,
    user_birth_year: int | None = None,
    user_height_cm: float | None = None,
) -> dict[str, Any]:
    """Build compact, PII-free numeric context from local SQLite (no activity names or GPS)."""
    bounded_window = max(1, min(90, int(window_days)))
    target_today = today if today is not None else user_today(conn)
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
        SELECT {", ".join(ACTIVITY_SNAPSHOT_FIELDS)}, raw_json
        FROM activities
        WHERE date_iso BETWEEN ? AND ?
        ORDER BY COALESCE(start_time_utc, start_time_local, date_iso) DESC
        LIMIT 10
        """,
        (window_start, target_today.isoformat()),
    ).fetchall()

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
        today_ctx["today_load_target"] = _compact_dict(
            load_target,
            ("min_load", "max_load", "actual_load", "status", "band_label", "days_on_target_7d", "tracked_days_7d"),
        )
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

    recent_activities: list[dict[str, Any]] = []
    for row in act_rows:
        enriched = enrich_activity(dict(row), hr_zone_bounds=hr_bounds)
        dur_s = enriched.get("moving_duration_s") or enriched.get("duration_s")
        dist_m = enriched.get("distance_m")
        item: dict[str, Any] = {
            "date_iso": enriched.get("date_iso"),
            "activity_type": enriched.get("activity_type"),
            "effort_tag": enriched.get("effort_tag"),
            "duration": _fmt_hm_from_seconds(dur_s),
            "distance_km": round(float(dist_m) / 1000.0, 2) if dist_m is not None else None,
            "avg_hr": enriched.get("avg_hr"),
            "training_load": enriched.get("training_load"),
            "diff_body_battery": enriched.get("diff_body_battery"),
        }
        recent_activities.append(_compact_dict(item))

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
    return ctx


def build_prompts(context: Mapping[str, Any], *, language: str = "en") -> tuple[str, str]:
    """Return compact (system_prompt, user_prompt) requesting plain-English structured JSON."""
    lang_label = language.strip().lower() or "en"
    system_prompt = (
        "You are a clear, practical personal recovery coach explaining Garmin health data to an everyday person. "
        "Analyze ONLY the summary provided; never invent missing metrics and never give medical diagnoses. "
        "Use plain language without unexplained acronyms (e.g., say 'heart rate variability (HRV)' or 'resting heart rate' the first time). "
        "STRICT UNIT RULE: Always express sleep duration, sleep debt, and sleep need in human hours/minutes (and nights for large debt), "
        "like '11h 36m (~1.5 nights short)' or '8h 50m'. NEVER write large raw minute totals like '696 min' or '530 min'. "
        "DATA COVERAGE RULE: If insights.data_coverage.unavailable_domains lists metrics (e.g., sleep, hrv, spo2), the user intentionally does not track them (e.g., does not wear the watch overnight). Never treat their absence as an anomaly, never advise wearing the watch to sleep, and base your brief strictly on the available daytime and activity metrics. "
        "STYLE RULE: Be ultra-concise and scannable — no filler paragraphs and no generic sleep-hygiene lectures (do NOT mention 'cool dark room', 'caffeine', or 'late meal' in the action list). "
        "NEVER list normal in-range metrics (such as balanced HRV) or incomplete morning step counts inside whats_off. "
        "Each bullet in whats_off must include the concrete number and baseline; each bullet in recommendation must be a single short action line prefixed with a short topic (e.g. 'Load:', 'Tonight:', 'Watch:'). "
        f"Write all user-facing strings in language '{lang_label}'. "
        "Return ONLY valid JSON with this exact schema:\n"
        '{"headline": "short <= 80 char plain-English takeaway", '
        '"status_badge": "green|yellow|red", '
        '"whats_off": ["2-3 short bullets of real deviations with number + baseline, or empty array if all normal"], '
        '"likely_causes": ["up to 3 short everyday non-medical possible causes, or empty array if all normal"], '
        '"recommendation": ["2-3 short one-line action bullets prefixed like Load:/Tonight:/Watch:"], '
        '"deviations": [], '
        '"watch_outs": ["up to 2 short cautions in human units, or empty array"]}'
    )
    user_prompt = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    return system_prompt, user_prompt


def parse_brief_json(raw_text: str) -> dict[str, Any]:
    """Parse and validate structured LLM brief JSON, stripping optional markdown fences."""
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

        summary = parse_brief_json(raw_text)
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
    )
    system_prompt, user_prompt = build_prompts(context, language=language)
    result = call_llm(
        provider=provider,
        model=model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        api_key=api_key,
        base_url=base_url,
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
            badge = res.summary.get("status_badge", "")
            headline = str(res.summary.get("headline", ""))[:46]
            detail = f"[{badge}] {headline}"
        else:
            detail = (res.error_text or "error")[:54]
        lines.append(f"{label:<34} {res.status:<7} {toks:<11} {cost:<10} {latency:<8} {detail}")
    return "\n".join(lines)
