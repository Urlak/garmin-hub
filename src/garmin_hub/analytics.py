"""Deterministic baselines, deltas, sleep regularity, VO2 max/weight selectors, and proxy metrics."""

from __future__ import annotations

import datetime as dt
import json
import math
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
        load = _as_float(act.get("training_load"))
        if day is not None and load is not None and load > 0:
            totals[day] = totals.get(day, 0.0) + load
    return totals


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
    if not available:
        return {"score": None, "label": "No data", "is_estimate": True, "factors": []}

    total_weight = sum(weight for _, weight, _ in available)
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
        return {"score": None, "label": "No data", "is_estimate": True, "factors": []}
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


def _humanize_training_effect(raw_label: Any) -> str | None:
    if not isinstance(raw_label, str):
        return None
    cleaned = raw_label.strip().upper()
    if not cleaned or cleaned in ("UNKNOWN", "NONE", "NULL"):
        return None
    if cleaned in TRAINING_EFFECT_LABELS:
        return TRAINING_EFFECT_LABELS[cleaned]
    return cleaned.replace("_", " ").capitalize()


def _extract_hr_zones(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_secs: list[tuple[int, float]] = []
    for zone in range(1, 6):
        val = _as_float(raw.get(f"hrTimeInZone_{zone}"))
        if val is not None and val > 0:
            raw_secs.append((zone, val))
    total = sum(sec for _, sec in raw_secs)
    if total <= 0:
        return []
    zones: list[dict[str, Any]] = []
    for zone, sec in raw_secs:
        pct = max(1, int(round((sec / total) * 100.0)))
        zones.append({"zone": zone, "label": f"Z{zone}", "seconds": int(round(sec)), "pct": pct})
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


def enrich_activity(row: Mapping[str, Any]) -> dict[str, Any]:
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

    avg_speed_mps = _as_float(raw.get("averageSpeed"))
    if avg_speed_mps is None and distance_m is not None:
        denom = moving_duration_s if (moving_duration_s and moving_duration_s > 0) else duration_s
        if denom and denom > 0:
            avg_speed_mps = distance_m / denom

    avg_speed_kmh = round(avg_speed_mps * 3.6, 1) if (avg_speed_mps is not None and avg_speed_mps > 0) else None
    avg_pace_sec_per_km = (
        int(round(1000.0 / avg_speed_mps)) if (avg_speed_mps is not None and avg_speed_mps > 0.2) else None
    )

    hr_zones = _extract_hr_zones(raw)
    training_effect_label = _humanize_training_effect(raw.get("trainingEffectLabel"))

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
    }
