"""Deterministic baselines, deltas, sleep regularity, VO2 max/weight selectors, and proxy metrics."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

BASELINE_METRICS = (
    "resting_hr",
    "hrv_last_night",
    "sleep_seconds",
    "steps",
    "body_battery_high",
)

CORE_DAILY_METRIC_FIELDS = (
    "steps",
    "resting_hr",
    "body_battery_high",
    "body_battery_latest",
    "sleep_seconds",
    "hrv_last_night",
    "stress_avg",
    "active_kcal",
    "floors_ascended",
    "intensity_moderate_min",
    "intensity_vigorous_min",
)


def has_core_daily_metrics(row: Mapping[str, Any]) -> bool:
    """Return True when a daily_metrics row contains non-weight core telemetry."""
    return any(row.get(field) is not None for field in CORE_DAILY_METRIC_FIELDS)


def _clamp_score(value: float) -> int:
    return int(round(max(0.0, min(100.0, value))))


def format_minutes_hm(minutes: float | int | None, *, signed: bool = False) -> str | None:
    """Format minute counts in human units (e.g. '11h 36m', '-1h 05m', '45m')."""
    val = _as_float(minutes)
    if val is None:
        return None
    total = int(round(val))
    prefix = ""
    if signed:
        if total > 0:
            prefix = "+"
        elif total < 0:
            prefix = "-"
    elif total < 0:
        prefix = "-"
    abs_min = abs(total)
    hours, rem = divmod(abs_min, 60)
    if hours > 0 and rem > 0:
        return f"{prefix}{hours}h {rem}m"
    if hours > 0:
        return f"{prefix}{hours}h"
    return f"{prefix}{rem}m"


def _parse_date(value: Any) -> dt.date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _numeric_values(rows: Sequence[Mapping[str, Any]], field: str) -> list[float]:
    values: list[float] = []
    for row in rows:
        parsed = _as_float(row.get(field))
        if parsed is not None:
            values.append(parsed)
    return values


def _median_or_none(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return round(float(statistics.median(values)), 2)


def _mean_or_none(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return round(float(statistics.fmean(values)), 2)


def _sleep_start_minutes_wrapped(raw_ts: Any) -> float | None:
    """Convert epoch seconds/ms timestamp to minutes relative to midnight in [-720, 720]."""
    ts_val = _as_float(raw_ts)
    if ts_val is None:
        return None
    if abs(ts_val) > 10_000_000_000:
        ts_val /= 1000.0
    try:
        parsed = dt.datetime.fromtimestamp(ts_val, tz=dt.UTC)
    except (OverflowError, OSError, ValueError):
        return None
    minutes = parsed.hour * 60 + parsed.minute + parsed.second / 60.0
    if minutes >= 720.0:
        minutes -= 1440.0
    return minutes


def _filter_window(
    rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    days: int,
) -> list[Mapping[str, Any]]:
    start = today - dt.timedelta(days=days - 1)
    result: list[Mapping[str, Any]] = []
    for row in rows:
        day = _parse_date(row.get("date_iso"))
        if day is not None and start <= day <= today:
            result.append(row)
    return result


def compute_active_minutes(row: Mapping[str, Any]) -> int | None:
    """Compute Garmin intensity minutes total (moderate + 2 * vigorous)."""
    mod = _as_float(row.get("intensity_moderate_min"))
    vig = _as_float(row.get("intensity_vigorous_min"))
    if mod is None and vig is None:
        return None
    return int(round((mod or 0.0) + 2.0 * (vig or 0.0)))


def compute_baselines(
    daily_rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
) -> dict[str, Any]:
    """Compute deterministic 7d/28d/90d medians, deltas, and 14d sleep regularity."""
    core_rows = [row for row in daily_rows if has_core_daily_metrics(row)]
    rows_7d = _filter_window(core_rows, today=today, days=7)
    rows_14d = _filter_window(core_rows, today=today, days=14)
    rows_28d = _filter_window(core_rows, today=today, days=28)
    rows_90d = _filter_window(core_rows, today=today, days=90)

    medians_7d = {m: _median_or_none(_numeric_values(rows_7d, m)) for m in BASELINE_METRICS}
    medians_28d = {m: _median_or_none(_numeric_values(rows_28d, m)) for m in BASELINE_METRICS}
    medians_90d = {m: _median_or_none(_numeric_values(rows_90d, m)) for m in BASELINE_METRICS}

    rhr_delta: float | None = None
    if medians_7d["resting_hr"] is not None and medians_28d["resting_hr"] is not None:
        rhr_delta = round(medians_7d["resting_hr"] - medians_28d["resting_hr"], 2)

    hrv_delta_pct: float | None = None
    if medians_7d["hrv_last_night"] is not None and medians_28d["hrv_last_night"]:
        hrv_delta_pct = round(
            ((medians_7d["hrv_last_night"] - medians_28d["hrv_last_night"]) / medians_28d["hrv_last_night"]) * 100.0,
            2,
        )

    sleep_delta_min: float | None = None
    if medians_7d["sleep_seconds"] is not None and medians_28d["sleep_seconds"] is not None:
        sleep_delta_min = round((medians_7d["sleep_seconds"] - medians_28d["sleep_seconds"]) / 60.0, 1)

    sleep_starts = [
        wrapped
        for row in rows_14d
        if (wrapped := _sleep_start_minutes_wrapped(row.get("sleep_start_ts"))) is not None
    ]
    sleep_regularity_std_min = round(float(statistics.pstdev(sleep_starts)), 1) if len(sleep_starts) >= 2 else None

    return {
        "window_counts": {
            "days_7d": len(rows_7d),
            "days_14d": len(rows_14d),
            "days_28d": len(rows_28d),
            "days_90d": len(rows_90d),
        },
        "medians_7d": medians_7d,
        "medians_28d": medians_28d,
        "medians_90d": medians_90d,
        "rhr_delta": rhr_delta,
        "hrv_delta_pct": hrv_delta_pct,
        "sleep_delta_min": sleep_delta_min,
        "steps_7d_avg": _mean_or_none(_numeric_values(rows_7d, "steps")),
        "sleep_regularity_std_min": sleep_regularity_std_min,
    }


def compute_window_comparison(
    daily_rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    window_days: int,
    baseline_days: int,
) -> dict[str, Any]:
    """Compare medians and deltas between arbitrary recent window and baseline windows."""
    core_rows = [row for row in daily_rows if has_core_daily_metrics(row)]
    recent_rows = _filter_window(core_rows, today=today, days=window_days)
    base_rows = _filter_window(core_rows, today=today, days=baseline_days)

    recent_med = {m: _median_or_none(_numeric_values(recent_rows, m)) for m in BASELINE_METRICS}
    base_med = {m: _median_or_none(_numeric_values(base_rows, m)) for m in BASELINE_METRICS}

    rhr_delta: float | None = None
    if recent_med["resting_hr"] is not None and base_med["resting_hr"] is not None:
        rhr_delta = round(recent_med["resting_hr"] - base_med["resting_hr"], 2)

    hrv_delta_pct: float | None = None
    if recent_med["hrv_last_night"] is not None and base_med["hrv_last_night"]:
        hrv_delta_pct = round(
            ((recent_med["hrv_last_night"] - base_med["hrv_last_night"]) / base_med["hrv_last_night"]) * 100.0,
            2,
        )

    sleep_delta_min: float | None = None
    if recent_med["sleep_seconds"] is not None and base_med["sleep_seconds"] is not None:
        sleep_delta_min = round((recent_med["sleep_seconds"] - base_med["sleep_seconds"]) / 60.0, 1)

    return {
        "window_days": window_days,
        "baseline_days": baseline_days,
        "window_count": len(recent_rows),
        "baseline_count": len(base_rows),
        "window_medians": recent_med,
        "baseline_medians": base_med,
        "rhr_delta": rhr_delta,
        "hrv_delta_pct": hrv_delta_pct,
        "sleep_delta_min": sleep_delta_min,
    }


def select_latest_vo2_max(
    vo2_rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
) -> dict[str, Any] | None:
    """Select the newest record carrying a non-null VO2 max plus latest fitness age."""
    sorted_rows = sorted(
        (dict(row) for row in vo2_rows if _parse_date(row.get("date_iso")) is not None),
        key=lambda r: str(r["date_iso"]),
        reverse=True,
    )

    latest_fitness_age: float | None = None
    latest_achievable: float | None = None
    for row in sorted_rows:
        if latest_fitness_age is None and row.get("fitness_age") is not None:
            latest_fitness_age = float(row["fitness_age"])
        if latest_achievable is None and row.get("achievable_fitness_age") is not None:
            latest_achievable = float(row["achievable_fitness_age"])
        if latest_fitness_age is not None and latest_achievable is not None:
            break

    for row in sorted_rows:
        sport: str | None = None
        value: float | None = None
        for key, label in (
            ("vo2_max_generic", "generic"),
            ("vo2_max_running", "running"),
            ("vo2_max_cycling", "cycling"),
        ):
            raw = row.get(key)
            if raw is not None:
                sport = label
                value = float(raw)
                break
        if value is not None:
            recorded_date = _parse_date(row["date_iso"])
            days_ago = (today - recorded_date).days if recorded_date is not None else None
            return {
                "value": value,
                "sport": sport,
                "recorded_date": row["date_iso"],
                "days_ago": days_ago,
                "fitness_age": latest_fitness_age,
                "achievable_fitness_age": latest_achievable,
            }

    if latest_fitness_age is not None or latest_achievable is not None:
        return {
            "value": None,
            "sport": None,
            "recorded_date": None,
            "days_ago": None,
            "fitness_age": latest_fitness_age,
            "achievable_fitness_age": latest_achievable,
        }
    return None


def select_latest_weight(
    daily_rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
) -> dict[str, Any] | None:
    """Return latest non-null weight_kg reading and ~30-day delta."""
    readings: list[tuple[dt.date, float]] = []
    for row in daily_rows:
        day = _parse_date(row.get("date_iso"))
        weight = _as_float(row.get("weight_kg"))
        if day is not None and weight is not None and weight > 0:
            readings.append((day, weight))
    if not readings:
        return None
    readings.sort(key=lambda item: item[0])
    latest_day, latest_weight = readings[-1]
    target_day = latest_day - dt.timedelta(days=30)
    older_candidates = [item for item in readings[:-1] if item[0] <= target_day]
    ref_weight = older_candidates[-1][1] if older_candidates else (readings[0][1] if len(readings) > 1 else None)
    delta_30d = round(latest_weight - ref_weight, 2) if ref_weight is not None else None
    return {
        "value": round(latest_weight, 2),
        "recorded_date": latest_day.isoformat(),
        "days_ago": (today - latest_day).days,
        "delta_30d": delta_30d,
    }


def _load_by_date(activities: Sequence[Mapping[str, Any]]) -> dict[dt.date, float]:
    totals: dict[dt.date, float] = {}
    for act in activities:
        day = _parse_date(act.get("date_iso"))
        if day is None:
            continue
        load, _ = compute_activity_load(act)
        if load is not None and load > 0:
            totals[day] = totals.get(day, 0.0) + load
    return totals


_HR_ZONE_WEIGHTS = {1: 0.5, 2: 1.0, 3: 2.0, 4: 3.5, 5: 5.0}


def _zone_trimp_load(act: Mapping[str, Any]) -> float | None:
    """Estimate training load from HR zone durations when Garmin training_load is absent."""
    raw_zones = act.get("hr_zones")
    weighted_min = 0.0
    found = False
    if isinstance(raw_zones, Sequence) and not isinstance(raw_zones, (str, bytes)):
        for z in raw_zones:
            if not isinstance(z, Mapping):
                continue
            zn = _as_float(z.get("zone"))
            sec = _as_float(z.get("seconds"))
            if zn is not None and sec is not None and sec > 0 and int(zn) in _HR_ZONE_WEIGHTS:
                weighted_min += (sec / 60.0) * _HR_ZONE_WEIGHTS[int(zn)]
                found = True
    if not found:
        raw_text = act.get("raw_json")
        raw: Mapping[str, Any] = {}
        if isinstance(raw_text, str) and raw_text.strip():
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, Mapping):
                    raw = parsed
            except (TypeError, json.JSONDecodeError):
                raw = {}
        elif isinstance(raw_text, Mapping):
            raw = raw_text
        for zone, weight in _HR_ZONE_WEIGHTS.items():
            sec = _as_float(raw.get(f"hrTimeInZone_{zone}"))
            if sec is not None and sec > 0:
                weighted_min += (sec / 60.0) * weight
                found = True
    return round(weighted_min, 1) if found and weighted_min > 0 else None


def compute_activity_load(act: Mapping[str, Any]) -> tuple[float | None, str | None]:
    """Return (load, source) preferring Garmin training_load, falling back to zone-weighted TRIMP."""
    load = _as_float(act.get("training_load"))
    if load is not None and load > 0:
        return round(load, 1), "garmin_load"
    trimp = _zone_trimp_load(act)
    if trimp is not None:
        return trimp, "trimp_fallback"
    return None, None


def _pmc_load_by_date(activities: Sequence[Mapping[str, Any]]) -> tuple[dict[dt.date, float], int]:
    totals: dict[dt.date, float] = {}
    fallback_count = 0
    for act in activities:
        day = _parse_date(act.get("date_iso"))
        if day is None:
            continue
        load, source = compute_activity_load(act)
        if load is not None and load > 0:
            totals[day] = totals.get(day, 0.0) + load
            if source == "trimp_fallback":
                fallback_count += 1
    return totals, fallback_count


def _build_pmc_timeline(
    totals: Mapping[dt.date, float],
    *,
    end_date: dt.date,
) -> dict[dt.date, tuple[float, float, float]]:
    """Return {date: (ctl, atl, same_day_tsb)} across continuous daily grid from earliest load day."""
    if not totals:
        return {}
    earliest = min(totals.keys())
    if earliest > end_date:
        return {}
    ctl = 0.0
    atl = 0.0
    timeline: dict[dt.date, tuple[float, float, float]] = {}
    day = earliest
    while day <= end_date:
        load = totals.get(day, 0.0)
        ctl = ctl + (load - ctl) / 42.0
        atl = atl + (load - atl) / 7.0
        timeline[day] = (ctl, atl, ctl - atl)
        day += dt.timedelta(days=1)
    return timeline


def _classify_form_status(
    tsb: float,
    *,
    ctl: float | None = None,
    atl: float | None = None,
) -> str:
    if tsb >= 0.0 and (
        (ctl is not None and ctl < 15.0)
        or (ctl is not None and ctl > 0 and atl is not None and (atl / ctl) < 0.75)
    ):
        return "light"
    if tsb > 5.0:
        return "fresh"
    if tsb >= -10.0:
        return "optimal"
    if tsb >= -20.0:
        return "productive"
    if tsb >= -30.0:
        return "fatigued"
    return "overreaching"


def compute_pmc(
    activities: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
) -> dict[str, Any]:
    """Compute TrainingPeaks-style PMC (CTL 42d, ATL 7d, same-day TSB, load_ratio, relative 7d Ramp Rate)."""
    totals, fallback_count = _pmc_load_by_date(activities)
    valid_days = [d for d in totals if d <= today]
    if not valid_days:
        return {
            "ctl": None,
            "atl": None,
            "tsb": None,
            "load_ratio": None,
            "ramp_rate_7d": None,
            "ramp_rate_pct": None,
            "ramp_warning": None,
            "form_status": "insufficient_data",
            "confidence": "insufficient_data",
            "history_days": 0,
            "fallback_load_count": 0,
        }

    earliest = min(valid_days)
    history_days = (today - earliest).days + 1
    timeline = _build_pmc_timeline(totals, end_date=today)
    ctl_raw, atl_raw, tsb_raw = timeline[today]

    if history_days < 7:
        return {
            "ctl": None,
            "atl": None,
            "tsb": None,
            "load_ratio": None,
            "ramp_rate_7d": None,
            "ramp_rate_pct": None,
            "ramp_warning": None,
            "form_status": "insufficient_data",
            "confidence": "insufficient_data",
            "history_days": history_days,
            "fallback_load_count": fallback_count,
        }
    if history_days < 28:
        return {
            "ctl": None,
            "atl": round(atl_raw, 1),
            "tsb": None,
            "load_ratio": None,
            "ramp_rate_7d": None,
            "ramp_rate_pct": None,
            "ramp_warning": None,
            "form_status": "warming_up",
            "confidence": "atl_only",
            "history_days": history_days,
            "fallback_load_count": fallback_count,
        }

    confidence = "high" if history_days >= 42 else "warming_up"
    ctl_val = round(ctl_raw, 1)
    atl_val = round(atl_raw, 1)
    tsb_val = round(ctl_val - atl_val, 1)
    load_ratio = round(atl_raw / ctl_raw, 2) if ctl_raw > 0 else None
    ramp_rate_7d: float | None = None
    ramp_rate_pct: float | None = None
    ramp_warning: str | None = None
    if history_days >= 35:
        prev_day = today - dt.timedelta(days=7)
        if prev_day in timeline:
            prev_ctl = timeline[prev_day][0]
            ramp_rate_7d = round(ctl_raw - prev_ctl, 1)
            if prev_ctl > 0:
                ramp_rate_pct = round(((ctl_raw - prev_ctl) / prev_ctl) * 100.0, 1)
            if ramp_rate_7d > 8.0 or (ramp_rate_pct is not None and ramp_rate_pct > 20.0):
                ramp_warning = "high"
            elif ramp_rate_7d > 5.0 or (ramp_rate_pct is not None and ramp_rate_pct > 10.0):
                ramp_warning = "elevated"
            elif ramp_rate_pct is not None and ramp_rate_pct <= -8.0:
                ramp_warning = "declining"
            else:
                ramp_warning = "normal"

    return {
        "ctl": ctl_val,
        "atl": atl_val,
        "tsb": tsb_val,
        "load_ratio": load_ratio,
        "ramp_rate_7d": ramp_rate_7d,
        "ramp_rate_pct": ramp_rate_pct,
        "ramp_warning": ramp_warning,
        "form_status": _classify_form_status(tsb_val, ctl=ctl_raw, atl=atl_raw),
        "confidence": confidence,
        "history_days": history_days,
        "fallback_load_count": fallback_count,
    }


def compute_daily_pmc_series(
    activities: Sequence[Mapping[str, Any]],
    dates: Sequence[str],
) -> dict[str, dict[str, float | None]]:
    """Compute daily {ctl, atl, tsb} series aligned to `dates`, honoring warm-up thresholds."""
    parsed_dates = [d for raw in dates if (d := _parse_date(raw)) is not None]
    totals, _ = _pmc_load_by_date(activities)
    if not parsed_dates or not totals:
        return {raw: {"ctl": None, "atl": None, "tsb": None} for raw in dates}
    earliest = min(totals.keys())
    timeline = _build_pmc_timeline(totals, end_date=max(parsed_dates))
    out: dict[str, dict[str, float | None]] = {}
    for raw_date in dates:
        day = _parse_date(raw_date)
        if day is None or day not in timeline:
            out[raw_date] = {"ctl": None, "atl": None, "tsb": None}
            continue
        history_days = (day - earliest).days + 1
        ctl_raw, atl_raw, tsb_raw = timeline[day]
        if history_days < 7:
            out[raw_date] = {"ctl": None, "atl": None, "tsb": None}
        elif history_days < 28:
            out[raw_date] = {"ctl": None, "atl": round(atl_raw, 1), "tsb": None}
        else:
            out[raw_date] = {"ctl": round(ctl_raw, 1), "atl": round(atl_raw, 1), "tsb": round(tsb_raw, 1)}
    return out


def compute_acwr(
    activities: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    min_history_days: int = 14,
) -> dict[str, Any]:
    """Compute Acute (7d) : Chronic (28d weekly avg) Training Load Ratio proxy."""
    totals = _load_by_date(activities)
    start_7d = today - dt.timedelta(days=6)
    start_28d = today - dt.timedelta(days=27)

    acute_7d = sum(load for day, load in totals.items() if start_7d <= day <= today)
    sum_28d = sum(load for day, load in totals.items() if start_28d <= day <= today)
    chronic_weekly = sum_28d / 4.0

    earliest_day = min(totals.keys()) if totals else None
    has_min_history = earliest_day is not None and (today - earliest_day).days + 1 >= min_history_days

    if not has_min_history or chronic_weekly <= 0:
        return {
            "ratio": None,
            "acute_7d": round(acute_7d, 1),
            "chronic_28d_weekly": round(chronic_weekly, 1) if has_min_history else 0.0,
            "status": "insufficient_data",
            "is_estimate": True,
        }

    ratio = round(acute_7d / chronic_weekly, 2)
    if ratio < 0.8:
        status = "low"
    elif ratio <= 1.3:
        status = "optimal"
    elif ratio <= 1.5:
        status = "elevated"
    else:
        status = "high"

    return {
        "ratio": ratio,
        "acute_7d": round(acute_7d, 1),
        "chronic_28d_weekly": round(chronic_weekly, 1),
        "status": status,
        "is_estimate": True,
    }


def compute_daily_acwr_series(
    activities: Sequence[Mapping[str, Any]],
    dates: Sequence[str],
    *,
    min_history_days: int = 14,
) -> dict[str, float | None]:
    """Compute ACWR ratio for each ISO date string in `dates` (None until min_history_days accrued)."""
    totals = _load_by_date(activities)
    earliest_day = min(totals.keys()) if totals else None
    out: dict[str, float | None] = {}
    for raw_date in dates:
        day = _parse_date(raw_date)
        if day is None or earliest_day is None or (day - earliest_day).days + 1 < min_history_days:
            out[raw_date] = None
            continue
        start_7d = day - dt.timedelta(days=6)
        start_28d = day - dt.timedelta(days=27)
        acute = sum(load for d, load in totals.items() if start_7d <= d <= day)
        chronic = sum(load for d, load in totals.items() if start_28d <= d <= day) / 4.0
        out[raw_date] = round(acute / chronic, 2) if chronic > 0 else None
    return out


def _score_readiness_for_row(
    row: Mapping[str, Any],
    *,
    day: dt.date,
    baselines: Mapping[str, Any],
    load_totals: Mapping[dt.date, float],
) -> dict[str, Any]:
    med_28 = baselines.get("medians_28d") or {}
    raw_factors: list[tuple[str, float, float | None]] = []

    # 1. Sleep (30%): Garmin sleep_score preferred, fallback to duration vs 7.5h target.
    sleep_score = _as_float(row.get("sleep_score"))
    if sleep_score is None:
        sleep_sec = _as_float(row.get("sleep_seconds"))
        if sleep_sec is not None:
            sleep_score = min(100.0, (sleep_sec / (7.5 * 3600.0)) * 90.0)
    raw_factors.append(("Sleep score & duration", 0.30, sleep_score))

    # 2. HRV vs 28d median (25%).
    hrv = _as_float(row.get("hrv_last_night"))
    hrv_base = _as_float(med_28.get("hrv_last_night"))
    hrv_score: float | None = None
    if hrv is not None and hrv_base and hrv_base > 0:
        pct_diff = ((hrv - hrv_base) / hrv_base) * 100.0
        hrv_score = 75.0 + pct_diff * 1.5
    raw_factors.append(("HRV vs 28d baseline", 0.25, hrv_score))

    # 3. Resting HR vs 28d median (15%): lower RHR than baseline raises score.
    rhr = _as_float(row.get("resting_hr"))
    rhr_base = _as_float(med_28.get("resting_hr"))
    rhr_score: float | None = None
    if rhr is not None and rhr_base is not None:
        rhr_score = 78.0 + (rhr_base - rhr) * 6.0
    raw_factors.append(("Resting HR vs 28d", 0.15, rhr_score))

    # 4. Body Battery peak & stress (20%).
    bb_peak = _as_float(row.get("body_battery_high"))
    stress = _as_float(row.get("stress_avg"))
    energy_parts: list[float] = []
    if bb_peak is not None:
        energy_parts.append(bb_peak)
    if stress is not None:
        energy_parts.append(100.0 - stress * 1.1)
    energy_score = statistics.fmean(energy_parts) if energy_parts else None
    raw_factors.append(("Body Battery & stress", 0.20, energy_score))

    # 5. Recent 3d training load fatigue (10%): only scored if load history exists.
    load_3d = sum(load_totals.get(day - dt.timedelta(days=off), 0.0) for off in range(3))
    load_score: float | None = None
    if load_totals:
        load_score = 95.0 - max(0.0, load_3d - 120.0) * 0.22
    raw_factors.append(("3d training load", 0.10, load_score))

    available = [(name, weight, score) for name, weight, score in raw_factors if score is not None]
    missing_factors = [name for name, _, score in raw_factors if score is None]
    total_weight = sum(weight for _, weight, _ in available)
    coverage_pct = int(round(total_weight * 100))
    has_physio = any(score is not None for _, _, score in raw_factors[:4])
    if not available or not has_physio or total_weight < 0.30:
        return {
            "score": None,
            "label": "Insufficient data" if available else "No data",
            "is_estimate": True,
            "coverage_pct": coverage_pct,
            "confidence": "none",
            "missing_factors": missing_factors,
            "factors": [],
        }

    confidence = "high" if coverage_pct >= 75 else ("partial" if coverage_pct >= 40 else "low")
    weighted_sum = 0.0
    factors_out: list[dict[str, Any]] = []
    for name, weight, score in available:
        clamped = _clamp_score(score)
        norm_weight = weight / total_weight
        weighted_sum += clamped * norm_weight
        factors_out.append(
            {
                "name": name,
                "weight_pct": int(round(norm_weight * 100)),
                "score": clamped,
            }
        )

    final_score = _clamp_score(weighted_sum)
    if final_score >= 80:
        label = "Good to push"
    elif final_score >= 60:
        label = "Moderate"
    else:
        label = "Recover"

    return {
        "score": final_score,
        "label": label,
        "is_estimate": True,
        "coverage_pct": coverage_pct,
        "confidence": confidence,
        "missing_factors": missing_factors,
        "factors": factors_out,
    }


def compute_readiness(
    daily_rows: Sequence[Mapping[str, Any]],
    activities: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    baselines: Mapping[str, Any],
) -> dict[str, Any]:
    """Compute transparent weighted Readiness (est., 0..100) for the latest available day."""
    dated_rows = [
        (day, row)
        for row in daily_rows
        if has_core_daily_metrics(row) and (day := _parse_date(row.get("date_iso"))) is not None and day <= today
    ]
    if not dated_rows:
        return {
            "score": None,
            "label": "No data",
            "is_estimate": True,
            "coverage_pct": 0,
            "confidence": "none",
            "missing_factors": [],
            "factors": [],
        }
    dated_rows.sort(key=lambda item: item[0])
    target_day, target_row = dated_rows[-1]
    return _score_readiness_for_row(
        target_row,
        day=target_day,
        baselines=baselines,
        load_totals=_load_by_date(activities),
    )


def compute_daily_readiness_series(
    daily_rows: Sequence[Mapping[str, Any]],
    activities: Sequence[Mapping[str, Any]],
    baselines: Mapping[str, Any],
) -> dict[str, int | None]:
    """Compute Readiness (est.) score per date_iso for trend charts."""
    load_totals = _load_by_date(activities)
    out: dict[str, int | None] = {}
    for row in daily_rows:
        raw_date = row.get("date_iso")
        day = _parse_date(raw_date)
        if not isinstance(raw_date, str) or day is None:
            continue
        out[raw_date] = _score_readiness_for_row(
            row,
            day=day,
            baselines=baselines,
            load_totals=load_totals,
        )["score"]
    return out


TRAINING_EFFECT_LABELS = {
    "RECOVERY": "Recovery",
    "AEROBIC_BASE": "Aerobic base",
    "TEMPO": "Tempo",
    "LACTATE_THRESHOLD": "Threshold",
    "VO2MAX": "VO2 max",
    "ANAEROBIC_CAPACITY": "Anaerobic",
    "SPEED": "Speed",
    "FLEXIBILITY": "Mobility",
}

WALKING_TYPES = frozenset({"walking", "hiking", "casual_walking", "speed_walking"})
ENDURANCE_TYPES = frozenset({"running", "trail_running", "treadmill_running", "cycling", "indoor_cycling", "virtual_ride", "gravel_cycling", "mountain_biking", "road_biking"})


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_m = 6_371_000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * radius_m * math.asin(min(1.0, math.sqrt(a)))


def format_sport_label(sport: str) -> str:
    """Format a Garmin activity_type key into a clean Title Case user label (strips _v2 suffixes)."""
    cleaned = re.sub(r"_v\d+$", "", (sport or "").strip().lower())
    return (cleaned or (sport or "").strip() or "other").replace("_", " ").title()


def _humanize_training_effect(raw_label: Any) -> str | None:
    if not isinstance(raw_label, str):
        return None
    cleaned = raw_label.strip().upper()
    if not cleaned or cleaned in ("UNKNOWN", "NONE", "NULL"):
        return None
    if cleaned in TRAINING_EFFECT_LABELS:
        return TRAINING_EFFECT_LABELS[cleaned]
    return cleaned.replace("_", " ").capitalize()


def _extract_hr_zones(
    raw: Mapping[str, Any],
    *,
    hr_zone_bounds: Mapping[int, Mapping[str, int]] | None = None,
) -> list[dict[str, Any]]:
    raw_secs: list[tuple[int, float]] = []
    for zone in range(1, 6):
        val = _as_float(raw.get(f"hrTimeInZone_{zone}"))
        if val is not None and val > 0:
            raw_secs.append((zone, val))
    total = sum(sec for _, sec in raw_secs)
    if total <= 0:
        return []
    exact = [(zone, sec, (sec / total) * 100.0) for zone, sec in raw_secs]
    allocations: list[list[Any]] = [
        [zone, sec, max(1, int(math.floor(p))), p - math.floor(p)]
        for zone, sec, p in exact
    ]
    diff = 100 - sum(int(item[2]) for item in allocations)
    if diff > 0:
        order = sorted(range(len(allocations)), key=lambda i: (allocations[i][3], allocations[i][1]), reverse=True)
        for i in range(diff):
            allocations[order[i % len(order)]][2] += 1
    elif diff < 0:
        for _ in range(-diff):
            candidates = [i for i, item in enumerate(allocations) if item[2] > 1]
            if not candidates:
                break
            idx = max(candidates, key=lambda i: (allocations[i][2], -allocations[i][3]))
            allocations[idx][2] -= 1
    zones: list[dict[str, Any]] = []
    for zone, sec, pct, _ in allocations:
        entry: dict[str, Any] = {"zone": zone, "label": f"Z{zone}", "seconds": int(round(sec)), "pct": int(pct)}
        bounds = hr_zone_bounds.get(zone) if hr_zone_bounds else None
        if bounds:
            entry["min_bpm"] = bounds.get("min")
            entry["max_bpm"] = bounds.get("max")
        zones.append(entry)
    return zones


def _classify_activity(
    activity_type: str | None,
    *,
    distance_m: float | None,
    elevation_gain_m: float | None,
    moving_ratio: float | None,
    avg_speed_kmh: float | None,
    hr_zones: Sequence[Mapping[str, Any]],
    training_effect_label: str | None,
) -> str | None:
    kind = (activity_type or "").strip().lower()
    zone_pct = {int(z["zone"]): int(z["pct"]) for z in hr_zones}
    z2_plus = sum(zone_pct.get(z, 0) for z in range(2, 6))

    if kind in WALKING_TYPES:
        if distance_m and distance_m >= 500 and elevation_gain_m is not None:
            gain_per_km = elevation_gain_m / (distance_m / 1000.0)
            if gain_per_km >= 50.0:
                return "Hike" if kind == "hiking" else "Hilly walk"
        if (moving_ratio is not None and moving_ratio < 0.75) or (avg_speed_kmh is not None and avg_speed_kmh < 3.5):
            return "Leisure stroll"
        if (avg_speed_kmh is not None and avg_speed_kmh >= 5.0) or z2_plus >= 25:
            return "Brisk walk"
        return "Casual walk"

    if kind in ENDURANCE_TYPES:
        if training_effect_label:
            return training_effect_label
        if zone_pct.get(4, 0) + zone_pct.get(5, 0) >= 20:
            return "Threshold"
        if zone_pct.get(3, 0) >= 30:
            return "Tempo"
        if zone_pct.get(2, 0) >= 40:
            return "Aerobic base"
        return "Easy" if hr_zones else None

    return training_effect_label


def _hrr_rating_from_2m(bpm: int | float | None) -> str | None:
    if bpm is None:
        return None
    if bpm >= 35:
        return "Excellent"
    if bpm >= 25:
        return "Good"
    if bpm >= 15:
        return "Fair"
    return "Slow"


def _feel_label_from_garmin(raw_feel: Any) -> str | None:
    val = _as_float(raw_feel)
    if val is None:
        return None
    if val <= 12:
        return "Very weak"
    if val <= 37:
        return "Weak"
    if val <= 62:
        return "Normal"
    if val <= 87:
        return "Strong"
    return "Very strong"


def parse_activity_detail(
    detail_raw: str | Mapping[str, Any] | None,
    *,
    include_splits: bool = False,
) -> dict[str, Any] | None:
    """Extract compact non-PII, non-GPS metrics (and optional splitSummaries) from get_activity JSON."""
    if not detail_raw:
        return None
    if isinstance(detail_raw, str):
        try:
            parsed = json.loads(detail_raw)
        except (TypeError, json.JSONDecodeError):
            return None
    elif isinstance(detail_raw, Mapping):
        parsed = detail_raw
    else:
        return None
    if not isinstance(parsed, Mapping):
        return None

    summary = parsed.get("summaryDTO")
    if not isinstance(summary, Mapping):
        summary = {}

    out: dict[str, Any] = {}

    def _put(key: str, val: Any) -> None:
        if val is not None:
            out[key] = val

    watch_hrr = _as_float(summary.get("recoveryHeartRate"))
    if watch_hrr is not None and watch_hrr > 0:
        _put("watch_hrr_2m_bpm", int(round(watch_hrr)))

    min_hr = _as_float(summary.get("minHR"))
    if min_hr is not None and min_hr > 0:
        _put("min_hr", int(round(min_hr)))

    avg_temp = _as_float(summary.get("averageTemperature"))
    if avg_temp is not None:
        _put("avg_temp_c", round(avg_temp, 1))

    avg_mov_spd = _as_float(summary.get("averageMovingSpeed"))
    if avg_mov_spd is not None and avg_mov_spd > 0:
        _put("avg_moving_speed_kmh", round(avg_mov_spd * 3.6, 1))

    avg_pow = _as_float(summary.get("averagePower"))
    if avg_pow is not None and avg_pow > 0:
        _put("avg_power_w", int(round(avg_pow)))

    norm_pow = _as_float(summary.get("normalizedPower"))
    if norm_pow is not None and norm_pow > 0:
        _put("norm_power_w", int(round(norm_pow)))

    gct = _as_float(summary.get("groundContactTime"))
    if gct is not None and gct > 0:
        _put("gct_ms", round(gct, 1))

    v_osc = _as_float(summary.get("verticalOscillation"))
    if v_osc is not None and v_osc > 0:
        _put("vertical_osc_cm", round(v_osc / 10.0, 1) if v_osc > 25.0 else round(v_osc, 1))

    v_ratio = _as_float(summary.get("verticalRatio"))
    if v_ratio is not None and v_ratio > 0:
        _put("vertical_ratio_pct", round(v_ratio, 1))

    max_cad = _as_float(summary.get("maxRunCadence"))
    if max_cad is not None and max_cad > 0:
        _put("max_cadence_spm", int(round(max_cad)))

    st_start = _as_float(summary.get("beginPotentialStamina"))
    if st_start is not None and 0.0 <= st_start <= 100.0:
        _put("stamina_start_pct", int(round(st_start)))

    st_end = _as_float(summary.get("endPotentialStamina"))
    if st_end is not None and 0.0 <= st_end <= 100.0:
        _put("stamina_end_pct", int(round(st_end)))

    st_min = _as_float(summary.get("minAvailableStamina"))
    if st_min is not None and 0.0 <= st_min <= 100.0:
        _put("stamina_min_pct", int(round(st_min)))

    rpe_raw = _as_float(summary.get("directWorkoutRpe"))
    if rpe_raw is not None and rpe_raw > 0:
        _put("workout_rpe", int(round(rpe_raw / 10.0)) if rpe_raw > 10.0 else int(round(rpe_raw)))

    _put("workout_feel_label", _feel_label_from_garmin(summary.get("directWorkoutFeel")))

    if include_splits:
        raw_splits = parsed.get("splitSummaries")
        if isinstance(raw_splits, list):
            splits: list[dict[str, Any]] = []
            for sp in raw_splits:
                if not isinstance(sp, Mapping):
                    continue
                item: dict[str, Any] = {}
                sp_type = sp.get("splitType")
                if isinstance(sp_type, str) and sp_type.strip():
                    item["split_type"] = sp_type.strip()
                no_splits = _as_float(sp.get("noOfSplits"))
                if no_splits is not None and no_splits > 0:
                    item["count"] = int(round(no_splits))
                dur = _as_float(sp.get("duration"))
                if dur is not None and dur > 0:
                    item["duration_s"] = round(dur, 1)
                dist = _as_float(sp.get("distance"))
                if dist is not None and dist >= 0:
                    item["distance_m"] = round(dist, 1)
                avg_hr = _as_float(sp.get("averageHR"))
                if avg_hr is not None and avg_hr > 0:
                    item["avg_hr"] = int(round(avg_hr))
                max_hr = _as_float(sp.get("maxHR"))
                if max_hr is not None and max_hr > 0:
                    item["max_hr"] = int(round(max_hr))
                spd = _as_float(sp.get("averageMovingSpeed")) or _as_float(sp.get("averageSpeed"))
                if spd is not None and spd > 0:
                    item["avg_speed_kmh"] = round(spd * 3.6, 1)
                gap_spd = _as_float(sp.get("avgGradeAdjustedSpeed"))
                if gap_spd is not None and gap_spd > 0:
                    item["gap_speed_kmh"] = round(gap_spd * 3.6, 1)
                pow_w = _as_float(sp.get("averagePower"))
                if pow_w is not None and pow_w > 0:
                    item["avg_power_w"] = int(round(pow_w))
                cad = _as_float(sp.get("averageRunCadence"))
                if cad is not None and cad > 0:
                    item["cadence_spm"] = int(round(cad))
                stride = _as_float(sp.get("strideLength"))
                if stride is not None and stride > 0:
                    item["stride_cm"] = round(stride * 100.0, 1) if stride < 5.0 else round(stride, 1)
                eg = _as_float(sp.get("elevationGain"))
                if eg is not None and eg > 0:
                    item["elevation_gain_m"] = round(eg, 1)
                el = _as_float(sp.get("elevationLoss"))
                if el is not None and el > 0:
                    item["elevation_loss_m"] = round(el, 1)
                if item:
                    splits.append(item)
            if splits:
                out["splits"] = splits

    return out if out else None


def compute_activity_detail_deltas(
    target_summary: Mapping[str, Any] | None,
    prior_summaries: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Compute deltas for key detail metrics vs up to 5 prior same-sport sessions."""
    if not target_summary or not prior_summaries:
        return {}
    recent = list(prior_summaries[:5])
    deltas: dict[str, dict[str, Any]] = {}
    for key in ("watch_hrr_2m_bpm", "gct_ms", "vertical_ratio_pct", "vertical_osc_cm", "avg_power_w"):
        cur = _as_float(target_summary.get(key))
        if cur is None:
            continue
        vals = [v for s in recent if isinstance(s, Mapping) and (v := _as_float(s.get(key))) is not None]
        if not vals:
            continue
        prev_avg = round(sum(vals) / len(vals), 1)
        deltas[key] = {
            "prev_avg": prev_avg,
            "delta": round(cur - prev_avg, 1),
            "sessions": len(vals),
        }
    return deltas


def enrich_activity(
    row: Mapping[str, Any],
    *,
    hr_zone_bounds: Mapping[int, Mapping[str, int]] | None = None,
    hrr: dict[str, Any] | None = None,
    detail_row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive human-readable activity analytics purely locally from raw_json (omits raw_json & GPS)."""
    base = {k: v for k, v in row.items() if k != "raw_json"}
    raw_text = row.get("raw_json")
    raw: dict[str, Any] = {}
    if isinstance(raw_text, str) and raw_text.strip():
        try:
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                raw = parsed
        except (TypeError, json.JSONDecodeError):
            raw = {}

    distance_m = _as_float(base.get("distance_m"))
    duration_s = _as_float(base.get("duration_s"))
    elevation_gain_m = _as_float(base.get("elevation_gain_m"))

    moving_duration_s = _as_float(raw.get("movingDuration"))
    elapsed_duration_s = _as_float(raw.get("elapsedDuration"))
    if elapsed_duration_s is None:
        elapsed_duration_s = duration_s

    moving_ratio: float | None = None
    if moving_duration_s is not None and elapsed_duration_s and elapsed_duration_s > 0:
        moving_ratio = round(max(0.0, min(1.0, moving_duration_s / elapsed_duration_s)), 2)

    avg_speed_mps: float | None = None
    if (
        distance_m is not None
        and distance_m > 0
        and moving_duration_s is not None
        and moving_duration_s >= 30.0
        and moving_ratio is not None
        and moving_ratio < 0.95
        and (elapsed_duration_s is None or moving_duration_s <= elapsed_duration_s)
    ):
        avg_speed_mps = distance_m / moving_duration_s
    else:
        avg_speed_mps = _as_float(raw.get("averageSpeed"))
    if avg_speed_mps is None and distance_m is not None:
        denom = moving_duration_s if (moving_duration_s and moving_duration_s > 0) else duration_s
        if denom and denom > 0:
            avg_speed_mps = distance_m / denom

    avg_speed_kmh = round(avg_speed_mps * 3.6, 1) if (avg_speed_mps is not None and avg_speed_mps > 0) else None
    avg_pace_sec_per_km = (
        int(round(1000.0 / avg_speed_mps)) if (avg_speed_mps is not None and avg_speed_mps > 0.2) else None
    )

    hr_zones = _extract_hr_zones(raw, hr_zone_bounds=hr_zone_bounds)
    training_effect_label = _humanize_training_effect(raw.get("trainingEffectLabel"))

    relative_effort: int | None = None
    if hr_zones:
        re_val = sum((float(z["seconds"]) / 60.0) * _HR_ZONE_WEIGHTS.get(int(z["zone"]), 1.0) for z in hr_zones)
        relative_effort = int(round(re_val))

    total_calories = _as_float(base.get("calories"))
    bmr_calories = _as_float(raw.get("bmrCalories"))
    net_active_kcal = (
        round(max(0.0, total_calories - bmr_calories), 1)
        if (total_calories is not None and bmr_calories is not None)
        else None
    )

    kind = (base.get("activity_type") or "").strip().lower()
    gap_distance_m: float | None = None
    if (
        kind in (WALKING_TYPES | ENDURANCE_TYPES)
        and distance_m is not None
        and distance_m >= 500.0
        and elevation_gain_m is not None
        and elevation_gain_m >= 50.0
        and (elevation_gain_m / (distance_m / 1000.0)) >= 20.0
    ):
        gap_distance_m = round(distance_m + 10.0 * max(0.0, elevation_gain_m), 1)

    vam_dur_s = moving_duration_s if (moving_duration_s and moving_duration_s > 0) else duration_s
    vam_m_per_h: float | None = None
    if elevation_gain_m is not None and vam_dur_s is not None and vam_dur_s >= 60.0:
        if elevation_gain_m >= 80.0 or (kind == "floor_climbing" and elevation_gain_m > 0):
            vam_m_per_h = round(elevation_gain_m / (vam_dur_s / 3600.0), 1)

    effective_load, load_source = compute_activity_load({**base, "hr_zones": hr_zones})

    watch_strength_summary: dict[str, Any] | None = None
    if kind == "strength_training":
        raw_sets = _as_float(raw.get("totalSets"))
        raw_active_sets = _as_float(raw.get("activeSets"))
        raw_reps = _as_float(raw.get("totalReps"))
        categories: set[str] = set()
        ex_sets = raw.get("summarizedExerciseSets")
        if isinstance(ex_sets, list):
            for ex in ex_sets:
                if not isinstance(ex, Mapping):
                    continue
                cat = ex.get("category")
                if isinstance(cat, str):
                    cleaned = cat.strip().upper()
                    if cleaned and cleaned != "UNKNOWN":
                        categories.add(cleaned)
        if raw_sets is not None or raw_active_sets is not None or raw_reps is not None or categories:
            watch_strength_summary = {
                "total_sets": int(round(raw_sets)) if raw_sets is not None else None,
                "active_sets": int(round(raw_active_sets)) if raw_active_sets is not None else None,
                "total_reps": int(round(raw_reps)) if raw_reps is not None else None,
                "categories": sorted(categories),
                "is_estimated_by_watch": True,
            }

    steps_raw = _as_float(raw.get("steps"))
    steps = int(round(steps_raw)) if steps_raw is not None and steps_raw > 0 else None
    elevation_loss_m = _as_float(raw.get("elevationLoss"))
    cadence_raw = _as_float(raw.get("averageRunningCadenceInStepsPerMinute"))
    cadence_spm = int(round(cadence_raw)) if cadence_raw is not None and cadence_raw > 0 else None
    stride_raw = _as_float(raw.get("avgStrideLength"))
    stride_length_cm: float | None = None
    if stride_raw is not None and stride_raw > 0:
        stride_length_cm = round(stride_raw * 100.0, 1) if stride_raw < 5.0 else round(stride_raw, 1)
    water_raw = _as_float(raw.get("waterEstimated"))
    water_ml = int(round(water_raw)) if water_raw is not None and water_raw > 0 else None
    moderate_raw = _as_float(raw.get("moderateIntensityMinutes"))
    moderate_min = int(round(moderate_raw)) if moderate_raw is not None and moderate_raw > 0 else None
    vigorous_raw = _as_float(raw.get("vigorousIntensityMinutes"))
    vigorous_min = int(round(vigorous_raw)) if vigorous_raw is not None and vigorous_raw > 0 else None

    route_shape: str | None = None
    start_lat = _as_float(raw.get("startLatitude"))
    start_lon = _as_float(raw.get("startLongitude"))
    end_lat = _as_float(raw.get("endLatitude"))
    end_lon = _as_float(raw.get("endLongitude"))
    if (
        distance_m is not None
        and distance_m >= 300.0
        and None not in (start_lat, start_lon, end_lat, end_lon)
    ):
        assert start_lat is not None and start_lon is not None and end_lat is not None and end_lon is not None
        gap_m = _haversine_m(start_lat, start_lon, end_lat, end_lon)
        route_shape = "Loop" if gap_m < 150.0 else "Point-to-point"

    effort_tag = _classify_activity(
        base.get("activity_type"),
        distance_m=distance_m,
        elevation_gain_m=elevation_gain_m,
        moving_ratio=moving_ratio,
        avg_speed_kmh=avg_speed_kmh,
        hr_zones=hr_zones,
        training_effect_label=training_effect_label,
    )

    has_detail = bool(detail_row and detail_row.get("detail_json"))
    has_fit = bool(detail_row and detail_row.get("fit_summary_json"))
    fit_status = str(detail_row["fit_status"]) if (detail_row and detail_row.get("fit_status")) else None
    detail_summary = parse_activity_detail(detail_row.get("detail_json"), include_splits=False) if has_detail else None

    effective_hrr: dict[str, Any] | None = dict(hrr) if isinstance(hrr, Mapping) else None
    watch_hrr = detail_summary.get("watch_hrr_2m_bpm") if detail_summary else None
    if watch_hrr is not None:
        is_str = kind == "strength_training"
        watch_rating = _hrr_rating_from_2m(watch_hrr)
        if effective_hrr is not None:
            effective_hrr["watch_hrr_2m_bpm"] = watch_hrr
            effective_hrr["source"] = "watch_2m"
            if not effective_hrr.get("cooldown_detected") and not is_str:
                effective_hrr["rating"] = watch_rating
        elif is_training_activity(base):
            effective_hrr = {
                "watch_hrr_2m_bpm": watch_hrr,
                "hrr_2m_bpm": watch_hrr,
                "hrr_5m_bpm": None,
                "hr_end": None,
                "rating": None if is_str else watch_rating,
                "cooldown_detected": False,
                "is_strength": is_str,
                "calm_min": None,
                "calm_status": "incomplete",
                "source": "watch_2m",
                "is_estimated": False,
            }

    return {
        **base,
        "moving_duration_s": round(moving_duration_s, 1) if moving_duration_s is not None else None,
        "elapsed_duration_s": round(elapsed_duration_s, 1) if elapsed_duration_s is not None else None,
        "moving_ratio": moving_ratio,
        "avg_speed_kmh": avg_speed_kmh,
        "avg_pace_sec_per_km": avg_pace_sec_per_km,
        "hr_zones": hr_zones,
        "steps": steps,
        "elevation_loss_m": round(elevation_loss_m, 1) if elevation_loss_m is not None else None,
        "cadence_spm": cadence_spm,
        "stride_length_cm": stride_length_cm,
        "water_ml": water_ml,
        "moderate_min": moderate_min,
        "vigorous_min": vigorous_min,
        "training_effect_label": training_effect_label,
        "route_shape": route_shape,
        "effort_tag": effort_tag,
        "relative_effort": relative_effort,
        "effective_load": effective_load,
        "load_source": load_source,
        "net_active_kcal": net_active_kcal,
        "gap_distance_m": gap_distance_m,
        "vam_m_per_h": vam_m_per_h,
        "watch_strength_summary": watch_strength_summary,
        "hrr": effective_hrr,
        "has_detail": has_detail,
        "has_fit": has_fit,
        "fit_status": fit_status,
        "detail_summary": detail_summary,
    }


def _to_epoch_seconds(raw_ts: Any) -> float | None:
    ts_val = _as_float(raw_ts)
    if ts_val is None or ts_val <= 0:
        return None
    return ts_val / 1000.0 if abs(ts_val) > 10_000_000_000 else ts_val


def compute_data_coverage(
    daily_rows: Sequence[Mapping[str, Any]],
    vo2_rows: Sequence[Mapping[str, Any]],
    activities: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
) -> dict[str, Any]:
    """Detect available metric domains and wear pattern over the last 30 days (sparse metrics use full history)."""
    rows_30d = _filter_window(daily_rows, today=today, days=30)
    start_30d = today - dt.timedelta(days=29)
    days_with_core_30d = sum(1 for r in rows_30d if has_core_daily_metrics(r))

    def _daily_domain(predicate: Any) -> dict[str, Any]:
        days = sum(1 for r in rows_30d if predicate(r))
        return {"days_30d": days, "available": days > 0}

    weight_days_30d = sum(
        1 for r in rows_30d if (w := _as_float(r.get("weight_kg"))) is not None and w > 0
    )
    weight_any = any(
        (w := _as_float(r.get("weight_kg"))) is not None and w > 0 for r in daily_rows
    )

    def _has_vo2(row: Mapping[str, Any]) -> bool:
        return any(
            row.get(k) is not None for k in ("vo2_max_generic", "vo2_max_running", "vo2_max_cycling")
        )

    vo2_dates_30d = {
        d
        for r in vo2_rows
        if _has_vo2(r) and (d := _parse_date(r.get("date_iso"))) is not None and start_30d <= d <= today
    }
    vo2_any = any(_has_vo2(r) for r in vo2_rows)

    act_dates_30d = {
        d
        for a in activities
        if (d := _parse_date(a.get("date_iso"))) is not None and start_30d <= d <= today
    }

    domains: dict[str, dict[str, Any]] = {
        "sleep": _daily_domain(lambda r: r.get("sleep_seconds") is not None),
        "hrv": _daily_domain(lambda r: r.get("hrv_last_night") is not None),
        "resting_hr": _daily_domain(lambda r: r.get("resting_hr") is not None),
        "body_battery": _daily_domain(
            lambda r: r.get("body_battery_high") is not None or r.get("body_battery_latest") is not None
        ),
        "stress": _daily_domain(lambda r: r.get("stress_avg") is not None),
        "steps": _daily_domain(lambda r: r.get("steps") is not None),
        "floors": _daily_domain(lambda r: r.get("floors_ascended") is not None),
        "active_minutes": _daily_domain(lambda r: compute_active_minutes(r) is not None),
        "spo2": _daily_domain(lambda r: r.get("spo2_min") is not None or r.get("spo2_avg") is not None),
        "respiration": _daily_domain(lambda r: r.get("respiration_avg") is not None),
        "weight": {"days_30d": weight_days_30d, "available": weight_any},
        "vo2_max": {"days_30d": len(vo2_dates_30d), "available": vo2_any},
        "activities": {"days_30d": len(act_dates_30d), "available": len(activities) > 0},
    }

    if days_with_core_30d == 0 and not domains["activities"]["available"]:
        wear_pattern = "empty"
    elif days_with_core_30d == 0:
        wear_pattern = "workouts_only"
    elif not domains["sleep"]["available"] and not domains["hrv"]["available"]:
        wear_pattern = "daytime_only"
    else:
        wear_pattern = "24h"

    unavailable_domains = sorted(k for k, v in domains.items() if not v["available"])
    return {
        "window_days": 30,
        "days_with_core_30d": days_with_core_30d,
        "wear_pattern": wear_pattern,
        "domains": domains,
        "unavailable_domains": unavailable_domains,
    }


def compute_nocturnal_hr_metrics(
    hr_values: Any,
    sleep_start_ts: Any,
    sleep_end_ts: Any,
    *,
    tz_offset_minutes: int | None = None,
    sleep_timestamps_are_local: bool = False,
    min_sleep_samples: int = 30,
    min_day_samples: int = 120,
) -> dict[str, Any]:
    """Compute nocturnal HR dip %, rolling-median HR nadir UTC epoch ms, and sleep offset (0..1)."""
    empty: dict[str, Any] = {"hr_dip_pct": None, "hr_nadir_ts": None, "hr_nadir_offset_pct": None}
    if not isinstance(hr_values, list):
        return empty
    start_s = _to_epoch_seconds(sleep_start_ts)
    end_s = _to_epoch_seconds(sleep_end_ts)
    if start_s is None or end_s is None or end_s <= start_s:
        return empty

    shift_ms = (tz_offset_minutes * 60_000) if (sleep_timestamps_are_local and tz_offset_minutes is not None) else 0
    sleep_start_ms = start_s * 1000.0 - shift_ms
    sleep_end_ms = end_s * 1000.0 - shift_ms
    sleep_span_ms = sleep_end_ms - sleep_start_ms
    if sleep_span_ms <= 0:
        return empty

    sleep_pts: list[tuple[float, float]] = []
    day_pts: list[float] = []
    for entry in hr_values:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        ts_val = _as_float(entry[0])
        bpm = _as_float(entry[1])
        if ts_val is None or bpm is None or not (30.0 <= bpm <= 220.0):
            continue
        ts_ms = ts_val * 1000.0 if abs(ts_val) < 1e11 else ts_val
        if sleep_start_ms <= ts_ms <= sleep_end_ms:
            sleep_pts.append((ts_ms, bpm))
        else:
            day_pts.append(bpm)

    if len(sleep_pts) < min_sleep_samples:
        return empty

    sleep_pts.sort(key=lambda p: p[0])
    bpms = [p[1] for p in sleep_pts]
    n = len(bpms)
    best_bpm: float | None = None
    best_ts: float | None = None
    for idx in range(n):
        lo = max(0, idx - 2)
        hi = min(n, idx + 3)
        med = float(statistics.median(bpms[lo:hi]))
        if best_bpm is None or med < best_bpm:
            best_bpm = med
            best_ts = sleep_pts[idx][0]

    hr_nadir_ts = int(round(best_ts)) if best_ts is not None else None
    hr_nadir_offset_pct: float | None = None
    if best_ts is not None:
        raw_offset = (best_ts - sleep_start_ms) / sleep_span_ms
        hr_nadir_offset_pct = round(max(0.0, min(1.0, raw_offset)), 2)

    hr_dip_pct: float | None = None
    if len(day_pts) >= min_day_samples:
        day_med = float(statistics.median(day_pts))
        sleep_med = float(statistics.median(bpms))
        if day_med > 0:
            hr_dip_pct = round(((day_med - sleep_med) / day_med) * 100.0, 1)

    return {
        "hr_dip_pct": hr_dip_pct,
        "hr_nadir_ts": hr_nadir_ts,
        "hr_nadir_offset_pct": hr_nadir_offset_pct,
    }


def _fmt_local_hhmm(utc_ms: float, tz_offset_minutes: int | None) -> str:
    offset_min = tz_offset_minutes if tz_offset_minutes is not None else 0
    tz = dt.timezone(dt.timedelta(minutes=offset_min))
    return dt.datetime.fromtimestamp(utc_ms / 1000.0, tz=dt.UTC).astimezone(tz).strftime("%H:%M")


def build_nocturnal_hr_curve(
    hr_values: Any,
    sleep_start_ts: Any,
    sleep_end_ts: Any,
    *,
    tz_offset_minutes: int | None = None,
    sleep_timestamps_are_local: bool = False,
    bucket_minutes: int = 15,
    min_sleep_samples: int = 30,
) -> dict[str, Any] | None:
    """Bin intraday HR inside sleep window into smooth median buckets for a mini overnight HR curve."""
    if not isinstance(hr_values, list):
        return None
    start_s = _to_epoch_seconds(sleep_start_ts)
    end_s = _to_epoch_seconds(sleep_end_ts)
    if start_s is None or end_s is None or end_s <= start_s:
        return None

    shift_ms = (tz_offset_minutes * 60_000) if (sleep_timestamps_are_local and tz_offset_minutes is not None) else 0
    sleep_start_ms = start_s * 1000.0 - shift_ms
    sleep_end_ms = end_s * 1000.0 - shift_ms
    sleep_span_ms = sleep_end_ms - sleep_start_ms
    if sleep_span_ms <= 0:
        return None

    bucket_ms = max(5, int(bucket_minutes)) * 60_000.0
    buckets: dict[int, list[float]] = {}
    sample_count = 0
    for entry in hr_values:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        ts_val = _as_float(entry[0])
        bpm = _as_float(entry[1])
        if ts_val is None or bpm is None or not (30.0 <= bpm <= 220.0):
            continue
        ts_ms = ts_val * 1000.0 if abs(ts_val) < 1e11 else ts_val
        if sleep_start_ms <= ts_ms <= sleep_end_ms:
            idx = int((ts_ms - sleep_start_ms) // bucket_ms)
            buckets.setdefault(idx, []).append(bpm)
            sample_count += 1

    if sample_count < min_sleep_samples or len(buckets) < 3:
        return None

    points: list[dict[str, Any]] = []
    min_bpm_val: float | None = None
    min_point: dict[str, Any] | None = None
    for idx in sorted(buckets.keys()):
        center_ms = min(sleep_end_ms, sleep_start_ms + (idx + 0.5) * bucket_ms)
        x = round(max(0.0, min(1.0, (center_ms - sleep_start_ms) / sleep_span_ms)), 3)
        med = float(statistics.median(buckets[idx]))
        pt = {"x": x, "bpm": int(round(med)), "time": _fmt_local_hhmm(center_ms, tz_offset_minutes)}
        points.append(pt)
        if min_bpm_val is None or med < min_bpm_val:
            min_bpm_val = med
            min_point = pt

    assert min_point is not None
    min_x = float(min_point["x"])
    status = "early" if min_x < 0.45 else ("mid" if min_x <= 0.70 else "late")
    bpms = [p["bpm"] for p in points]
    return {
        "points": points,
        "min_bpm": int(min_point["bpm"]),
        "min_x": min_x,
        "min_time": str(min_point["time"]),
        "bed_time": _fmt_local_hhmm(sleep_start_ms, tz_offset_minutes),
        "wake_time": _fmt_local_hhmm(sleep_end_ms, tz_offset_minutes),
        "status": status,
        "min_axis_bpm": min(bpms),
        "max_axis_bpm": max(bpms),
    }


def compute_health_signals(
    daily_rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
) -> dict[str, Any]:
    """Exception-only 6-biomarker traffic light against 28d medians and Garmin HRV corridor."""
    core_rows = sorted(
        (r for r in daily_rows if has_core_daily_metrics(r) and _parse_date(r.get("date_iso")) is not None),
        key=lambda r: str(r["date_iso"]),
    )
    rows_28d = _filter_window(core_rows, today=today, days=28)
    latest = core_rows[-1] if core_rows else {}

    def _med(field: str) -> float | None:
        return _median_or_none(_numeric_values(rows_28d, field))

    def _fmt_clean_num(val: float) -> str:
        rounded = round(val, 1)
        return str(int(rounded)) if rounded == int(rounded) else f"{rounded:.1f}"

    latest_date = _parse_date(latest.get("date_iso")) or today
    latest_iso = str(latest.get("date_iso") or "") or None

    def _latest_overnight(pred: Any, *, max_age_days: int = 3) -> tuple[Mapping[str, Any] | None, str | None, bool]:
        if latest and pred(latest):
            return latest, latest_iso, False
        for row in reversed(core_rows):
            row_date = _parse_date(row.get("date_iso"))
            if row_date is None:
                continue
            age = (latest_date - row_date).days
            if 0 < age <= max_age_days and pred(row):
                return row, str(row["date_iso"]), True
        return None, None, False

    signals: list[dict[str, Any]] = []

    # 1. Resting HR
    rhr = _as_float(latest.get("resting_hr"))
    rhr_base = _med("resting_hr")
    rhr_flag = bool(rhr is not None and rhr_base is not None and (rhr - rhr_base) >= 3.0)
    rhr_status = "no_data" if rhr is None else ("flagged" if rhr_flag else "ok")
    rhr_note = (
        "No recent reading"
        if rhr is None
        else (
            f"{rhr - rhr_base:+.1f} bpm above your normal — body working harder at rest"
            if (rhr_flag and rhr_base is not None)
            else "Within your normal resting range"
        )
    )
    signals.append(
        {
            "key": "resting_hr",
            "label": "Resting HR",
            "status": rhr_status,
            "value": f"{int(round(rhr))} bpm" if rhr is not None else "—",
            "baseline": f"{_fmt_clean_num(rhr_base)} bpm" if rhr_base is not None else "—",
            "baseline_kind": "avg" if rhr_base is not None else "range",
            "numeric_value": round(rhr, 1) if rhr is not None else None,
            "baseline_value": rhr_base,
            "baseline_low": None,
            "baseline_high": round(rhr_base + 3.0, 1) if rhr_base is not None else None,
            "note": rhr_note,
        }
    )

    # 2. HRV vs Garmin corridor / 28d baseline (3-day overnight fallback)
    hrv_row, hrv_as_of, hrv_is_stale = _latest_overnight(lambda r: _as_float(r.get("hrv_last_night")) is not None)
    hrv = _as_float(hrv_row.get("hrv_last_night")) if hrv_row is not None else None
    hrv_low = _as_float(hrv_row.get("hrv_baseline_low")) if hrv_row is not None else None
    hrv_high = _as_float(hrv_row.get("hrv_baseline_upper")) if hrv_row is not None else None
    hrv_base = _med("hrv_last_night")
    below_streak = 0
    for row in reversed(core_rows):
        rv = _as_float(row.get("hrv_last_night"))
        rl = _as_float(row.get("hrv_baseline_low"))
        if rv is not None and rl is not None and rv < rl:
            below_streak += 1
        elif rv is not None:
            break
    hrv_flag = bool(
        (hrv is not None and hrv_low is not None and hrv < hrv_low)
        or (hrv is not None and hrv_base and ((hrv - hrv_base) / hrv_base) <= -0.15)
    )
    if hrv_low is not None and hrv_high is not None:
        hrv_bl_str = f"{int(round(hrv_low))}–{int(round(hrv_high))} ms"
        hrv_bl_kind = "range"
    elif hrv_base is not None:
        hrv_bl_str = f"{_fmt_clean_num(hrv_base)} ms"
        hrv_bl_kind = "avg"
    else:
        hrv_bl_str = "—"
        hrv_bl_kind = "range"
    hrv_status = "no_data" if hrv is None else ("flagged" if hrv_flag else "ok")
    hrv_note = "Balanced — normal load"
    if hrv is None:
        hrv_note = "No overnight reading"
    elif hrv_flag:
        hrv_note = (
            f"Below corridor ({below_streak} night{'s' if below_streak != 1 else ''}) — ease off"
            if below_streak >= 1
            else "More than 15% below 28d median"
        )
    signals.append(
        {
            "key": "hrv",
            "label": "HRV",
            "status": hrv_status,
            "value": f"{int(round(hrv))} ms" if hrv is not None else "—",
            "baseline": hrv_bl_str,
            "baseline_kind": hrv_bl_kind,
            "numeric_value": round(hrv, 1) if hrv is not None else None,
            "baseline_value": hrv_base,
            "baseline_low": round(hrv_low, 1) if hrv_low is not None else None,
            "baseline_high": round(hrv_high, 1) if hrv_high is not None else None,
            "note": hrv_note,
            "below_streak": below_streak,
            "as_of_date": hrv_as_of,
            "is_stale": hrv_is_stale,
        }
    )

    # 3. Respiration
    resp = _as_float(latest.get("respiration_avg"))
    resp_base = _med("respiration_avg")
    resp_flag = bool(resp is not None and resp_base is not None and (resp - resp_base) >= 1.5)
    resp_status = "no_data" if resp is None else ("flagged" if resp_flag else "ok")
    resp_note = (
        "No recent reading"
        if resp is None
        else (
            f"{resp - resp_base:+.1f} breaths/min above normal — mild strain or congestion"
            if (resp_flag and resp_base is not None)
            else "Steady breathing rate"
        )
    )
    signals.append(
        {
            "key": "respiration",
            "label": "Respiration",
            "status": resp_status,
            "value": f"{resp:.1f} brpm" if resp is not None else "—",
            "baseline": f"{_fmt_clean_num(resp_base)} brpm" if resp_base is not None else "—",
            "baseline_kind": "avg" if resp_base is not None else "range",
            "numeric_value": round(resp, 1) if resp is not None else None,
            "baseline_value": resp_base,
            "baseline_low": None,
            "baseline_high": round(resp_base + 1.5, 1) if resp_base is not None else None,
            "note": resp_note,
        }
    )

    # 4. SpO2 / Breathing disruption (3-day overnight fallback)
    rows_7d = _filter_window(core_rows, today=today, days=7)
    spo2_nights_7d = sum(1 for r in rows_7d if _as_float(r.get("spo2_min")) is not None)
    spo2_dips_7d = sum(
        1 for r in rows_7d
        if (sm := _as_float(r.get("spo2_min"))) is not None and sm < 90.0
    )

    def _has_spo2(r: Mapping[str, Any]) -> bool:
        dis = str(r.get("breathing_disruption") or "").strip().upper()
        return (
            _as_float(r.get("spo2_min")) is not None
            or _as_float(r.get("spo2_avg")) is not None
            or dis not in {"", "NONE", "MINIMAL", "UNKNOWN"}
        )

    spo2_row, spo2_as_of, spo2_is_stale = _latest_overnight(_has_spo2)
    spo2_min = _as_float(spo2_row.get("spo2_min")) if spo2_row is not None else None
    spo2_avg = _as_float(spo2_row.get("spo2_avg")) if spo2_row is not None else None
    disruption = str((spo2_row or {}).get("breathing_disruption") or "").strip().upper()
    disruption_flag = disruption not in {"", "NONE", "MINIMAL", "UNKNOWN"}
    spo2_missing = spo2_row is None
    spo2_low_avg = spo2_avg is not None and spo2_avg < 94.0
    spo2_deep_dip = spo2_min is not None and spo2_min < 85.0
    spo2_severe = bool(disruption_flag or spo2_low_avg or spo2_deep_dip)
    spo2_flag = bool(spo2_severe or (spo2_min is not None and spo2_min < 90.0))
    spo2_status = "no_data" if spo2_missing else ("flagged" if spo2_flag else "ok")
    if spo2_avg is not None and spo2_min is not None:
        spo2_val = f"avg {int(round(spo2_avg))}% · min {int(round(spo2_min))}%"
    elif spo2_min is not None:
        spo2_val = f"min {int(round(spo2_min))}%"
    elif spo2_avg is not None:
        spo2_val = f"{spo2_avg:.0f}%"
    else:
        spo2_val = "—"
    if spo2_missing:
        spo2_note = "No overnight reading"
    elif disruption_flag:
        spo2_note = f"Breathing disruption: {disruption.capitalize()}"
    elif spo2_low_avg:
        spo2_note = f"Low overnight average ({int(round(spo2_avg))}%) — worth monitoring"
    elif spo2_deep_dip:
        spo2_note = f"Deep dip to {int(round(spo2_min))}% — check sensor fit or sleep breathing"
    elif spo2_flag and spo2_avg is not None and spo2_avg >= 95.0:
        if spo2_dips_7d <= 1:
            spo2_note = f"Avg {int(round(spo2_avg))}% is normal — brief dip <90% is usually a strap shift"
        else:
            spo2_note = f"Avg {int(round(spo2_avg))}% is normal; brief min <90% ({spo2_dips_7d}/{max(spo2_nights_7d, spo2_dips_7d)} nights) is usually strap fit or sleep position"
    elif spo2_flag:
        if spo2_dips_7d <= 1:
            spo2_note = "1st dip <90% in 7d — often a brief strap shift; watch if it repeats"
        else:
            spo2_note = f"{spo2_dips_7d} of {max(spo2_nights_7d, spo2_dips_7d)} nights <90% — worth checking sensor fit or sleep position"
    else:
        spo2_note = "Normal overnight oxygen"
    signals.append(
        {
            "key": "spo2_breathing",
            "label": "SpO2 / Breathing",
            "status": spo2_status,
            "severe": spo2_severe,
            "value": spo2_val,
            "baseline": ">= 90% min",
            "baseline_kind": "range",
            "numeric_value": round(spo2_min, 1) if spo2_min is not None else (round(spo2_avg, 1) if spo2_avg is not None else None),
            "avg_value": round(spo2_avg, 1) if spo2_avg is not None else None,
            "dips_7d": spo2_dips_7d,
            "nights_7d": spo2_nights_7d,
            "baseline_value": 90.0,
            "baseline_low": 90.0,
            "baseline_high": 100.0,
            "note": spo2_note,
            "as_of_date": spo2_as_of,
            "is_stale": spo2_is_stale,
        }
    )

    # 5. Sleep Stress (3-day overnight fallback)
    sl_stress_row, sl_stress_as_of, sl_stress_is_stale = _latest_overnight(
        lambda r: _as_float(r.get("sleep_avg_stress")) is not None
    )
    sl_stress = _as_float(sl_stress_row.get("sleep_avg_stress")) if sl_stress_row is not None else None
    sl_stress_base = _med("sleep_avg_stress")
    stress_flag = bool(
        sl_stress is not None
        and ((sl_stress_base is not None and (sl_stress - sl_stress_base) >= 6.0) or sl_stress > 25.0)
    )
    sl_stress_status = "no_data" if sl_stress is None else ("flagged" if stress_flag else "ok")
    sl_stress_note = (
        "No overnight reading"
        if sl_stress is None
        else (
            "Higher overnight stress than usual — less restorative sleep"
            if stress_flag
            else "Calm overnight recovery"
        )
    )
    signals.append(
        {
            "key": "sleep_stress",
            "label": "Sleep Stress",
            "status": sl_stress_status,
            "value": f"{int(round(sl_stress))}" if sl_stress is not None else "—",
            "baseline": _fmt_clean_num(sl_stress_base) if sl_stress_base is not None else "<= 25",
            "baseline_kind": "avg" if sl_stress_base is not None else "range",
            "numeric_value": round(sl_stress, 1) if sl_stress is not None else None,
            "baseline_value": sl_stress_base if sl_stress_base is not None else 25.0,
            "baseline_low": 0.0,
            "baseline_high": 25.0,
            "note": sl_stress_note,
            "as_of_date": sl_stress_as_of,
            "is_stale": sl_stress_is_stale,
        }
    )

    # 6. Nocturnal HR Dip % (3-day overnight fallback)
    hr_dip_row, hr_dip_as_of, hr_dip_is_stale = _latest_overnight(
        lambda r: _as_float(r.get("hr_dip_pct")) is not None
    )
    hr_dip = _as_float(hr_dip_row.get("hr_dip_pct")) if hr_dip_row is not None else None
    hr_dip_base = _med("hr_dip_pct")
    hr_dip_flag = bool(
        hr_dip is not None
        and (hr_dip < 10.0 or (hr_dip_base is not None and (hr_dip_base - hr_dip) >= 4.0))
    )
    hr_dip_status = "no_data" if hr_dip is None else ("flagged" if hr_dip_flag else "ok")
    hr_dip_note = (
        "Needs full-day HR and sleep window"
        if hr_dip is None
        else (
            "Shallow overnight HR drop — incomplete recovery"
            if hr_dip_flag
            else "Healthy overnight heart rate drop"
        )
    )
    signals.append(
        {
            "key": "hr_dip",
            "label": "Nocturnal HR Dip",
            "status": hr_dip_status,
            "value": f"{hr_dip:.1f}%" if hr_dip is not None else "—",
            "baseline": f"{_fmt_clean_num(hr_dip_base)}%" if hr_dip_base is not None else ">= 10%",
            "baseline_kind": "avg" if hr_dip_base is not None else "range",
            "numeric_value": round(hr_dip, 1) if hr_dip is not None else None,
            "baseline_value": hr_dip_base if hr_dip_base is not None else 10.0,
            "baseline_low": 10.0,
            "baseline_high": 25.0,
            "note": hr_dip_note,
            "as_of_date": hr_dip_as_of,
            "is_stale": hr_dip_is_stale,
        }
    )

    has_severe_flag = any(
        s.get("status") == "flagged" and bool(s.get("severe"))
        for s in signals
    )
    anomaly_count = sum(1 for s in signals if s["status"] == "flagged")
    available_count = sum(1 for s in signals if s["status"] != "no_data")
    total_count = len(signals)
    if available_count == 0:
        status, label = "no_data", "No vitals data"
    elif anomaly_count >= 3:
        status, label = "alert", "Check vitals"
    elif anomaly_count == 2 or (anomaly_count >= 1 and available_count <= 2):
        status = "watch"
        label = "Watch recovery" if anomaly_count >= 2 else f"{anomaly_count}/{available_count} flagged"
    elif anomaly_count == 1:
        status = "alert" if has_severe_flag else "watch"
        label = f"1 flag · {available_count - 1} normal"
    else:
        status = "ok"
        label = "All vitals normal" if available_count == total_count else f"{available_count}/{total_count} vitals normal"

    return {
        "status": status,
        "label": label,
        "anomaly_count": anomaly_count,
        "available_count": available_count,
        "total_count": total_count,
        "signals": signals,
    }


def _row_sleep_efficiency(row: Mapping[str, Any]) -> float | None:
    sleep_sec = _as_float(row.get("sleep_seconds"))
    if sleep_sec is None or sleep_sec <= 0:
        return None
    start_s = _to_epoch_seconds(row.get("sleep_start_ts"))
    end_s = _to_epoch_seconds(row.get("sleep_end_ts"))
    if start_s is not None and end_s is not None and end_s > start_s:
        in_bed = end_s - start_s
    else:
        awake_s = _as_float(row.get("awake_sleep_seconds")) or 0.0
        in_bed = sleep_sec + awake_s
    if in_bed <= 0:
        return None
    return round(max(0.0, min(100.0, (sleep_sec / in_bed) * 100.0)), 1)


def _parse_json_field(value: Any) -> Any | None:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except (TypeError, json.JSONDecodeError):
            return None
    return None


def _extract_sleep_need_drivers(raw_factors: Any) -> tuple[list[str], str | None]:
    parsed = _parse_json_field(raw_factors)
    if not isinstance(parsed, Mapping):
        return [], None
    feedback = parsed.get("feedback")
    feedback_str = str(feedback).strip().upper() if isinstance(feedback, str) and feedback.strip() else None
    drivers: list[str] = []
    hrv_adj = str(parsed.get("hrv_adjustment") or "").upper()
    if hrv_adj in {"INCREASING", "INCREASED"}:
        drivers.append("hrv_dip")
    hist_adj = str(parsed.get("sleep_history_adjustment") or "").upper()
    if hist_adj == "INCREASING_LOW_QUALITY":
        drivers.append("sleep_low_quality")
    elif hist_adj in {"INCREASING", "INCREASED"}:
        drivers.append("sleep_history_debt")
    train_adj = str(parsed.get("training_feedback") or "").upper()
    if train_adj and train_adj not in {"NO_CHANGE", "NO_DATA", "NONE"}:
        drivers.append("training_load")
    nap_adj = str(parsed.get("nap_adjustment") or "").upper()
    if nap_adj in {"DECREASING", "DECREASED"}:
        drivers.append("nap_credit")
    return drivers, feedback_str


def _extract_sleep_qualifiers(
    raw_qualifiers: Any,
    *,
    sleep_avg_stress: float | None = None,
) -> tuple[dict[str, str], list[str]]:
    parsed = _parse_json_field(raw_qualifiers)
    if not isinstance(parsed, Mapping):
        return {}, []
    qualifiers: dict[str, str] = {}
    for key, val in parsed.items():
        if isinstance(val, str) and val.strip():
            qualifiers[str(key)] = val.strip().upper()
    # Only surface genuinely POOR components; never flag stress as weak when avg <= 25 (normal).
    weak = [
        k
        for k, v in qualifiers.items()
        if v == "POOR" and not (k == "stress" and sleep_avg_stress is not None and sleep_avg_stress <= 25.0)
    ]
    return qualifiers, weak


def _compute_bb_drivers_7d(rows_7d: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    by_type: dict[str, dict[str, Any]] = {}
    days_counted = 0
    for row in rows_7d:
        events = _parse_json_field(row.get("bb_events_json"))
        if not isinstance(events, list) or not events:
            continue
        days_counted += 1
        for ev in events:
            if not isinstance(ev, Mapping):
                continue
            ev_type = str(ev.get("type") or "").strip().upper()
            impact = _as_float(ev.get("impact"))
            if not ev_type or impact is None:
                continue
            bucket = by_type.setdefault(ev_type, {"count": 0, "total_impact": 0.0})
            bucket["count"] += 1
            bucket["total_impact"] += impact
    if not by_type:
        return None
    summary: dict[str, dict[str, Any]] = {}
    for ev_type, stats in sorted(by_type.items(), key=lambda kv: abs(kv[1]["total_impact"]), reverse=True):
        cnt = int(stats["count"])
        total = int(round(stats["total_impact"]))
        summary[ev_type] = {
            "count": cnt,
            "total_impact": total,
            "avg_impact": round(stats["total_impact"] / cnt, 1),
        }
    return {"by_type": summary, "days_counted": days_counted}


def compute_sleep_intelligence(
    daily_rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
) -> dict[str, Any]:
    """Derive 7d sleep debt vs Garmin sleepNeed, efficiency, social jetlag, drivers, and late-sync fallback."""
    core_rows = sorted(
        (r for r in daily_rows if has_core_daily_metrics(r) and _parse_date(r.get("date_iso")) is not None),
        key=lambda r: str(r["date_iso"]),
    )
    rows_7d = _filter_window(core_rows, today=today, days=7)
    rows_28d = _filter_window(core_rows, today=today, days=28)

    # Graceful fallback on late sync: if latest day has no sleep yet, use the newest row with sleep.
    latest_core = core_rows[-1] if core_rows else {}
    rows_with_sleep = [r for r in core_rows if r.get("sleep_seconds") is not None]
    if latest_core.get("sleep_seconds") is not None:
        latest = latest_core
    elif rows_with_sleep:
        latest = rows_with_sleep[-1]
    else:
        latest = latest_core

    as_of_date = str(latest["date_iso"]) if latest.get("date_iso") else None
    is_stale_sleep = bool(rows_with_sleep and as_of_date is not None and as_of_date != today.isoformat())

    debt_deltas: list[float] = []
    for row in rows_7d:
        sl_s = _as_float(row.get("sleep_seconds"))
        need_m = _as_float(row.get("sleep_need_min"))
        if sl_s is not None and need_m is not None and need_m > 0:
            debt_deltas.append((sl_s / 60.0) - need_m)
    sleep_debt_7d_min = int(round(sum(debt_deltas))) if debt_deltas else None

    eff_latest = _row_sleep_efficiency(latest)
    eff_7d_vals = [v for row in rows_7d if (v := _row_sleep_efficiency(row)) is not None]
    eff_7d = _median_or_none(eff_7d_vals)

    weekday_mids: list[float] = []
    weekend_mids: list[float] = []
    for row in rows_28d:
        day = _parse_date(row.get("date_iso"))
        start_w = _sleep_start_minutes_wrapped(row.get("sleep_start_ts"))
        sl_s = _as_float(row.get("sleep_seconds"))
        if day is None or start_w is None or sl_s is None:
            continue
        mid = start_w + (sl_s / 120.0)
        if day.weekday() >= 5:
            weekend_mids.append(mid)
        else:
            weekday_mids.append(mid)
    social_jetlag_min: int | None = None
    if len(weekday_mids) >= 4 and len(weekend_mids) >= 2:
        social_jetlag_min = int(round(abs(statistics.median(weekend_mids) - statistics.median(weekday_mids))))

    sleep_score = _as_float(latest.get("sleep_score"))
    sleep_stress = _as_float(latest.get("sleep_avg_stress"))
    nap_sec = _as_float(latest.get("sleep_nap_seconds"))
    awake_cnt = _as_float(latest.get("sleep_awake_count"))

    if sleep_score is None and _as_float(latest.get("sleep_seconds")) is None:
        verdict = "No data"
    elif (sleep_debt_7d_min is not None and sleep_debt_7d_min <= -180) or (
        sleep_score is not None and sleep_score < 60
    ):
        verdict = "Short / Debt"
    elif (sleep_stress is not None and sleep_stress > 25) or (eff_latest is not None and eff_latest < 80):
        verdict = "Restless"
    elif sleep_score is not None and sleep_score >= 80:
        verdict = "Restorative"
    else:
        verdict = "Solid"

    sleep_debt_nights = round(sleep_debt_7d_min / 480.0, 1) if sleep_debt_7d_min is not None else None
    sleep_need_drivers, sleep_need_feedback = _extract_sleep_need_drivers(latest.get("sleep_need_factors_json"))
    qualifiers, weak_components = _extract_sleep_qualifiers(
        latest.get("sleep_score_qualifiers_json"),
        sleep_avg_stress=sleep_stress,
    )
    sleep_sec = _as_float(latest.get("sleep_seconds"))
    deep_pct: int | None = None
    rem_pct: int | None = None
    light_pct: int | None = None
    if sleep_sec is not None and sleep_sec > 0:
        deep_s = _as_float(latest.get("deep_sleep_seconds"))
        rem_s = _as_float(latest.get("rem_sleep_seconds"))
        light_s = _as_float(latest.get("light_sleep_seconds"))
        if deep_s is not None:
            deep_pct = int(round((deep_s / sleep_sec) * 100.0))
        if rem_s is not None:
            rem_pct = int(round((rem_s / sleep_sec) * 100.0))
        if light_s is not None:
            light_pct = int(round((light_s / sleep_sec) * 100.0))

    return {
        "verdict": verdict,
        "as_of_date": as_of_date,
        "is_stale_sleep": is_stale_sleep,
        "sleep_start_ts": int(round(v)) if (v := _as_float(latest.get("sleep_start_ts"))) is not None else None,
        "sleep_end_ts": int(round(v)) if (v := _as_float(latest.get("sleep_end_ts"))) is not None else None,
        "sleep_seconds": int(round(sleep_sec)) if sleep_sec is not None else None,
        "deep_pct": deep_pct,
        "rem_pct": rem_pct,
        "light_pct": light_pct,
        "sleep_debt_7d_min": sleep_debt_7d_min,
        "sleep_debt_nights": sleep_debt_nights,
        "nights_counted_7d": len(debt_deltas),
        "sleep_efficiency_pct": eff_latest,
        "sleep_efficiency_7d_pct": eff_7d,
        "social_jetlag_min": social_jetlag_min,
        "sleep_need_min": int(round(v)) if (v := _as_float(latest.get("sleep_need_min"))) is not None else None,
        "next_sleep_need_min": int(round(v)) if (v := _as_float(latest.get("next_sleep_need_min"))) is not None else None,
        "sleep_need_feedback": sleep_need_feedback,
        "sleep_need_drivers": sleep_need_drivers,
        "qualifiers": qualifiers,
        "weak_components": weak_components,
        "nap_min": int(round(nap_sec / 60.0)) if (nap_sec is not None and nap_sec > 0) else 0,
        "awake_count": int(round(awake_cnt)) if awake_cnt is not None else None,
        "sleep_avg_hr": _as_float(latest.get("sleep_avg_hr")),
        "sleep_avg_stress": sleep_stress,
    }


def compute_daily_weight_ema_series(
    daily_rows: Sequence[Mapping[str, Any]],
    *,
    alpha: float = 0.25,
) -> dict[str, float]:
    """Compute smoothed EMA weight per date_iso for rows with positive weight_kg."""
    readings: list[tuple[dt.date, str, float]] = []
    for row in daily_rows:
        raw_date = row.get("date_iso")
        day = _parse_date(raw_date)
        w = _as_float(row.get("weight_kg"))
        if isinstance(raw_date, str) and day is not None and w is not None and w > 0:
            readings.append((day, raw_date, w))
    if not readings:
        return {}
    readings.sort(key=lambda item: item[0])
    ema = readings[0][2]
    out: dict[str, float] = {}
    for _, raw_date, w in readings:
        ema = alpha * w + (1.0 - alpha) * ema
        out[raw_date] = round(ema, 2)
    return out


def compute_weight_analytics(
    daily_rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    goal_kg: float | None = None,
    alpha: float = 0.25,
    user_profile: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Extend latest weight with goal, EMA, weekly rate, completed-day TDEE, implied kcal delta, and ETA."""
    base = select_latest_weight(daily_rows, today=today)
    if base is None:
        return None
    readings: list[tuple[dt.date, float]] = []
    for row in daily_rows:
        day = _parse_date(row.get("date_iso"))
        w = _as_float(row.get("weight_kg"))
        if day is not None and w is not None and w > 0:
            readings.append((day, w))
    readings.sort(key=lambda item: item[0])

    ema_series: list[tuple[dt.date, float]] = []
    ema = readings[0][1]
    for day, w in readings:
        ema = alpha * w + (1.0 - alpha) * ema
        ema_series.append((day, ema))
    latest_day, latest_ema = ema_series[-1]

    weekly_rate_kg: float | None = None
    span_days = 0
    if len(ema_series) >= 2:
        ref_candidates = [(d, e) for d, e in ema_series[:-1] if 7 <= (latest_day - d).days <= 35]
        ref_day, ref_ema = ref_candidates[0] if ref_candidates else ema_series[0]
        span_days = (latest_day - ref_day).days
        if span_days >= 3:
            weekly_rate_kg = round(((latest_ema - ref_ema) / span_days) * 7.0, 2)

    # Completed days only (exclude incomplete `today`, low-kcal partial syncs, and <16h wear days).
    start_7d = today - dt.timedelta(days=7)
    start_28d = today - dt.timedelta(days=28)
    tdee_7d_vals: list[float] = []
    tdee_28d_vals: list[float] = []
    for row in daily_rows:
        day = _parse_date(row.get("date_iso"))
        if day is None or day >= today:
            continue
        kcal = _as_float(row.get("total_kcal"))
        wear = _as_float(row.get("wear_hours"))
        if kcal is None or kcal < 1000.0:
            continue
        if wear is not None and wear < 16.0:
            continue
        if day >= start_28d:
            tdee_28d_vals.append(kcal)
        if day >= start_7d:
            tdee_7d_vals.append(kcal)

    tdee_7d_median = int(round(statistics.median(tdee_7d_vals))) if tdee_7d_vals else None
    tdee_28d_median = int(round(statistics.median(tdee_28d_vals))) if tdee_28d_vals else None

    implied_daily_kcal_delta: int | None = None
    if weekly_rate_kg is not None and len(readings) >= 3 and span_days >= 7:
        implied_daily_kcal_delta = int(round((weekly_rate_kg * 7700.0) / 7.0))

    start_day, start_kg_raw = readings[0]
    start_kg = round(start_kg_raw, 2)
    clean_goal = round(float(goal_kg), 2) if (goal_kg is not None and goal_kg > 0) else None
    to_goal_kg = round(base["value"] - clean_goal, 2) if clean_goal is not None else None
    progress_pct: float | None = None
    if clean_goal is not None and abs(start_kg - clean_goal) >= 0.1:
        progress_pct = round(max(0.0, min(100.0, ((start_kg - base["value"]) / (start_kg - clean_goal)) * 100.0)), 1)

    eta_days: int | None = None
    eta_date: str | None = None
    eta_status: str | None = None
    if clean_goal is not None and to_goal_kg is not None:
        if abs(to_goal_kg) <= 0.2:
            eta_status = "reached"
            eta_days = 0
            eta_date = today.isoformat()
        elif weekly_rate_kg is None or len(readings) < 3:
            eta_status = "insufficient_data"
        elif abs(weekly_rate_kg) < 0.05:
            eta_status = "stalled"
        elif (to_goal_kg > 0 and weekly_rate_kg > 0) or (to_goal_kg < 0 and weekly_rate_kg < 0):
            eta_status = "moving_away"
        else:
            raw_eta_days = int(round((abs(to_goal_kg) / abs(weekly_rate_kg)) * 7.0))
            if raw_eta_days <= 1825:
                eta_days = raw_eta_days
                eta_date = (today + dt.timedelta(days=raw_eta_days)).isoformat()
                eta_status = "on_track"
            else:
                eta_status = "stalled"

    bmi: float | None = None
    goal_bmi: float | None = None
    bmr_est_kcal: int | None = None
    if user_profile is not None:
        height_cm = _as_float(user_profile.get("height_cm"))
        age_years = _as_float(user_profile.get("age_years"))
        gender = str(user_profile.get("gender") or "").strip().lower()
        if height_cm is not None and height_cm > 0:
            height_m = height_cm / 100.0
            bmi = round(base["value"] / (height_m * height_m), 1)
            if clean_goal is not None:
                goal_bmi = round(clean_goal / (height_m * height_m), 1)
        if gender in ("male", "female") and height_cm is not None and height_cm > 0 and age_years is not None and age_years > 0:
            offset = 5.0 if gender == "male" else -161.0
            bmr_est_kcal = int(round(10.0 * base["value"] + 6.25 * height_cm - 5.0 * age_years + offset))

    return {
        **base,
        "goal_kg": clean_goal,
        "to_goal_kg": to_goal_kg,
        "start_kg": start_kg,
        "start_date": start_day.isoformat(),
        "progress_pct": progress_pct,
        "ema_kg": round(latest_ema, 2),
        "weekly_rate_kg": weekly_rate_kg,
        "tdee_7d_median": tdee_7d_median,
        "tdee_28d_median": tdee_28d_median,
        "tdee_days_7d": len(tdee_7d_vals),
        "implied_daily_kcal_delta": implied_daily_kcal_delta,
        "eta_days": eta_days,
        "eta_date": eta_date,
        "eta_status": eta_status,
        "bmi": bmi,
        "goal_bmi": goal_bmi,
        "bmr_est_kcal": bmr_est_kcal,
    }


_FITNESS_AGE_LABELS = {
    "vigorousDaysAvg": "Vigorous days / wk",
    "vigorousMinutesAvg": "Vigorous min / wk",
    "bmi": "BMI",
    "bodyFat": "Body Fat %",
    "bodyFatPct": "Body Fat %",
    "rhr": "Resting HR",
}


def parse_fitness_age_levers(raw_payload: Any) -> dict[str, Any] | None:
    """Extract fitness age comparison and prioritized Garmin improvement levers."""
    if not isinstance(raw_payload, Mapping):
        return None
    fitness_age = _as_float(raw_payload.get("fitnessAge"))
    if fitness_age is None:
        return None
    levers: list[dict[str, Any]] = []
    components = raw_payload.get("components")
    if isinstance(components, Mapping):
        for key, comp in components.items():
            if not isinstance(comp, Mapping):
                continue
            val = _as_float(comp.get("value"))
            target = _as_float(comp.get("targetValue"))
            pot_age = _as_float(comp.get("potentialAge"))
            priority = comp.get("priority")
            num_weeks_raw = comp.get("numOfWeeksForIm")
            num_weeks = (
                int(num_weeks_raw)
                if isinstance(num_weeks_raw, (int, float)) and not isinstance(num_weeks_raw, bool)
                else None
            )
            levers.append(
                {
                    "key": str(key),
                    "label": _FITNESS_AGE_LABELS.get(str(key), str(key)),
                    "value": round(val, 1) if val is not None else None,
                    "target_value": round(target, 1) if target is not None else None,
                    "potential_age": round(pot_age, 1) if pot_age is not None else None,
                    "priority": int(priority) if isinstance(priority, (int, float)) and not isinstance(priority, bool) else 99,
                    "num_weeks": num_weeks,
                    "stale": bool(comp.get("stale", False)),
                }
            )
    levers.sort(key=lambda item: item["priority"])
    return {
        "chronological_age": _as_float(raw_payload.get("chronologicalAge")),
        "fitness_age": round(fitness_age, 1),
        "achievable_fitness_age": round(v, 1) if (v := _as_float(raw_payload.get("achievableFitnessAge"))) is not None else None,
        "previous_fitness_age": round(v, 1) if (v := _as_float(raw_payload.get("previousFitnessAge"))) is not None else None,
        "levers": levers,
    }


def parse_hr_profile(raw_payload: Any) -> dict[str, Any]:
    """Extract default HR zone bounds plus max_hr_used, lthr_used, and training_method."""
    empty: dict[str, Any] = {"zones": {}, "max_hr_used": None, "lthr_used": None, "training_method": None}
    sets: list[Mapping[str, Any]] = []
    if isinstance(raw_payload, list):
        sets = [item for item in raw_payload if isinstance(item, Mapping)]
    elif isinstance(raw_payload, Mapping):
        sets = [raw_payload]
    if not sets:
        return empty

    selected = sets[0]
    for candidate in sets:
        sport = str(candidate.get("sport") or "").upper()
        if sport in {"DEFAULT", "GENERIC"}:
            selected = candidate
            break
        if sport == "RUNNING":
            selected = candidate

    floors: list[int | None] = []
    for z in range(1, 6):
        val = _as_float(selected.get(f"zone{z}Floor"))
        floors.append(int(round(val)) if val is not None and val > 0 else None)
    max_hr = _as_float(selected.get("maxHeartRateUsed"))
    lthr = _as_float(selected.get("lactateThresholdHeartRateUsed"))
    method = selected.get("trainingMethod")

    bounds: dict[int, dict[str, int]] = {}
    if any(floors):
        for idx in range(5):
            lo = floors[idx]
            if lo is None:
                continue
            hi_raw = floors[idx + 1] - 1 if (idx < 4 and floors[idx + 1] is not None) else (int(round(max_hr)) if max_hr else None)
            if hi_raw is not None and hi_raw >= lo:
                bounds[idx + 1] = {"min": lo, "max": hi_raw}
    return {
        "zones": bounds,
        "max_hr_used": int(round(max_hr)) if max_hr is not None and max_hr > 0 else None,
        "lthr_used": int(round(lthr)) if lthr is not None and lthr > 0 else None,
        "training_method": method.strip() if isinstance(method, str) and method.strip() else None,
    }


def parse_hr_zone_bounds(raw_payload: Any) -> dict[int, dict[str, int]]:
    """Extract {1..5: {min, max}} bpm zone bounds defensively from Garmin heartRateZones payload."""
    return parse_hr_profile(raw_payload)["zones"]


def parse_user_profile(raw_payload: Any, *, today: dt.date | None = None) -> dict[str, Any] | None:
    """Extract non-PII physiological fields (gender, height_cm, age_years) from Garmin user profile."""
    if not isinstance(raw_payload, Mapping):
        return None
    data = raw_payload.get("userData") if isinstance(raw_payload.get("userData"), Mapping) else raw_payload
    gender_raw = data.get("gender")
    gender: str | None = None
    if isinstance(gender_raw, str):
        g_norm = gender_raw.strip().lower()
        if g_norm in {"male", "m"}:
            gender = "male"
        elif g_norm in {"female", "f"}:
            gender = "female"

    height_raw = _as_float(data.get("height"))
    height_cm: float | None = None
    if height_raw is not None and height_raw > 0:
        height_cm = round(height_raw * 100.0 if height_raw < 3.0 else height_raw, 1)

    age_years: int | None = None
    birth_raw = data.get("birthDate")
    if isinstance(birth_raw, str):
        birth_date = _parse_date(birth_raw[:10])
        ref_today = today or dt.date.today()
        if birth_date is not None and birth_date < ref_today:
            age_years = ref_today.year - birth_date.year - (
                (ref_today.month, ref_today.day) < (birth_date.month, birth_date.day)
            )

    if gender is None and height_cm is None and age_years is None:
        return None
    return {
        "gender": gender,
        "height_cm": height_cm,
        "age_years": age_years,
    }


_VO2_MAX_THRESHOLDS: dict[str, tuple[tuple[int, tuple[float, float, float, float]], ...]] = {
    "male": (
        (29, (39.0, 44.0, 51.0, 56.0)),
        (39, (38.0, 43.0, 49.0, 54.0)),
        (49, (36.0, 41.0, 46.0, 52.0)),
        (59, (34.0, 38.0, 43.0, 49.0)),
        (200, (30.0, 35.0, 40.0, 45.0)),
    ),
    "female": (
        (29, (33.0, 37.0, 42.0, 49.0)),
        (39, (31.0, 35.0, 40.0, 45.0)),
        (49, (29.0, 33.0, 37.0, 43.0)),
        (59, (27.0, 31.0, 35.0, 40.0)),
        (200, (24.0, 28.0, 32.0, 37.0)),
    ),
}


_VO2_AGE_BRACKETS = {
    29: "<30",
    39: "30–39",
    49: "40–49",
    59: "50–59",
}


def vo2_max_norms(
    vo2_value: float | None,
    *,
    gender: str | None,
    age_years: float | None,
) -> dict[str, Any] | None:
    """Return VO2 max category, age/sex bracket thresholds, and distance to the next tier."""
    if vo2_value is None or gender not in _VO2_MAX_THRESHOLDS or age_years is None:
        return None
    v = float(vo2_value)
    age = float(age_years)
    for max_age, (fair, good, excellent, superior) in _VO2_MAX_THRESHOLDS[gender]:
        if age <= max_age:
            if v >= superior:
                category, next_category, next_threshold = "Superior", None, None
            elif v >= excellent:
                category, next_category, next_threshold = "Excellent", "Superior", superior
            elif v >= good:
                category, next_category, next_threshold = "Good", "Excellent", excellent
            elif v >= fair:
                category, next_category, next_threshold = "Fair", "Good", good
            else:
                category, next_category, next_threshold = "Poor", "Fair", fair
            return {
                "category": category,
                "gender": gender,
                "age_bracket": _VO2_AGE_BRACKETS.get(max_age, "60+"),
                "thresholds": {
                    "fair": fair,
                    "good": good,
                    "excellent": excellent,
                    "superior": superior,
                },
                "next_category": next_category,
                "to_next": round(next_threshold - v, 1) if next_threshold is not None else None,
            }
    return None


def classify_vo2_max(
    vo2_value: float | None,
    *,
    gender: str | None,
    age_years: float | None,
) -> str | None:
    """Classify VO2 max into Poor/Fair/Good/Excellent/Superior using sex and age decade."""
    norms = vo2_max_norms(vo2_value, gender=gender, age_years=age_years)
    return norms["category"] if norms is not None else None


def compute_cardio_and_load(
    daily_rows: Sequence[Mapping[str, Any]],
    activities: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    hr_zone_bounds: Mapping[int, Mapping[str, int]] | None = None,
) -> dict[str, Any]:
    """Compute Cardio Efficiency (EF), 30d zone mix, Foster Monotony/Strain, stress balance, and streaks."""
    enriched_acts: list[tuple[dt.date, dict[str, Any]]] = []
    for act in activities:
        day = _parse_date(act.get("date_iso"))
        if day is None or day > today:
            continue
        enriched_acts.append((day, enrich_activity(act, hr_zone_bounds=hr_zone_bounds)))

    # 1. Cardio Efficiency (EF = (distance_m / moving_min) / avg_hr) over dominant sport (30d vs prior 30d)
    start_30 = today - dt.timedelta(days=29)
    start_60 = today - dt.timedelta(days=59)
    ef_by_type_cur: dict[str, list[float]] = {}
    ef_by_type_prev: dict[str, list[float]] = {}
    zone_secs = {z: 0 for z in range(1, 6)}

    for day, ea in enriched_acts:
        if day >= start_30:
            for z in ea.get("hr_zones") or []:
                zn = int(z.get("zone", 0))
                if zn in zone_secs:
                    zone_secs[zn] += int(z.get("seconds", 0))
        sport = str(ea.get("activity_type") or "").strip().lower()
        dist = _as_float(ea.get("distance_m"))
        dur_s = _as_float(ea.get("moving_duration_s") or ea.get("duration_s"))
        hr = _as_float(ea.get("avg_hr"))
        if sport in (WALKING_TYPES | ENDURANCE_TYPES) and dist and dist >= 500 and dur_s and dur_s >= 300 and hr and hr > 40:
            ef = (dist / (dur_s / 60.0)) / hr
            if day >= start_30:
                ef_by_type_cur.setdefault(sport, []).append(ef)
            elif day >= start_60:
                ef_by_type_prev.setdefault(sport, []).append(ef)

    cardio_eff: dict[str, Any] | None = None
    if ef_by_type_cur:
        top_sport = max(ef_by_type_cur, key=lambda s: len(ef_by_type_cur[s]))
        if len(ef_by_type_cur[top_sport]) >= 2:
            cur_med = round(float(statistics.median(ef_by_type_cur[top_sport])), 3)
            prev_vals = ef_by_type_prev.get(top_sport) or []
            prev_med = round(float(statistics.median(prev_vals)), 3) if len(prev_vals) >= 2 else None
            delta_pct = round(((cur_med - prev_med) / prev_med) * 100.0, 1) if (prev_med and prev_med > 0) else None
            cardio_eff = {
                "sport": top_sport,
                "current_30d": cur_med,
                "prev_30d": prev_med,
                "delta_pct": delta_pct,
                "count_30d": len(ef_by_type_cur[top_sport]),
            }

    # 2. 30d polarized zone mix (Z1-Z2 vs Z3-Z5)
    total_z_sec = sum(zone_secs.values())
    zone_mix_30d: dict[str, Any] | None = None
    if total_z_sec > 0:
        zones_out: list[dict[str, Any]] = []
        for z in range(1, 6):
            if zone_secs[z] <= 0:
                continue
            item: dict[str, Any] = {
                "zone": z,
                "label": f"Z{z}",
                "seconds": zone_secs[z],
                "pct": round((zone_secs[z] / total_z_sec) * 100.0, 1),
            }
            if hr_zone_bounds and z in hr_zone_bounds:
                item["min_bpm"] = hr_zone_bounds[z].get("min")
                item["max_bpm"] = hr_zone_bounds[z].get("max")
            zones_out.append(item)
        easy_pct = round(((zone_secs[1] + zone_secs[2]) / total_z_sec) * 100.0, 1)
        hard_pct = round(100.0 - easy_pct, 1)
        zone_mix_30d = {"easy_pct": easy_pct, "hard_pct": hard_pct, "total_min": int(round(total_z_sec / 60.0)), "zones": zones_out}

    # 3. Foster Monotony & Strain (7d)
    load_totals = _load_by_date(activities)
    daily_loads_7d = [load_totals.get(today - dt.timedelta(days=off), 0.0) for off in range(7)]
    active_days_7d = sum(1 for v in daily_loads_7d if v > 0)
    sum_load_7d = sum(daily_loads_7d)
    monotony_7d: float | None = None
    strain_7d: float | None = None
    if active_days_7d >= 3 and sum_load_7d > 0:
        stdev = statistics.pstdev(daily_loads_7d)
        if stdev > 0:
            monotony_7d = round((sum_load_7d / 7.0) / stdev, 2)
            strain_7d = int(round(sum_load_7d * monotony_7d))

    # 4. Daily-row derived metrics: weekly intensity, stress balance, streaks
    core_rows = sorted(
        (r for r in daily_rows if has_core_daily_metrics(r) and _parse_date(r.get("date_iso")) is not None),
        key=lambda r: str(r["date_iso"]),
    )
    rows_7d = _filter_window(core_rows, today=today, days=7)
    weekly_act_vals = [v for r in rows_7d if (v := compute_active_minutes(r)) is not None]
    intensity_goal = None
    for r in reversed(core_rows):
        g = _as_float(r.get("intensity_goal_min"))
        if g is not None and g > 0:
            intensity_goal = int(round(g))
            break
    weekly_act_sum = int(sum(weekly_act_vals)) if weekly_act_vals else None
    weekly_intensity = {
        "minutes": weekly_act_sum,
        "goal_min": intensity_goal or 150,
        "pct": int(round((weekly_act_sum / (intensity_goal or 150)) * 100.0)) if weekly_act_sum is not None else None,
    }

    bb_net_vals = [
        float(c) - abs(float(d))
        for r in rows_7d
        if (c := _as_float(r.get("body_battery_charged"))) is not None and (d := _as_float(r.get("body_battery_drained"))) is not None
    ]
    stress_balance_7d = {
        "rest_pct": _median_or_none(_numeric_values(rows_7d, "stress_rest_pct")),
        "high_pct": _median_or_none(_numeric_values(rows_7d, "stress_high_pct")),
        "bb_net_7d": int(round(sum(bb_net_vals))) if bb_net_vals else None,
    }

    step_streak = 0
    for r in reversed(core_rows):
        st = _as_float(r.get("steps"))
        sg = _as_float(r.get("step_goal"))
        if st is not None and sg is not None and sg > 0 and st >= sg:
            step_streak += 1
        elif st is not None:
            break

    sleep_streak = 0
    for r in reversed(core_rows):
        sl_s = _as_float(r.get("sleep_seconds"))
        need_m = _as_float(r.get("sleep_need_min"))
        if sl_s is not None and need_m is not None and need_m > 0 and (sl_s / 60.0) >= need_m:
            sleep_streak += 1
        elif sl_s is not None:
            break

    completed_rows_7d = [
        r for r in rows_7d if (d := _parse_date(r.get("date_iso"))) is not None and d < today
    ]
    bb_drivers_7d = _compute_bb_drivers_7d(completed_rows_7d or rows_7d)

    return {
        "cardio_efficiency": cardio_eff,
        "zone_mix_30d": zone_mix_30d,
        "monotony_7d": monotony_7d,
        "strain_7d": strain_7d,
        "weekly_intensity": weekly_intensity,
        "streaks": {"step_goal_days": step_streak, "sleep_goal_days": sleep_streak},
        "stress_balance_7d": stress_balance_7d,
        "bb_drivers_7d": bb_drivers_7d,
    }


def _load_target_band(baseline: float, readiness_score: float | None) -> tuple[int, int, str]:
    """Return (min_load, max_load, band_label) scaled by morning readiness."""
    if readiness_score is not None and readiness_score < 45:
        min_load = 0
        max_load = max(5, int(round(baseline * 0.70)))
        label = "Recovery day"
    elif readiness_score is not None and readiness_score >= 75:
        min_load = max(0, int(round(baseline * 0.85)))
        max_load = max(min_load + 8, int(round(baseline * 1.75)))
        label = "Push day"
    else:
        min_load = max(0, int(round(baseline * 0.60)))
        max_load = max(min_load + 5, int(round(baseline * 1.35)))
        label = "Steady day"
    return min_load, max_load, label


def compute_daily_load_target(
    daily_rows: Sequence[Mapping[str, Any]],
    activities: Sequence[Mapping[str, Any]],
    readiness: Mapping[str, Any] | None,
    pmc: Mapping[str, Any] | None,
    *,
    today: dt.date | None = None,
) -> dict[str, Any] | None:
    """Compute today's personalized Garmin Training Load target band and 7d hit rate."""
    target_today = today if today is not None else dt.date.today()
    daily_load, _fallback_count = _pmc_load_by_date(activities)

    start_28d = target_today - dt.timedelta(days=27)
    active_loads_28d = [
        val
        for day, val in daily_load.items()
        if start_28d <= day <= target_today and val > 0
    ]
    training_dates_28d: set[dt.date] = set()
    for act in activities:
        day = _parse_date(act.get("date_iso"))
        if day is None or not (start_28d <= day <= target_today):
            continue
        if not act.get("activity_type") or is_training_activity(act):
            training_dates_28d.add(day)
    training_loads_28d = [
        daily_load[day]
        for day in training_dates_28d
        if daily_load.get(day, 0.0) > 0
    ]
    ctl_raw = _as_float((pmc or {}).get("ctl"))
    if len(active_loads_28d) < 3 and (ctl_raw is None or ctl_raw < 5.0):
        return None

    if len(training_loads_28d) >= 3:
        med_load = _median_or_none(training_loads_28d)
    elif len(active_loads_28d) >= 3:
        med_load = _median_or_none(active_loads_28d)
    else:
        med_load = None
    baseline = max(
        4.0,
        float(med_load) if med_load is not None else 0.0,
        float(ctl_raw) if ctl_raw is not None else 0.0,
    )

    today_score = _as_float((readiness or {}).get("score"))
    min_load, max_load, band_label = _load_target_band(baseline, today_score)
    actual_load = int(round(daily_load.get(target_today, 0.0)))
    status = "under" if actual_load < min_load else ("over" if actual_load > max_load else "on_target")
    scale_max = max(int(round(max_load * 1.35)), actual_load, 10)

    baselines = compute_baselines(daily_rows, today=target_today)
    readiness_series = compute_daily_readiness_series(daily_rows, activities, baselines)
    completed_dates = [(target_today - dt.timedelta(days=offset)).isoformat() for offset in range(7, 0, -1)]
    pmc_series = compute_daily_pmc_series(activities, completed_dates)

    days_on_target_7d = 0
    tracked_days_7d = 0
    for d_iso in completed_dates:
        d_obj = _parse_date(d_iso)
        if d_obj is None:
            continue
        day_load = float(daily_load.get(d_obj, 0.0))
        day_score = _as_float(readiness_series.get(d_iso))
        day_ctl = _as_float(pmc_series.get(d_iso, {}).get("ctl"))
        day_base = max(day_ctl if (day_ctl is not None and day_ctl >= 5.0) else 0.0, baseline)
        d_min, d_max, _ = _load_target_band(day_base, day_score)
        if day_load <= 0 and not (d_min == 0 and day_score is not None):
            continue
        tracked_days_7d += 1
        if d_min <= int(round(day_load)) <= d_max:
            days_on_target_7d += 1

    return {
        "as_of_date": target_today.isoformat(),
        "min_load": min_load,
        "max_load": max_load,
        "actual_load": actual_load,
        "scale_max": scale_max,
        "status": status,
        "band_label": band_label,
        "days_on_target_7d": days_on_target_7d,
        "tracked_days_7d": tracked_days_7d,
    }


_BB_EVENT_LABELS: dict[str, str] = {
    "SLEEP": "Sleep",
    "ACTIVITY": "Workout",
    "STRESS": "High stress",
    "RECOVERY": "Rest",
    "NAP": "Nap",
}


def _parse_bb_event_start_ms(raw_start: Any) -> float | None:
    """Parse Garmin BB eventStartTimeGmt (ISO string or epoch s/ms) into UTC epoch ms."""
    if raw_start is None or isinstance(raw_start, bool):
        return None
    if isinstance(raw_start, (int, float)):
        val = float(raw_start)
        if not math.isfinite(val):
            return None
        return val * 1000.0 if abs(val) < 1e11 else val
    text = str(raw_start).strip()
    if not text:
        return None
    norm = text.replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(norm)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.timestamp() * 1000.0


def _bb_tz_offset_minutes(raw_offset: Any, default_offset_minutes: int | None) -> int:
    val = _as_float(raw_offset)
    if val is not None:
        return int(round(val / 60_000.0)) if abs(val) > 1000 else int(round(val))
    return int(default_offset_minutes) if default_offset_minutes is not None else 0


def build_day_energy_timeline(
    raw_bb_payload: Any,
    fallback_bb_events: Any = None,
    *,
    target_date_iso: str | None = None,
    fallback_date_iso: str | None = None,
    tz_offset_minutes: int | None = None,
) -> dict[str, Any] | None:
    """Build a chronological daily Body Battery event timeline from raw snapshots or fallback events."""
    candidates: list[Mapping[str, Any]] = []
    if isinstance(raw_bb_payload, Mapping):
        candidates = [raw_bb_payload]
    elif isinstance(raw_bb_payload, list):
        candidates = [item for item in raw_bb_payload if isinstance(item, Mapping)]

    chosen: Mapping[str, Any] | None = None
    with_events = [
        item for item in candidates
        if isinstance(item.get("bodyBatteryActivityEvent"), list) and item.get("bodyBatteryActivityEvent")
    ]
    if target_date_iso:
        for item in with_events:
            if str(item.get("date") or "")[:10] == target_date_iso:
                chosen = item
                break
    if chosen is None and with_events:
        with_events_sorted = sorted(with_events, key=lambda item: str(item.get("date") or ""))
        chosen = with_events_sorted[-1]

    if chosen is not None:
        as_of_date = str(chosen.get("date") or "")[:10] or (target_date_iso or "")
        parsed_events: list[tuple[float, dict[str, Any]]] = []
        for idx, evt in enumerate(chosen.get("bodyBatteryActivityEvent") or []):
            if not isinstance(evt, Mapping):
                continue
            ev_type = str(evt.get("eventType") or "").upper().strip() or "OTHER"
            label = _BB_EVENT_LABELS.get(ev_type, ev_type.replace("_", " ").title())
            impact_raw = _as_float(evt.get("bodyBatteryImpact"))
            impact = int(round(impact_raw)) if impact_raw is not None else None
            dur_ms = _as_float(evt.get("durationInMilliseconds"))
            duration_min = int(round(dur_ms / 60_000.0)) if (dur_ms is not None and dur_ms >= 0) else None
            start_ms = _parse_bb_event_start_ms(evt.get("eventStartTimeGmt"))
            offset_min = _bb_tz_offset_minutes(evt.get("timezoneOffset"), tz_offset_minutes)
            start_hhmm: str | None = None
            end_hhmm: str | None = None
            if start_ms is not None:
                start_hhmm = _fmt_local_hhmm(start_ms, offset_min)
                if dur_ms is not None and dur_ms > 0:
                    end_hhmm = _fmt_local_hhmm(start_ms + dur_ms, offset_min)
            sort_key = start_ms if start_ms is not None else float(idx)
            parsed_events.append(
                (
                    sort_key,
                    {
                        "type": ev_type,
                        "label": label,
                        "start_hhmm": start_hhmm,
                        "end_hhmm": end_hhmm,
                        "duration_min": duration_min,
                        "impact": impact,
                    },
                )
            )
        if parsed_events:
            parsed_events.sort(key=lambda pair: pair[0])
            return {
                "as_of_date": as_of_date,
                "is_today": bool(target_date_iso and as_of_date == target_date_iso),
                "events": [ev for _, ev in parsed_events],
            }

    fallback_list = _parse_json_field(fallback_bb_events) if isinstance(fallback_bb_events, str) else fallback_bb_events
    if isinstance(fallback_list, list) and fallback_list:
        fb_events: list[dict[str, Any]] = []
        for evt in fallback_list:
            if not isinstance(evt, Mapping):
                continue
            ev_type = str(evt.get("type") or "").upper().strip() or "OTHER"
            impact_raw = _as_float(evt.get("impact"))
            dur_raw = _as_float(evt.get("duration_min"))
            fb_events.append(
                {
                    "type": ev_type,
                    "label": _BB_EVENT_LABELS.get(ev_type, ev_type.replace("_", " ").title()),
                    "start_hhmm": None,
                    "end_hhmm": None,
                    "duration_min": int(round(dur_raw)) if dur_raw is not None else None,
                    "impact": int(round(impact_raw)) if impact_raw is not None else None,
                }
            )
        if fb_events:
            as_of_date = fallback_date_iso or target_date_iso or ""
            return {
                "as_of_date": as_of_date,
                "is_today": bool(target_date_iso and as_of_date == target_date_iso),
                "events": fb_events,
            }

    return None


def _local_epoch_to_sleep_axis_min(raw_ts: Any) -> tuple[float, str] | None:
    """Convert local-epoch s/ms sleep timestamp to (minutes_since_18:00, 'HH:MM')."""
    ts_s = _to_epoch_seconds(raw_ts)
    if ts_s is None:
        return None
    try:
        parsed = dt.datetime.fromtimestamp(ts_s, tz=dt.UTC)
    except (OverflowError, OSError, ValueError):
        return None
    clock_min = parsed.hour * 60 + parsed.minute + parsed.second / 60.0
    # Noon-to-noon axis anchored at 18:00 so 23:30 (330) and 01:15 (435) stay contiguous.
    axis_min = (clock_min - 18 * 60) % 1440.0
    return axis_min, parsed.strftime("%H:%M")


def _fmt_axis_hhmm(axis_min: float) -> str:
    clock_min = int(round((axis_min + 18 * 60) % 1440.0)) % 1440
    return f"{clock_min // 60:02d}:{clock_min % 60:02d}"


def compute_sleep_schedule_7d(
    daily_rows: Sequence[Mapping[str, Any]],
    sleep_intel: Mapping[str, Any] | None = None,
    *,
    today: dt.date | None = None,
) -> dict[str, Any] | None:
    """Build 7-night sleep schedule consistency bars and suggested bedtime window."""
    target_today = today if today is not None else dt.date.today()
    rows_7d = _filter_window(daily_rows, today=target_today, days=7)
    raw_nights: list[dict[str, Any]] = []
    for row in sorted(rows_7d, key=lambda r: str(r.get("date_iso") or "")):
        bed_pair = _local_epoch_to_sleep_axis_min(row.get("sleep_start_ts"))
        wake_pair = _local_epoch_to_sleep_axis_min(row.get("sleep_end_ts"))
        d_obj = _parse_date(row.get("date_iso"))
        if bed_pair is None or wake_pair is None or d_obj is None:
            continue
        bed_min, bed_hhmm = bed_pair
        wake_min, wake_hhmm = wake_pair
        if wake_min <= bed_min:
            wake_min += 1440.0
        span_min = wake_min - bed_min
        if span_min < 60.0 or span_min > 960.0:
            continue
        sleep_s = _as_float(row.get("sleep_seconds"))
        dur_min = int(round(sleep_s / 60.0)) if (sleep_s is not None and sleep_s > 0) else int(round(span_min))
        raw_nights.append(
            {
                "date_iso": d_obj.isoformat(),
                "short_day": d_obj.strftime("%a"),
                "bed_hhmm": bed_hhmm,
                "wake_hhmm": wake_hhmm,
                "bed_min": bed_min,
                "wake_min": wake_min,
                "duration_min": dur_min,
            }
        )

    if len(raw_nights) < 3:
        return None

    axis_start = math.floor((min(n["bed_min"] for n in raw_nights) - 30.0) / 60.0) * 60.0
    axis_end = math.ceil((max(n["wake_min"] for n in raw_nights) + 30.0) / 60.0) * 60.0
    axis_span = max(240.0, axis_end - axis_start)

    nights_out: list[dict[str, Any]] = []
    for n in raw_nights:
        left_pct = round(max(0.0, min(100.0, (n["bed_min"] - axis_start) / axis_span * 100.0)), 1)
        width_pct = round(max(2.0, min(100.0 - left_pct, (n["wake_min"] - n["bed_min"]) / axis_span * 100.0)), 1)
        nights_out.append(
            {
                "date_iso": n["date_iso"],
                "short_day": n["short_day"],
                "bed_hhmm": n["bed_hhmm"],
                "wake_hhmm": n["wake_hhmm"],
                "duration_min": n["duration_min"],
                "left_pct": left_pct,
                "width_pct": width_pct,
            }
        )

    axis_labels = [
        _fmt_axis_hhmm(axis_start),
        _fmt_axis_hhmm(axis_start + axis_span / 3.0),
        _fmt_axis_hhmm(axis_start + 2.0 * axis_span / 3.0),
        _fmt_axis_hhmm(axis_end),
    ]

    median_bed = float(statistics.median(n["bed_min"] for n in raw_nights))
    median_wake = float(statistics.median(n["wake_min"] for n in raw_nights))
    need_raw = _as_float((sleep_intel or {}).get("next_sleep_need_min"))
    target_sleep_min = int(round(need_raw)) if (need_raw is not None and 240.0 <= need_raw <= 720.0) else 480
    target_bed = median_wake - target_sleep_min

    return {
        "nights": nights_out,
        "axis_labels": axis_labels,
        "median_bed_hhmm": _fmt_axis_hhmm(median_bed),
        "median_wake_hhmm": _fmt_axis_hhmm(median_wake),
        "suggested_bed_start_hhmm": _fmt_axis_hhmm(target_bed - 15.0),
        "suggested_bed_end_hhmm": _fmt_axis_hhmm(target_bed + 15.0),
        "target_sleep_min": target_sleep_min,
    }


def _normalize_pr_sport(raw_type: Any) -> str:
    norm = str(raw_type or "").strip().lower()
    if norm in {"treadmill_running", "trail_running", "track_running"}:
        return "running"
    if norm in {"indoor_cycling", "road_biking", "mountain_biking", "virtual_ride"}:
        return "cycling"
    return norm


def _fmt_pace_min_per_km(duration_s: float, distance_m: float) -> str:
    sec_per_km = duration_s / (distance_m / 1000.0)
    mins = int(sec_per_km // 60)
    secs = int(round(sec_per_km - mins * 60))
    if secs == 60:
        mins += 1
        secs = 0
    return f"{mins}:{secs:02d} /km"


def compute_activity_prs(activities: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute per-sport Personal Bests when a sport has >= 2 activities (excluding strength)."""
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for act in activities:
        sport = _normalize_pr_sport(act.get("activity_type"))
        if not sport or sport == "strength_training":
            continue
        if act.get("activity_id") is None:
            continue
        grouped.setdefault(sport, []).append(act)

    by_sport: dict[str, list[dict[str, Any]]] = {}
    pr_badges_by_activity: dict[str, list[str]] = {}

    def _record(sport: str, key: str, label: str, value: str, act: Mapping[str, Any]) -> None:
        aid = str(act["activity_id"])
        by_sport.setdefault(sport, []).append(
            {
                "key": key,
                "label": label,
                "value": value,
                "date_iso": str(act.get("date_iso") or ""),
                "activity_id": aid,
            }
        )
        pr_badges_by_activity.setdefault(aid, []).append(label)

    for sport, items in grouped.items():
        if len(items) < 2:
            continue

        if sport == "running":
            runs_3k = [
                a for a in items
                if (_as_float(a.get("distance_m")) or 0) >= 3000.0 and (_as_float(a.get("duration_s")) or 0) > 0
            ]
            if runs_3k:
                best = min(runs_3k, key=lambda a: float(a["duration_s"]) / float(a["distance_m"]))
                _record(sport, "pace_3k", "Fastest pace (3K+)", _fmt_pace_min_per_km(float(best["duration_s"]), float(best["distance_m"])), best)
            runs_5k = [
                a for a in items
                if (_as_float(a.get("distance_m")) or 0) >= 5000.0 and (_as_float(a.get("duration_s")) or 0) > 0
            ]
            if runs_5k:
                best = min(runs_5k, key=lambda a: float(a["duration_s"]) / float(a["distance_m"]))
                _record(sport, "pace_5k", "Fastest pace (5K+)", _fmt_pace_min_per_km(float(best["duration_s"]), float(best["distance_m"])), best)
            with_dist = [a for a in items if (_as_float(a.get("distance_m")) or 0) > 0]
            if with_dist:
                best = max(with_dist, key=lambda a: float(a["distance_m"]))
                _record(sport, "longest", "Longest run", f"{float(best['distance_m']) / 1000.0:.1f} km", best)
            with_elev = [a for a in items if (_as_float(a.get("elevation_gain_m")) or 0) >= 20.0]
            if with_elev:
                best = max(with_elev, key=lambda a: float(a["elevation_gain_m"]))
                _record(sport, "climb", "Biggest climb", f"+{int(round(float(best['elevation_gain_m'])))} m", best)

        elif sport == "cycling":
            with_dist = [a for a in items if (_as_float(a.get("distance_m")) or 0) > 0]
            if with_dist:
                best = max(with_dist, key=lambda a: float(a["distance_m"]))
                _record(sport, "longest", "Longest ride", f"{float(best['distance_m']) / 1000.0:.1f} km", best)
            def _ride_eff_dur(act: Mapping[str, Any]) -> float:
                mov_s = _as_float(act.get("moving_duration_s"))
                if mov_s is not None and mov_s >= 60.0:
                    return mov_s
                return _as_float(act.get("duration_s")) or 0.0

            rides_10k = [
                a for a in items
                if (_as_float(a.get("distance_m")) or 0) >= 10000.0 and _ride_eff_dur(a) > 0
            ]
            if rides_10k:
                best = max(rides_10k, key=lambda a: float(a["distance_m"]) / _ride_eff_dur(a))
                speed_kmh = (float(best["distance_m"]) / 1000.0) / (_ride_eff_dur(best) / 3600.0)
                _record(sport, "speed_10k", "Fastest avg (10K+)", f"{speed_kmh:.1f} km/h", best)
            with_elev = [a for a in items if (_as_float(a.get("elevation_gain_m")) or 0) >= 50.0]
            if with_elev:
                best = max(with_elev, key=lambda a: float(a["elevation_gain_m"]))
                _record(sport, "climb", "Biggest climb", f"+{int(round(float(best['elevation_gain_m'])))} m", best)

        elif sport == "walking":
            with_dist = [a for a in items if (_as_float(a.get("distance_m")) or 0) > 0]
            if with_dist:
                best = max(with_dist, key=lambda a: float(a["distance_m"]))
                _record(sport, "longest", "Longest walk", f"{float(best['distance_m']) / 1000.0:.1f} km", best)
            with_elev = [a for a in items if (_as_float(a.get("elevation_gain_m")) or 0) >= 20.0]
            if with_elev:
                best = max(with_elev, key=lambda a: float(a["elevation_gain_m"]))
                _record(sport, "climb", "Biggest climb", f"+{int(round(float(best['elevation_gain_m'])))} m", best)

        elif sport == "floor_climbing":
            with_elev = [a for a in items if (_as_float(a.get("elevation_gain_m")) or 0) > 0]
            if with_elev:
                best = max(with_elev, key=lambda a: float(a["elevation_gain_m"]))
                _record(sport, "climb", "Biggest climb", f"+{int(round(float(best['elevation_gain_m'])))} m", best)
            with_vam = [
                a for a in items
                if (_as_float(a.get("duration_s")) or 0) >= 300.0 and (_as_float(a.get("vam_m_per_h")) or 0) > 0
            ]
            if with_vam:
                best = max(with_vam, key=lambda a: float(a["vam_m_per_h"]))
                _record(sport, "vam", "Fastest climb rate", f"{int(round(float(best['vam_m_per_h'])))} m/h", best)

    return {
        "by_sport": by_sport,
        "pr_badges_by_activity": pr_badges_by_activity,
    }


DAILY_STATUS_VALUES = ("Rest", "Take it easy", "Moderate", "Push")


def compute_daily_status(
    daily_rows: Sequence[Mapping[str, Any]],
    acwr: Mapping[str, Any] | None,
    sleep_intel: Mapping[str, Any] | None,
    health_signals: Mapping[str, Any] | None,
    data_coverage: Mapping[str, Any] | None,
    baselines: Mapping[str, Any] | None,
    *,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Deterministically compute today's training readiness status enum."""
    del today  # reserved for signature consistency with other analytics helpers
    unavailable = set((data_coverage or {}).get("unavailable_domains") or ())

    core_rows = [row for row in daily_rows if has_core_daily_metrics(row)]
    latest: Mapping[str, Any] = core_rows[-1] if core_rows else (daily_rows[-1] if daily_rows else {})

    acwr_ratio = _as_float((acwr or {}).get("ratio"))
    sleep_debt_min = None if "sleep" in unavailable else _as_float((sleep_intel or {}).get("sleep_debt_7d_min"))
    sleep_score = None if "sleep" in unavailable else _as_float(latest.get("sleep_score"))
    hrv_status = (
        ""
        if "hrv" in unavailable
        else str(latest.get("hrv_status") or "").strip().upper()
    )
    hrv_delta_pct = None if "hrv" in unavailable else _as_float((baselines or {}).get("hrv_delta_pct"))
    stress_avg = _as_float(latest.get("stress_avg"))
    hs_status = str((health_signals or {}).get("status") or "ok")

    rest_reasons: list[str] = []
    if hs_status == "alert":
        rest_reasons.append("Vital signal alert")
    if acwr_ratio is not None and acwr_ratio > 1.5:
        rest_reasons.append(f"High load ratio ({acwr_ratio:.2f}x)")
    if sleep_score is not None and sleep_score < 50:
        rest_reasons.append(f"Low sleep score ({int(round(sleep_score))})")
    if sleep_debt_min is not None and sleep_debt_min <= -540:
        if (sleep_score is not None and sleep_score < 65) or hrv_status in {"POOR", "LOW"} or (
            stress_avg is not None and stress_avg >= 45
        ):
            debt_hm = format_minutes_hm(abs(sleep_debt_min)) or f"{int(round(abs(sleep_debt_min)))}m"
            rest_reasons.append(f"Heavy 7d sleep debt (-{debt_hm}) with recovery strain")

    easy_reasons: list[str] = []
    if acwr_ratio is not None and acwr_ratio > 1.3:
        easy_reasons.append(f"Elevated load ratio ({acwr_ratio:.2f}x)")
    if sleep_debt_min is not None and sleep_debt_min <= -240:
        debt_hm = format_minutes_hm(abs(sleep_debt_min)) or f"{int(round(abs(sleep_debt_min)))}m"
        easy_reasons.append(f"7d sleep debt (-{debt_hm})")
    if sleep_score is not None and sleep_score < 68:
        easy_reasons.append(f"Below-target sleep score ({int(round(sleep_score))})")
    if hrv_status in {"UNBALANCED", "LOW", "POOR"}:
        easy_reasons.append(f"HRV {hrv_status.lower()}")
    if hrv_delta_pct is not None and hrv_delta_pct <= -12.0:
        easy_reasons.append(f"HRV {int(round(hrv_delta_pct))}% vs 28d")
    if stress_avg is not None and stress_avg >= 38:
        easy_reasons.append(f"Elevated daytime stress ({int(round(stress_avg))})")
    if hs_status == "watch":
        easy_reasons.append("Vital signal on watch")

    has_any_signal = any(
        val is not None
        for val in (acwr_ratio, sleep_debt_min, sleep_score, hrv_delta_pct, stress_avg)
    ) or bool(hrv_status) or hs_status not in {"", "no_data"}

    if rest_reasons:
        status = "Rest"
        badge_tone = "red"
        status_badge = "red"
        reasons = rest_reasons + [r for r in easy_reasons if r not in rest_reasons]
    elif easy_reasons:
        status = "Take it easy"
        badge_tone = "yellow"
        status_badge = "yellow"
        reasons = easy_reasons
    elif (
        has_any_signal
        and hs_status in {"ok", "no_data"}
        and (sleep_debt_min is None or sleep_debt_min > -120)
        and (sleep_score is None or sleep_score >= 78)
        and hrv_status in {"", "BALANCED", "HIGH"}
        and (hrv_delta_pct is None or hrv_delta_pct > -8.0)
        and (stress_avg is None or stress_avg <= 30)
        and (acwr_ratio is None or acwr_ratio <= 1.15)
    ):
        status = "Push"
        badge_tone = "green"
        status_badge = "green"
        reasons = ["Recovery markers aligned for harder work"]
    else:
        status = "Moderate"
        badge_tone = "blue"
        status_badge = "green"
        reasons = ["Steady recovery markers — stick to moderate effort"] if has_any_signal else ["Limited recovery data today"]

    return {
        "status": status,
        "badge_tone": badge_tone,
        "status_badge": status_badge,
        "reasons": reasons[:4],
        "inputs": {
            "acwr_ratio": acwr_ratio,
            "sleep_debt_7d_min": int(round(sleep_debt_min)) if sleep_debt_min is not None else None,
            "sleep_score": int(round(sleep_score)) if sleep_score is not None else None,
            "hrv_status": hrv_status or None,
            "hrv_delta_pct": hrv_delta_pct,
            "stress_avg": int(round(stress_avg)) if stress_avg is not None else None,
            "health_signals_status": hs_status,
        },
    }


def _parse_utc_timestamp_ms(raw: Any) -> float | None:
    """Parse ISO UTC datetime string (e.g. '2026-12-25 18:43:37' or 'Z') into epoch ms."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC).timestamp() * 1000.0


def _activity_end_ms(activity: Mapping[str, Any]) -> float | None:
    raw_obj = activity.get("raw_json")
    raw: Mapping[str, Any] = {}
    if isinstance(raw_obj, Mapping):
        raw = raw_obj
    elif isinstance(raw_obj, str) and raw_obj.strip():
        try:
            parsed = json.loads(raw_obj)
            if isinstance(parsed, Mapping):
                raw = parsed
        except (TypeError, json.JSONDecodeError):
            raw = {}
    end_ms = _parse_utc_timestamp_ms(raw.get("endTimeGMT"))
    if end_ms is not None:
        return end_ms
    start_ms = _parse_utc_timestamp_ms(activity.get("start_time_utc") or raw.get("startTimeGMT"))
    dur_s = _as_float(activity.get("duration_s"))
    if start_ms is not None and dur_s is not None and dur_s > 0:
        return start_ms + dur_s * 1000.0
    return None


def is_training_activity(activity: Mapping[str, Any]) -> bool:
    """Return True for sports/training activities; exclude walking, light hiking, and motorized rides."""
    sport = str(activity.get("activity_type") or "").strip().lower()
    if (
        not sport
        or sport in {"walking", "casual_walking", "auto_racing", "driving"}
        or sport.startswith("motorcycl")
    ):
        return False
    if sport == "hiking":
        load = _as_float(activity.get("training_load")) or 0.0
        elev = _as_float(activity.get("elevation_gain_m")) or 0.0
        max_hr = _as_float(activity.get("max_hr")) or 0.0
        return not (load < 25.0 and elev < 150.0 and max_hr < 130.0)
    return True


def _interp_hr_at(
    samples: Sequence[tuple[float, float]],
    target_ms: float,
    *,
    max_gap_ms: float = 270_000.0,
) -> float | None:
    """Linearly interpolate HR at target_ms between nearest left/right samples within max_gap_ms."""
    left: tuple[float, float] | None = None
    right: tuple[float, float] | None = None
    for ts_ms, bpm in samples:
        if ts_ms <= target_ms:
            left = (ts_ms, bpm)
        elif ts_ms >= target_ms:
            right = (ts_ms, bpm)
            break
    if left is None or right is None:
        return None
    span = right[0] - left[0]
    if span > max_gap_ms:
        return None
    if span == 0:
        return left[1]
    frac = (target_ms - left[0]) / span
    return left[1] + (right[1] - left[1]) * frac


def compute_activity_hrr(
    activity: Mapping[str, Any],
    hr_values: Sequence[Sequence[Any]] | None,
    *,
    resting_hr: float | None = None,
) -> dict[str, Any] | None:
    """Compute post-workout HR Recovery from ~2m Garmin intraday heartRateValues.

    Uses hr_end strictly inside [-2.0m .. 0.0m] before endTimeGMT, linearly interpolates
    +2.0m and +5.0m HR (requires bracketing samples <= 4.5m apart), and suppresses Slow
    ratings when cooldown or strength_training is detected.
    """
    if not hr_values or not is_training_activity(activity):
        return None
    end_ms = _activity_end_ms(activity)
    if end_ms is None:
        return None

    samples: list[tuple[float, float]] = []
    for entry in hr_values:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        ts = _as_float(entry[0])
        bpm = _as_float(entry[1])
        if ts is None or bpm is None or ts <= 0 or not (30.0 <= bpm <= 240.0):
            continue
        ts_ms = ts * 1000.0 if abs(ts) < 1e11 else ts
        if end_ms - 180_000.0 <= ts_ms <= end_ms + 960_000.0:
            samples.append((ts_ms, bpm))
    if not samples:
        return None
    samples.sort(key=lambda pair: pair[0])

    # Select peak end-of-workout HR inside [-2.0m .. +1.0m] to tolerate Garmin's 2m sample lag,
    # then anchor +2.0m / +5.0m / curve / calm offsets strictly to anchor_ms so the drop span
    # is always an exact 2.0 or 5.0 minutes.
    end_candidates = [(ts_ms, bpm) for ts_ms, bpm in samples if end_ms - 120_000.0 <= ts_ms <= end_ms + 60_000.0]
    if end_candidates:
        anchor_ms, hr_end = max(end_candidates, key=lambda pair: (pair[1], -abs(pair[0] - end_ms)))
    elif any(end_ms < ts_ms <= end_ms + 300_000.0 for ts_ms, _ in samples):
        hr_end = _as_float(activity.get("avg_hr"))
        if hr_end is None:
            return None
        anchor_ms = end_ms
    else:
        return None
    post_samples = [(ts_ms, bpm) for ts_ms, bpm in samples if anchor_ms < ts_ms <= anchor_ms + 900_000.0]

    max_hr = _as_float(activity.get("max_hr"))
    if hr_end < 110.0 and (max_hr is None or max_hr < 120.0):
        return None

    hr_2m = _interp_hr_at(samples, anchor_ms + 120_000.0)
    hr_5m = _interp_hr_at(samples, anchor_ms + 300_000.0)
    hrr_2m_bpm = max(0, int(round(hr_end - hr_2m))) if hr_2m is not None else None
    hrr_5m_bpm = max(0, int(round(hr_end - hr_5m))) if hr_5m is not None else None

    curve_samples = [(ts_ms, bpm) for ts_ms, bpm in samples if anchor_ms <= ts_ms <= anchor_ms + 600_000.0]
    curve: list[dict[str, Any]] = []
    if not curve_samples or (curve_samples[0][0] - anchor_ms) / 60_000.0 > 0.3:
        curve.append({"min": 0.0, "bpm": int(round(hr_end))})
    for ts_ms, bpm in curve_samples:
        if len(curve) >= 8:
            break
        curve.append({"min": round((ts_ms - anchor_ms) / 60_000.0, 1), "bpm": int(round(bpm))})

    if hrr_2m_bpm is None and len(curve) < 2:
        return None

    avg_hr = _as_float(activity.get("avg_hr"))
    cooldown_detected = bool(
        (avg_hr is not None and hr_end < avg_hr - 10.0)
        or (max_hr is not None and hr_end < 0.70 * max_hr)
    )
    is_strength = str(activity.get("activity_type") or "").strip().lower() == "strength_training"

    rating: str | None = None
    if not cooldown_detected and not is_strength and hrr_2m_bpm is not None:
        if hrr_2m_bpm >= 35:
            rating = "Excellent"
        elif hrr_2m_bpm >= 25:
            rating = "Good"
        elif hrr_2m_bpm >= 15:
            rating = "Fair"
        else:
            rating = "Slow"

    threshold = (
        max(100.0, float(round(float(resting_hr) + 35.0)))
        if (resting_hr is not None and resting_hr > 30.0)
        else 100.0
    )
    calm_min: float | None = None
    calm_status = "incomplete"
    if hr_end <= threshold:
        calm_status = "already_calm"
    else:
        max_post_offset = 0.0
        for ts_ms, bpm in post_samples:
            offset_min = (ts_ms - anchor_ms) / 60_000.0
            if offset_min > max_post_offset:
                max_post_offset = offset_min
            if bpm <= threshold:
                calm_min = round(offset_min, 1)
                calm_status = "reached"
                break
        if calm_status != "reached" and max_post_offset >= 12.0:
            calm_status = "over_15m"

    return {
        "hr_end": int(round(hr_end)),
        "hrr_2m_bpm": hrr_2m_bpm,
        "hrr_5m_bpm": hrr_5m_bpm,
        "rating": rating,
        "cooldown_detected": cooldown_detected,
        "is_strength": is_strength,
        "calm_min": calm_min,
        "calm_status": calm_status,
        "calm_threshold_bpm": int(round(threshold)),
        "curve": curve,
        "is_estimated": True,
        "sample_interval_s": 120,
    }


def compute_sport_hrr_summary(enriched_activities: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Aggregate 2m HRR per normalized cardio sport using rolling medians (excl. strength & cooldowns)."""
    grouped: dict[str, list[tuple[str, int, float | None]]] = {}
    for act in enriched_activities:
        if not is_training_activity(act):
            continue
        sport = _normalize_pr_sport(act.get("activity_type"))
        if not sport or sport == "strength_training":
            continue
        hrr = act.get("hrr")
        if not isinstance(hrr, Mapping) or hrr.get("cooldown_detected"):
            continue
        drop = hrr.get("hrr_2m_bpm")
        if drop is None or isinstance(drop, bool):
            continue
        sort_key = str(act.get("start_time_utc") or act.get("start_time_local") or act.get("date_iso") or "")
        hr_end = _as_float(hrr.get("hr_end"))
        grouped.setdefault(sport, []).append((sort_key, int(drop), hr_end))

    out: dict[str, dict[str, Any]] = {}
    for sport, items in grouped.items():
        items.sort(key=lambda pair: pair[0])
        vals = [v for _, v, _ in items]
        hr_ends = [hr for _, _, hr in items if hr is not None]
        avg_val = int(round(sum(vals) / len(vals)))
        latest_val = vals[-1]
        median_hr_end = int(round(statistics.median(hr_ends))) if hr_ends else None
        trend: str | None = None
        if len(vals) < 3:
            recent_median_2m = int(round(statistics.median(vals)))
            baseline_median_2m: int | None = None
            delta_bpm: int | None = None
        else:
            if len(vals) <= 5:
                recent = vals[-2:]
                prior = vals[:-2]
            else:
                k = min(5, len(vals) // 2)
                recent = vals[-k:]
                prior = vals[:-k]
            recent_med = statistics.median(recent)
            prior_med = statistics.median(prior)
            diff = recent_med - prior_med
            if diff >= 3.0:
                trend = "improving"
            elif diff <= -3.0:
                trend = "slower"
            else:
                trend = "steady"
            recent_median_2m = int(round(recent_med))
            baseline_median_2m = int(round(prior_med))
            delta_bpm = int(round(diff))
        out[sport] = {
            "avg_2m_bpm": avg_val,
            "latest_2m_bpm": latest_val,
            "count": len(vals),
            "trend": trend,
            "recent_median_2m_bpm": recent_median_2m,
            "baseline_median_2m_bpm": baseline_median_2m,
            "delta_bpm": delta_bpm,
            "median_hr_end": median_hr_end,
        }
    return out


_HRR_TREND_ADVICE = {
    "improving": (
        "Your heart rate is dropping faster after cardio — aerobic fitness is trending up. "
        "Keep your current rhythm."
    ),
    "steady": "Recovery speed is steady at your usual baseline — keep training as planned.",
    "slower": (
        "Recovery has slowed down recently — consider 1–2 lighter days, extra sleep, "
        "and hydration before pushing hard."
    ),
}


def compute_hrr_trends(
    enriched_activities: Sequence[Mapping[str, Any]],
    *,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Build per-sport HRR trend series, rolling medians, and plain-English advice for Insights UI."""
    del today
    grouped: dict[str, list[tuple[str, str, int, int | None]]] = {}
    for act in enriched_activities:
        if not is_training_activity(act):
            continue
        sport = _normalize_pr_sport(act.get("activity_type"))
        if not sport or sport == "strength_training":
            continue
        hrr = act.get("hrr")
        if not isinstance(hrr, Mapping) or hrr.get("cooldown_detected"):
            continue
        drop = hrr.get("hrr_2m_bpm")
        if drop is None or isinstance(drop, bool):
            continue
        date_iso = str(act.get("date_iso") or "")[:10]
        sort_key = str(act.get("start_time_utc") or act.get("start_time_local") or date_iso)
        hr_end_raw = _as_float(hrr.get("hr_end"))
        hr_end_int = int(round(hr_end_raw)) if hr_end_raw is not None else None
        grouped.setdefault(sport, []).append((sort_key, date_iso, int(drop), hr_end_int))

    summaries = compute_sport_hrr_summary(enriched_activities)
    sports_with_meta: list[tuple[str, int, str, dict[str, Any]]] = []
    for sport, items in grouped.items():
        summary = summaries.get(sport)
        if not summary:
            continue
        items.sort(key=lambda pair: pair[0])
        vals = [v for _, _, v, _ in items]
        points: list[dict[str, Any]] = []
        for idx, (_sk, date_iso, drop, hr_end_int) in enumerate(items):
            win = vals[max(0, idx - 2) : idx + 1]
            rolling = round(float(statistics.median(win)), 1)
            points.append(
                {
                    "date_iso": date_iso,
                    "hrr_2m_bpm": drop,
                    "hr_end": hr_end_int,
                    "rolling_2m_bpm": rolling,
                }
            )
        count = int(summary["count"])
        trend = summary.get("trend")
        if trend in _HRR_TREND_ADVICE:
            advice = _HRR_TREND_ADVICE[trend]
        else:
            remaining = max(1, 3 - count)
            noun = "session" if remaining == 1 else "sessions"
            advice = f"Log {remaining} more clean cardio {noun} to see your recovery trend."
        latest_key = items[-1][0]
        sports_with_meta.append(
            (
                latest_key,
                count,
                sport,
                {
                    "sport": sport,
                    "label": format_sport_label(sport),
                    "summary": summary,
                    "advice": advice,
                    "points": points,
                },
            )
        )

    if not sports_with_meta:
        return {"default_sport": None, "sports": []}

    # default_sport: most recent clean session (tie-break highest count, then alphabetical).
    default_candidates = sorted(
        sports_with_meta,
        key=lambda t: (t[0], t[1]),
        reverse=True,
    )
    best_latest, best_count = default_candidates[0][0], default_candidates[0][1]
    default_sport_name = min(t[2] for t in default_candidates if t[0] == best_latest and t[1] == best_count)

    # Order displayed sport tabs by count desc, then latest date desc, then alphabetical.
    sports_with_meta.sort(key=lambda t: (-t[1], t[2]))
    sports_with_meta.sort(key=lambda t: t[0], reverse=True)
    sports_with_meta.sort(key=lambda t: -t[1])
    return {
        "default_sport": default_sport_name,
        "sports": [t[3] for t in sports_with_meta],
    }


def _easy_hard_from_zones(hr_zones: Any) -> tuple[float | None, float | None]:
    if isinstance(hr_zones, Mapping):
        easy = _as_float(hr_zones.get("easy_pct"))
        hard = _as_float(hr_zones.get("hard_pct"))
        if easy is not None or hard is not None:
            return easy, hard
    if not isinstance(hr_zones, Sequence) or isinstance(hr_zones, (str, bytes)):
        return None, None
    easy_s = 0.0
    hard_s = 0.0
    for z in hr_zones:
        if not isinstance(z, Mapping):
            continue
        secs = _as_float(z.get("seconds")) or 0.0
        zone_num = int(z.get("zone") or 0)
        if zone_num in (1, 2):
            easy_s += secs
        elif zone_num in (3, 4, 5):
            hard_s += secs
    total = easy_s + hard_s
    if total <= 0:
        return None, None
    easy_pct = round((easy_s / total) * 100.0, 1)
    hard_pct = round(100.0 - easy_pct, 1)
    return easy_pct, hard_pct


def compute_sport_context(
    enriched_activities: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    sport_filter: str | None = None,
    target_activity_id: str | None = None,
    max_age_days: int = 14,
    pmc: Mapping[str, Any] | None = None,
    vo2_latest: Mapping[str, Any] | None = None,
    daily_status: Mapping[str, Any] | None = None,
    sleep_intel: Mapping[str, Any] | None = None,
    hr_profile: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build experience-aware context for the latest training activity (or a specific target_activity_id)."""
    target_id_filter = str(target_activity_id).strip() if target_activity_id else ""
    if target_id_filter:
        matched: Mapping[str, Any] | None = None
        for act in enriched_activities:
            if str(act.get("activity_id") or "") == target_id_filter:
                matched = act
                break
        if matched is None:
            return None
        target_day = _parse_date(matched.get("date_iso"))
        if target_day is None:
            return None
        target_ts = str(matched.get("start_time_local") or matched.get("start_time_utc") or matched.get("date_iso") or "")
        target = matched
    else:
        norm_filter = _normalize_pr_sport(sport_filter) if sport_filter else None
        candidates: list[tuple[dt.date, str, Mapping[str, Any]]] = []
        for act in enriched_activities:
            if not is_training_activity(act):
                continue
            act_sport = _normalize_pr_sport(act.get("activity_type"))
            if norm_filter and act_sport != norm_filter:
                continue
            act_day = _parse_date(act.get("date_iso"))
            if act_day is None:
                continue
            if (today - act_day).days > max_age_days:
                continue
            sort_ts = str(act.get("start_time_local") or act.get("start_time_utc") or act.get("date_iso") or "")
            candidates.append((act_day, sort_ts, act))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        target_day, target_ts, target = candidates[0]
    target_id = str(target.get("activity_id") or "")
    target_sport = _normalize_pr_sport(target.get("activity_type"))

    prior_all: list[tuple[dt.date, Mapping[str, Any]]] = []
    for act in enriched_activities:
        if str(act.get("activity_id") or "") == target_id:
            continue
        if _normalize_pr_sport(act.get("activity_type")) != target_sport:
            continue
        d = _parse_date(act.get("date_iso"))
        if d is None or d > target_day:
            continue
        ts = str(act.get("start_time_local") or act.get("start_time_utc") or act.get("date_iso") or "")
        if d == target_day and ts >= target_ts:
            continue
        prior_all.append((d, act))
    prior_all.sort(key=lambda item: item[0], reverse=True)
    days_since_prev = (target_day - prior_all[0][0]).days if prior_all else None
    prior_90d = [act for d, act in prior_all if (target_day - d).days <= 90]

    if not prior_all or (days_since_prev is not None and days_since_prev > 60):
        experience_stage = "first_in_archive"
    elif len(prior_90d) <= 3:
        experience_stage = "returning"
    else:
        experience_stage = "regular"

    def _mean(vals: list[float]) -> float | None:
        return round(sum(vals) / len(vals), 1) if vals else None

    prev_avg: dict[str, Any] | None = None
    if prior_90d:
        hrs = [v for a in prior_90d if (v := _as_float(a.get("avg_hr"))) is not None]
        paces = [v for a in prior_90d if (v := _as_float(a.get("avg_pace_sec_per_km"))) is not None]
        cads = [v for a in prior_90d if (v := _as_float(a.get("cadence_spm"))) is not None]
        vams = [v for a in prior_90d if (v := _as_float(a.get("vam_m_per_h"))) is not None]
        hrrs = [
            float(h["hrr_2m_bpm"])
            for a in prior_90d
            if isinstance((h := a.get("hrr")), Mapping)
            and not h.get("cooldown_detected")
            and h.get("hrr_2m_bpm") is not None
        ]
        prev_avg = {
            "avg_hr": _mean(hrs),
            "avg_pace_sec_per_km": int(round(sum(paces) / len(paces))) if paces else None,
            "cadence_spm": int(round(sum(cads) / len(cads))) if cads else None,
            "vam_m_per_h": int(round(sum(vams) / len(vams))) if vams else None,
            "hrr_2m_bpm": int(round(sum(hrrs) / len(hrrs))) if hrrs else None,
        }

    easy_pct, hard_pct = _easy_hard_from_zones(target.get("hr_zones"))
    max_hr_used = _as_float((hr_profile or {}).get("max_hr_used"))
    avg_hr_val = _as_float(target.get("avg_hr"))
    pct_max_hr = (
        int(round((avg_hr_val / max_hr_used) * 100.0))
        if (avg_hr_val is not None and max_hr_used is not None and max_hr_used > 0)
        else None
    )

    physiology: dict[str, Any] = {}
    if pmc and pmc.get("ctl") is not None:
        physiology["ctl"] = pmc.get("ctl")
    if vo2_latest and vo2_latest.get("value") is not None:
        physiology["vo2_max"] = vo2_latest.get("value")
        if vo2_latest.get("category"):
            physiology["vo2_category"] = vo2_latest.get("category")
    if daily_status and daily_status.get("status"):
        physiology["daily_status"] = daily_status.get("status")
    if sleep_intel and sleep_intel.get("sleep_debt_7d_min") is not None:
        physiology["sleep_debt_7d_min"] = sleep_intel.get("sleep_debt_7d_min")

    return {
        "activity_id": target_id,
        "date_iso": target_day.isoformat(),
        "sport": target_sport,
        "activity_type": target.get("activity_type"),
        "experience_stage": experience_stage,
        "sessions_90d": len(prior_90d) + 1,
        "days_since_prev": days_since_prev,
        "prev_same_sport_avg": prev_avg,
        "duration_s": (
            target.get("duration_s")
            if target_sport == "strength_training"
            else (target.get("moving_duration_s") or target.get("duration_s"))
        ),
        "distance_m": target.get("distance_m"),
        "avg_pace_sec_per_km": target.get("avg_pace_sec_per_km"),
        "avg_speed_kmh": target.get("avg_speed_kmh"),
        "cadence_spm": target.get("cadence_spm"),
        "stride_length_cm": target.get("stride_length_cm"),
        "elevation_gain_m": target.get("elevation_gain_m"),
        "vam_m_per_h": target.get("vam_m_per_h"),
        "avg_hr": target.get("avg_hr"),
        "max_hr": target.get("max_hr"),
        "pct_max_hr": pct_max_hr,
        "easy_pct": easy_pct,
        "hard_pct": hard_pct,
        "training_load": target.get("training_load"),
        "aerobic_te": target.get("aerobic_te"),
        "anaerobic_te": target.get("anaerobic_te"),
        "effort_tag": target.get("effort_tag"),
        "diff_body_battery": target.get("diff_body_battery"),
        "hrr": target.get("hrr"),
        "physiology": physiology or None,
    }
