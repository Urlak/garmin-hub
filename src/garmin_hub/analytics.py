"""Deterministic baselines, deltas, sleep regularity, and sparse VO2 max selection."""

from __future__ import annotations

import datetime as dt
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


def _parse_date(value: Any) -> dt.date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _numeric_values(rows: Sequence[Mapping[str, Any]], field: str) -> list[float]:
    values: list[float] = []
    for row in rows:
        raw = row.get(field)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            values.append(float(raw))
        except (TypeError, ValueError):
            continue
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
    if raw_ts is None or isinstance(raw_ts, bool):
        return None
    try:
        ts_val = float(raw_ts)
    except (TypeError, ValueError):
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


def compute_baselines(
    daily_rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
) -> dict[str, Any]:
    """Compute deterministic 7d/28d/90d medians, deltas, and 14d sleep regularity."""
    rows_7d = _filter_window(daily_rows, today=today, days=7)
    rows_14d = _filter_window(daily_rows, today=today, days=14)
    rows_28d = _filter_window(daily_rows, today=today, days=28)
    rows_90d = _filter_window(daily_rows, today=today, days=90)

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
