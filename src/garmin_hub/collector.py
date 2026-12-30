"""Rolling-window collector and chunked backfill from Garmin Personal API into SQLite."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from garmin_personal_api.errors import HttpError

from garmin_hub.analytics import compute_nocturnal_hr_metrics, is_training_activity
from garmin_hub.db import (
    USER_TZ_OFFSET_KEY,
    get_user_tz_offset_minutes,
    set_sync_state,
    upsert_activity,
    upsert_activity_detail,
    upsert_daily_metric,
    upsert_raw_snapshot,
    upsert_vo2_max,
    user_today,
)

MAX_ACTIVITY_DETAIL_FETCHES_PER_RUN = 10
ACTIVITY_DETAIL_LOOKBACK_DAYS = 90


@dataclass
class SyncStats:
    start_date: str
    end_date: str
    daily_rows: int = 0
    vo2_rows: int = 0
    activity_rows: int = 0
    detail_rows: int = 0
    raw_rows: int = 0
    warnings: list[str] = field(default_factory=list)


def _utc_now(now: dt.datetime | None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.UTC)
    return now if now.tzinfo is not None else now.replace(tzinfo=dt.UTC)


def _to_iso_z(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


_TZ_PAIR_KEYS = (
    ("startTimestampLocal", "startTimestampGMT"),
    ("endTimestampLocal", "endTimestampGMT"),
    ("sleepStartTimestampLocal", "sleepStartTimestampGMT"),
    ("sleepEndTimestampLocal", "sleepEndTimestampGMT"),
    ("startTimeLocal", "startTimeGMT"),
)


def _parse_naive_iso_dt(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1]
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=None) if parsed.tzinfo is not None else parsed


def _extract_tz_offset_minutes_from_pair(local_val: Any, gmt_val: Any) -> int | None:
    if (
        isinstance(local_val, (int, float))
        and not isinstance(local_val, bool)
        and isinstance(gmt_val, (int, float))
        and not isinstance(gmt_val, bool)
    ):
        diff = float(local_val) - float(gmt_val)
        minutes = round(diff / 60000.0) if abs(float(local_val)) > 1e11 else round(diff / 60.0)
    elif isinstance(local_val, str) and isinstance(gmt_val, str):
        loc_dt = _parse_naive_iso_dt(local_val)
        gmt_dt = _parse_naive_iso_dt(gmt_val)
        if loc_dt is None or gmt_dt is None:
            return None
        minutes = round((loc_dt - gmt_dt).total_seconds() / 60.0)
    else:
        return None
    if not (-720 <= minutes <= 840) or minutes % 15 != 0:
        return None
    return int(minutes)


def _extract_tz_offset_from_item(item: Mapping[str, Any]) -> int | None:
    for local_key, gmt_key in _TZ_PAIR_KEYS:
        offset = _extract_tz_offset_minutes_from_pair(item.get(local_key), item.get(gmt_key))
        if offset is not None:
            return offset
    return None


def _is_valid_iso_date(day: Any) -> bool:
    if not isinstance(day, str) or len(day) != 10:
        return False
    try:
        dt.date.fromisoformat(day)
    except ValueError:
        return False
    return True


def detect_user_tz_offset_from_raw(conn: sqlite3.Connection) -> int | None:
    """Derive the most recent user UTC offset (minutes) from stored Garmin raw_snapshots."""
    rows = conn.execute(
        """
        SELECT endpoint, date_iso, payload_json
        FROM raw_snapshots
        WHERE endpoint IN ('daily_heart_rate', 'daily_body_battery', 'daily_sleep_summaries', 'search_activities')
        ORDER BY fetched_at ASC
        """
    ).fetchall()
    latest: tuple[str, int, int] | None = None
    priority_map = {
        "daily_heart_rate": 4,
        "daily_body_battery": 3,
        "daily_sleep_summaries": 2,
        "search_activities": 1,
    }
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        endpoint = str(row["endpoint"])
        priority = priority_map[endpoint]
        if endpoint == "daily_heart_rate":
            items = [payload] if isinstance(payload, Mapping) else _extract_list(payload, "data")
            fallback_day = str(row["date_iso"])[:10]
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                day = item.get("calendarDate") or fallback_day
                offset = _extract_tz_offset_from_item(item)
                if _is_valid_iso_date(day) and offset is not None:
                    cand = (str(day), priority, offset)
                    if latest is None or (cand[0], cand[1]) >= (latest[0], latest[1]):
                        latest = cand
        elif endpoint == "daily_body_battery":
            for item in _extract_list(payload, "data"):
                day = item.get("date") or item.get("calendarDate")
                offset = _extract_tz_offset_from_item(item)
                if _is_valid_iso_date(day) and offset is not None:
                    cand = (str(day), priority, offset)
                    if latest is None or (cand[0], cand[1]) >= (latest[0], latest[1]):
                        latest = cand
        elif endpoint == "daily_sleep_summaries":
            for item in _extract_list(payload, "data"):
                day = item.get("calendarDate")
                offset = _extract_tz_offset_from_item(item)
                if _is_valid_iso_date(day) and offset is not None:
                    cand = (str(day), priority, offset)
                    if latest is None or (cand[0], cand[1]) >= (latest[0], latest[1]):
                        latest = cand
        elif endpoint == "search_activities":
            for item in _extract_list(payload, "activities", "data"):
                day = _extract_activity_date(item)
                offset = _extract_tz_offset_from_item(item)
                if _is_valid_iso_date(day) and offset is not None:
                    cand = (str(day), priority, offset)
                    if latest is None or (cand[0], cand[1]) >= (latest[0], latest[1]):
                        latest = cand
    return latest[2] if latest is not None else None


def _extract_list(payload: Any, *wrapper_keys: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in wrapper_keys:
            nested = payload.get(key)
            if isinstance(nested, list):
                return [item for item in nested if isinstance(item, dict)]
    return []


def _nested_get(mapping: Mapping[str, Any], *keys: str) -> Any:
    current: Any = mapping
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _first_not_none(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extract_body_battery_levels(item: Mapping[str, Any]) -> tuple[int | None, int | None, int | None]:
    raw_array = item.get("bodyBatteryValuesArray")
    levels: list[int] = []
    if isinstance(raw_array, list):
        for entry in raw_array:
            val: Any = None
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                val = entry[1]
            elif isinstance(entry, Mapping):
                val = entry.get("value", entry.get("bodyBatteryLevel"))
            level = _as_int(val)
            if level is not None:
                levels.append(level)
    if not levels:
        return None, None, None
    return max(levels), min(levels), levels[-1]


def _extract_activity_date(item: Mapping[str, Any]) -> str | None:
    for key in ("startTimeLocal", "startTimeGMT"):
        raw = item.get(key)
        if isinstance(raw, str) and len(raw) >= 10:
            candidate = raw[:10]
            if candidate[4] == "-" and candidate[7] == "-":
                return candidate
    return None


def _extract_vo2_value(block: Mapping[str, Any]) -> float | None:
    for key in ("vo2MaxPreciseValue", "vo2MaxValue"):
        val = _as_float(block.get(key))
        if val is not None:
            return val
    return None


def _extract_weight_entries(payload: Any) -> list[tuple[str, float]]:
    """Extract (YYYY-MM-DD, weight_kg) pairs from Garmin weight measurements payloads."""
    raw_entries: list[Mapping[str, Any]] = []
    if isinstance(payload, Mapping):
        summaries = payload.get("dailyWeightSummaries")
        if isinstance(summaries, list):
            raw_entries.extend(item for item in summaries if isinstance(item, Mapping))
        prev = payload.get("previousDateWeight")
        if isinstance(prev, Mapping):
            raw_entries.append(prev)
    elif isinstance(payload, list):
        raw_entries.extend(item for item in payload if isinstance(item, Mapping))

    parsed: list[tuple[str, float]] = []
    for entry in raw_entries:
        raw_date = _first_not_none(entry.get("summaryDate"), entry.get("calendarDate"))
        if not isinstance(raw_date, str) or len(raw_date) < 10:
            continue
        day = raw_date[:10]
        if day[4] != "-" or day[7] != "-":
            continue
        raw_weight = _as_float(
            _first_not_none(
                _nested_get(entry, "latestWeight", "weight"),
                entry.get("minWeight"),
                entry.get("maxWeight"),
                entry.get("weight"),
            )
        )
        if raw_weight is None or raw_weight <= 0:
            continue
        weight_kg = round(raw_weight / 1000.0, 2) if raw_weight > 500.0 else round(raw_weight, 2)
        parsed.append((day, weight_kg))
    return parsed


def _proportion_to_pct(value: Any) -> float | None:
    parsed = _as_float(value)
    if parsed is None:
        return None
    pct = parsed * 100.0 if parsed <= 1.0 else parsed
    return round(pct, 1)


def _extract_weight_goal_kg(payload: Any) -> float | None:
    """Extract target weight in kg from Garmin effective weight goal payload (grams > 500 -> kg)."""
    candidates: list[Mapping[str, Any]] = []
    if isinstance(payload, list):
        candidates = [item for item in payload if isinstance(item, Mapping)]
    elif isinstance(payload, Mapping):
        for key in ("goals", "userGoals", "weightGoals", "data"):
            nested = payload.get(key)
            if isinstance(nested, list):
                candidates = [item for item in nested if isinstance(item, Mapping)]
                break
        if not candidates:
            candidates = [payload]

    for entry in reversed(candidates):
        raw = _as_float(
            _first_not_none(
                entry.get("userGoalValue"),
                entry.get("goalValue"),
                entry.get("targetWeight"),
                entry.get("value"),
            )
        )
        if raw is not None and raw > 0:
            return round(raw / 1000.0, 2) if raw > 500.0 else round(raw, 2)
    return None


_SLEEP_NEED_FACTOR_MAP = (
    ("baseline", "baseline_min"),
    ("feedback", "feedback"),
    ("hrvAdjustment", "hrv_adjustment"),
    ("sleepHistoryAdjustment", "sleep_history_adjustment"),
    ("trainingFeedback", "training_feedback"),
    ("napAdjustment", "nap_adjustment"),
)

_SLEEP_SCORE_QUALIFIER_MAP = (
    ("deepPercentage", "deep"),
    ("remPercentage", "rem"),
    ("lightPercentage", "light"),
    ("stress", "stress"),
    ("restlessness", "restlessness"),
    ("awakeCount", "awake_count"),
    ("totalDuration", "duration"),
)


def _compact_json(obj: Any) -> str | None:
    if not obj:
        return None
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _parse_sleep_need_factors(item: Mapping[str, Any]) -> str | None:
    raw_need = item.get("sleepNeed")
    if not isinstance(raw_need, Mapping):
        return None
    out: dict[str, Any] = {}
    for src_key, dst_key in _SLEEP_NEED_FACTOR_MAP:
        val = raw_need.get(src_key)
        if dst_key == "baseline_min":
            parsed = _as_int(val)
            if parsed is not None:
                out[dst_key] = parsed
        elif isinstance(val, str) and val.strip():
            out[dst_key] = val.strip().upper()
    return _compact_json(out)


def _parse_sleep_score_qualifiers(item: Mapping[str, Any]) -> str | None:
    scores = item.get("sleepScores")
    if not isinstance(scores, Mapping):
        return None
    out: dict[str, str] = {}
    for src_key, dst_key in _SLEEP_SCORE_QUALIFIER_MAP:
        block = scores.get(src_key)
        if not isinstance(block, Mapping):
            continue
        qual = block.get("qualifierKey")
        if isinstance(qual, str) and qual.strip():
            out[dst_key] = qual.strip().upper()
    return _compact_json(out)


def _parse_body_battery_events(item: Mapping[str, Any]) -> str | None:
    raw_events = item.get("bodyBatteryActivityEvent")
    if not isinstance(raw_events, list):
        raw_events = _nested_get(item, "bodyBattery", "activityEvents")
    if not isinstance(raw_events, list):
        return None
    events: list[dict[str, Any]] = []
    for ev in raw_events:
        if not isinstance(ev, Mapping):
            continue
        ev_type = ev.get("eventType")
        impact = _as_int(ev.get("bodyBatteryImpact"))
        dur_ms = _as_float(_first_not_none(ev.get("durationInMilliseconds"), ev.get("durationInMillis")))
        feedback = ev.get("shortFeedback")
        if not isinstance(ev_type, str) or not ev_type.strip():
            continue
        entry: dict[str, Any] = {"type": ev_type.strip().upper()}
        if impact is not None:
            entry["impact"] = impact
        if dur_ms is not None and dur_ms >= 0:
            entry["duration_min"] = int(round(dur_ms / 60000.0))
        if isinstance(feedback, str) and feedback.strip():
            entry["feedback"] = feedback.strip().upper()
        events.append(entry)
    return _compact_json(events)


def _parse_wear_hours(item: Mapping[str, Any]) -> float | None:
    raw_ms = _as_float(_nested_get(item, "wellnessChronology", "totalDurationInMillis"))
    if raw_ms is None or raw_ms <= 0:
        return None
    hours = max(0.0, min(24.0, raw_ms / 3_600_000.0))
    return round(hours, 2)


def _parse_sleep_summary_fields(item: Mapping[str, Any]) -> dict[str, Any]:
    sleep_score = _as_int(_nested_get(item, "sleepScores", "overall", "value"))
    if sleep_score is None:
        sleep_score = _as_int(_nested_get(item, "sleepScores", "overallScore"))
    disruption = item.get("breathingDisruptionSeverity")
    return {
        "sleep_seconds": _as_int(item.get("sleepTimeSeconds")),
        "deep_sleep_seconds": _as_int(item.get("deepSleepSeconds")),
        "light_sleep_seconds": _as_int(item.get("lightSleepSeconds")),
        "rem_sleep_seconds": _as_int(item.get("remSleepSeconds")),
        "awake_sleep_seconds": _as_int(item.get("awakeSleepSeconds")),
        "sleep_score": sleep_score,
        "sleep_start_ts": _as_int(item.get("sleepStartTimestampLocal")),
        "sleep_end_ts": _as_int(item.get("sleepEndTimestampLocal")),
        "spo2_avg": _as_float(item.get("averageSpO2Value")),
        "spo2_min": _as_int(item.get("lowestSpO2Value")),
        "respiration_avg": _as_float(item.get("averageRespirationValue")),
        "sleep_need_min": _as_int(_nested_get(item, "sleepNeed", "actual")),
        "next_sleep_need_min": _as_int(_nested_get(item, "nextSleepNeed", "actual")),
        "sleep_avg_hr": _as_float(item.get("avgHeartRate")),
        "sleep_avg_stress": _as_float(item.get("avgSleepStress")),
        "sleep_awake_count": _as_int(item.get("awakeCount")),
        "sleep_nap_seconds": _as_int(item.get("napTimeSeconds")),
        "breathing_disruption": disruption.strip() if isinstance(disruption, str) and disruption.strip() else None,
        "sleep_need_factors_json": _parse_sleep_need_factors(item),
        "sleep_score_qualifiers_json": _parse_sleep_score_qualifiers(item),
    }


def _parse_hrv_summary_fields(item: Mapping[str, Any]) -> dict[str, Any]:
    last_night = _as_float(item.get("lastNightAvg"))
    if last_night is None:
        last_night = _as_float(item.get("lastNight"))
    status = item.get("status")
    return {
        "hrv_last_night": last_night,
        "hrv_weekly_avg": _as_float(item.get("weeklyAvg")),
        "hrv_status": status if isinstance(status, str) else None,
        "hrv_baseline_low": _as_float(_nested_get(item, "baseline", "balancedLow")),
        "hrv_baseline_upper": _as_float(_nested_get(item, "baseline", "balancedUpper")),
        "hrv_5min_high": _as_float(item.get("lastNight5MinHigh")),
    }


def _parse_daily_summary_fields(item: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a Garmin Personal API daily summary object (nested or flat fallback)."""
    return {
        "steps": _as_int(
            _first_not_none(
                _nested_get(item, "movement", "steps", "value"),
                _nested_get(item, "movement", "steps"),
                item.get("totalSteps"),
            )
        ),
        "step_goal": _as_int(
            _first_not_none(
                _nested_get(item, "movement", "steps", "goal"),
                item.get("dailyStepGoal"),
            )
        ),
        "distance_m": _as_float(
            _first_not_none(
                _nested_get(item, "movement", "steps", "distanceInMeters"),
                item.get("totalDistanceMeters"),
            )
        ),
        "active_kcal": _as_float(
            _first_not_none(_nested_get(item, "calories", "burnedActive"), item.get("activeKilocalories"))
        ),
        "total_kcal": _as_float(_nested_get(item, "calories", "burnedTotal")),
        "resting_kcal": _as_float(_nested_get(item, "calories", "burnedResting")),
        "wear_hours": _parse_wear_hours(item),
        "resting_hr": _as_int(
            _first_not_none(_nested_get(item, "heartRate", "restingValue"), item.get("restingHeartRate"))
        ),
        "min_hr": _as_int(
            _first_not_none(_nested_get(item, "heartRate", "minValue"), item.get("minHeartRate"))
        ),
        "max_hr": _as_int(
            _first_not_none(_nested_get(item, "heartRate", "maxValue"), item.get("maxHeartRate"))
        ),
        "stress_avg": _as_int(
            _first_not_none(_nested_get(item, "stress", "avgLevel"), item.get("averageStressLevel"))
        ),
        "stress_rest_pct": _proportion_to_pct(_nested_get(item, "stress", "restProportion")),
        "stress_high_pct": _proportion_to_pct(_nested_get(item, "stress", "highStressProportion")),
        "body_battery_high": _as_int(
            _first_not_none(_nested_get(item, "bodyBattery", "maxValue"), item.get("bodyBatteryHighestValue"))
        ),
        "body_battery_low": _as_int(
            _first_not_none(_nested_get(item, "bodyBattery", "minValue"), item.get("bodyBatteryLowestValue"))
        ),
        "body_battery_latest": _as_int(
            _first_not_none(_nested_get(item, "bodyBattery", "latestValue"), item.get("bodyBatteryMostRecentValue"))
        ),
        "body_battery_charged": _as_int(_nested_get(item, "bodyBattery", "chargedValue")),
        "body_battery_drained": _as_int(_nested_get(item, "bodyBattery", "drainedValue")),
        "spo2_avg": _as_float(_nested_get(item, "pulseOx", "avgValue")),
        "spo2_min": _as_int(_nested_get(item, "pulseOx", "minValue")),
        "respiration_avg": _as_float(_nested_get(item, "respiration", "avgValue")),
        "floors_ascended": _as_float(
            _first_not_none(
                _nested_get(item, "movement", "floorsAscended", "value"),
                _nested_get(item, "movement", "floorsAscended"),
            )
        ),
        "floors_descended": _as_float(
            _first_not_none(
                _nested_get(item, "movement", "floorsDescended", "value"),
                _nested_get(item, "movement", "floorsDescended"),
            )
        ),
        "floors_goal": _as_int(_nested_get(item, "movement", "floorsAscended", "goal")),
        "intensity_moderate_min": _as_int(_nested_get(item, "intensityMinutes", "moderate")),
        "intensity_vigorous_min": _as_int(_nested_get(item, "intensityMinutes", "vigorous")),
        "intensity_goal_min": _as_int(_nested_get(item, "intensityMinutes", "goal")),
        "bb_events_json": _parse_body_battery_events(item),
    }


def reparse_daily_summaries_from_raw(conn: sqlite3.Connection) -> int:
    """Re-apply daily summary normalization over stored raw_snapshots without calling Garmin API."""
    rows = conn.execute(
        "SELECT fetched_at, payload_json FROM raw_snapshots WHERE endpoint = 'daily_summaries' ORDER BY fetched_at ASC"
    ).fetchall()
    updated = 0
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        for item in _extract_list(payload, "data"):
            day = item.get("calendarDate")
            if not isinstance(day, str):
                continue
            upsert_daily_metric(conn, day, _parse_daily_summary_fields(item), row["fetched_at"])
            updated += 1
    conn.commit()
    return updated


def _hr_metrics_for_day(
    conn: sqlite3.Connection,
    day: str,
    hr_payload: Mapping[str, Any],
    *,
    fallback_tz_offset: int | None = None,
) -> dict[str, Any]:
    sleep_row = conn.execute(
        "SELECT sleep_start_ts, sleep_end_ts FROM daily_metrics WHERE date_iso = ?",
        (day,),
    ).fetchone()
    if sleep_row is None or sleep_row["sleep_start_ts"] is None or sleep_row["sleep_end_ts"] is None:
        return {"hr_dip_pct": None, "hr_nadir_ts": None, "hr_nadir_offset_pct": None}
    tz_offset = _extract_tz_offset_from_item(hr_payload)
    if tz_offset is None:
        tz_offset = fallback_tz_offset if fallback_tz_offset is not None else get_user_tz_offset_minutes(conn)
    return compute_nocturnal_hr_metrics(
        hr_payload.get("heartRateValues"),
        sleep_row["sleep_start_ts"],
        sleep_row["sleep_end_ts"],
        tz_offset_minutes=tz_offset,
        sleep_timestamps_are_local=True,
    )


def reparse_all_from_raw(conn: sqlite3.Connection) -> dict[str, int]:
    """Re-apply daily, body battery, sleep, HRV, and intraday HR normalization over stored raw_snapshots offline."""
    counts = {
        "daily_summaries": 0,
        "daily_body_battery": 0,
        "daily_sleep_summaries": 0,
        "daily_hrv_summaries": 0,
        "daily_heart_rate": 0,
    }
    rows = conn.execute(
        """
        SELECT endpoint, date_iso, fetched_at, payload_json
        FROM raw_snapshots
        WHERE endpoint IN ('daily_summaries', 'daily_body_battery', 'daily_sleep_summaries', 'daily_hrv_summaries', 'daily_heart_rate')
        ORDER BY
            CASE endpoint
                WHEN 'daily_summaries' THEN 1
                WHEN 'daily_body_battery' THEN 2
                WHEN 'daily_sleep_summaries' THEN 3
                WHEN 'daily_hrv_summaries' THEN 4
                WHEN 'daily_heart_rate' THEN 5
                ELSE 6
            END ASC,
            fetched_at ASC
        """
    ).fetchall()
    hr_items: list[tuple[str, str, Mapping[str, Any]]] = []
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        endpoint = str(row["endpoint"])
        fetched_at = str(row["fetched_at"])
        if endpoint == "daily_summaries":
            for item in _extract_list(payload, "data"):
                day = item.get("calendarDate")
                if not isinstance(day, str):
                    continue
                upsert_daily_metric(conn, day, _parse_daily_summary_fields(item), fetched_at)
                counts["daily_summaries"] += 1
        elif endpoint == "daily_body_battery":
            for item in _extract_list(payload, "data"):
                day = item.get("date") or item.get("calendarDate")
                if not isinstance(day, str):
                    continue
                bb_high, bb_low, bb_latest = _extract_body_battery_levels(item)
                upsert_daily_metric(
                    conn,
                    day,
                    {
                        "body_battery_high": bb_high,
                        "body_battery_low": bb_low,
                        "body_battery_latest": bb_latest,
                        "body_battery_charged": _as_int(item.get("charged")),
                        "body_battery_drained": _as_int(item.get("drained")),
                        "bb_events_json": _parse_body_battery_events(item),
                    },
                    fetched_at,
                )
                counts["daily_body_battery"] += 1
        elif endpoint == "daily_sleep_summaries":
            for item in _extract_list(payload, "data"):
                day = item.get("calendarDate")
                if not isinstance(day, str):
                    continue
                upsert_daily_metric(conn, day, _parse_sleep_summary_fields(item), fetched_at)
                counts["daily_sleep_summaries"] += 1
        elif endpoint == "daily_hrv_summaries":
            for item in _extract_list(payload, "hrvSummaries", "data"):
                day = item.get("calendarDate")
                if not isinstance(day, str):
                    continue
                upsert_daily_metric(conn, day, _parse_hrv_summary_fields(item), fetched_at)
                counts["daily_hrv_summaries"] += 1
        elif endpoint == "daily_heart_rate" and isinstance(payload, Mapping):
            day = str(payload.get("calendarDate") or row["date_iso"])[:10]
            if _is_valid_iso_date(day):
                hr_items.append((day, fetched_at, payload))
    detected_tz = detect_user_tz_offset_from_raw(conn)
    if detected_tz is not None:
        set_sync_state(conn, USER_TZ_OFFSET_KEY, str(detected_tz), _to_iso_z(_utc_now(None)))
    for day, fetched_at, hr_payload in hr_items:
        nocturnal = _hr_metrics_for_day(conn, day, hr_payload, fallback_tz_offset=detected_tz)
        upsert_daily_metric(
            conn,
            day,
            {
                "resting_hr": _as_int(hr_payload.get("restingHeartRate")),
                "min_hr": _as_int(hr_payload.get("minHeartRate")),
                "max_hr": _as_int(hr_payload.get("maxHeartRate")),
                **nocturnal,
            },
            fetched_at,
        )
        counts["daily_heart_rate"] += 1
    conn.commit()
    return counts


def sync_missing_activity_details(
    conn: sqlite3.Connection,
    client: Any,
    *,
    today: dt.date,
    fetched_at: str,
    max_fetches: int = MAX_ACTIVITY_DETAIL_FETCHES_PER_RUN,
    lookback_days: int = ACTIVITY_DETAIL_LOOKBACK_DAYS,
    sleep_fn: Callable[[float], None] = time.sleep,
    pace_s: float = 0.35,
) -> tuple[int, list[str]]:
    """Drip-feed get_activity details for recent training workouts missing cached detail_json."""
    get_activity_fn = getattr(client, "get_activity", None)
    if not callable(get_activity_fn) or max_fetches <= 0:
        return 0, []

    since_iso = (today - dt.timedelta(days=max(lookback_days, 1) - 1)).isoformat()
    rows = conn.execute(
        """
        SELECT a.activity_id, a.date_iso, a.activity_type, a.training_load,
               a.elevation_gain_m, a.max_hr
        FROM activities a
        LEFT JOIN activity_details d ON d.activity_id = a.activity_id
        WHERE a.date_iso >= ? AND d.detail_json IS NULL
        ORDER BY COALESCE(a.start_time_utc, a.start_time_local, a.date_iso) DESC
        """,
        (since_iso,),
    ).fetchall()

    candidates = [str(r["activity_id"]) for r in rows if is_training_activity(dict(r))][:max_fetches]
    if not candidates:
        return 0, []

    fetched = 0
    warnings: list[str] = []
    for idx, aid in enumerate(candidates):
        if idx > 0 and pace_s > 0:
            sleep_fn(pace_s)
        try:
            payload = get_activity_fn(aid)
        except HttpError as exc:
            if exc.status_code == 429:
                warnings.append("activity_details: stopped early on HTTP 429")
                break
            warnings.append(f"activity_details({aid}): HTTP {exc.status_code}")
            continue
        except Exception as exc:
            warnings.append(f"activity_details({aid}): {type(exc).__name__}")
            continue
        if isinstance(payload, Mapping):
            upsert_activity_detail(conn, aid, payload, fetched_at)
            fetched += 1
    return fetched, warnings


def sync_window(
    conn: sqlite3.Connection,
    client: Any,
    start_date: dt.date,
    end_date: dt.date,
    *,
    vo2_lookback_days: int = 30,
    max_detail_fetches: int = MAX_ACTIVITY_DETAIL_FETCHES_PER_RUN,
    detail_pace_s: float = 0.35,
    now: dt.datetime | None = None,
) -> SyncStats:
    """Sync a closed [start_date, end_date] date window into SQLite."""
    if start_date > end_date:
        raise ValueError(f"start_date ({start_date}) must be <= end_date ({end_date})")

    current_dt = _utc_now(now)
    fetched_at = _to_iso_z(current_dt)
    start_iso = start_date.isoformat()
    end_iso = end_date.isoformat()
    range_key = f"{start_iso}..{end_iso}"
    vo2_start_iso = (end_date - dt.timedelta(days=max(vo2_lookback_days, 1) - 1)).isoformat()
    vo2_range_key = f"{vo2_start_iso}..{end_iso}"

    stats = SyncStats(start_date=start_iso, end_date=end_iso)
    set_sync_state(conn, "last_attempt_at", fetched_at, fetched_at)
    conn.commit()

    daily_touched: set[str] = set()
    vo2_touched: set[str] = set()
    core_ok = 0
    core_errors: list[str] = []
    latest_tz: tuple[str, int, int] | None = None

    def _record_tz(day: str | None, priority: int, item: Mapping[str, Any]) -> None:
        nonlocal latest_tz
        if not _is_valid_iso_date(day):
            return
        offset = _extract_tz_offset_from_item(item)
        if offset is None:
            return
        assert day is not None
        if latest_tz is None or (day, priority) >= (latest_tz[0], latest_tz[1]):
            latest_tz = (day, priority, offset)

    def _run_endpoint(
        endpoint: str,
        raw_key: str,
        fn: Callable[[], Any],
        *,
        is_core: bool = False,
    ) -> Any | None:
        nonlocal core_ok
        try:
            payload = fn()
        except HttpError as exc:
            if exc.status_code == 401:
                raise
            msg = f"{endpoint}: HTTP {exc.status_code}"
            stats.warnings.append(msg)
            if is_core:
                core_errors.append(msg)
            return None
        except Exception as exc:  # noqa: BLE001 — isolate non-fatal endpoint failures
            msg = f"{endpoint}: {type(exc).__name__}: {exc}"
            stats.warnings.append(msg)
            if is_core:
                core_errors.append(msg)
            return None

        if is_core:
            core_ok += 1
        if payload is not None:
            upsert_raw_snapshot(conn, endpoint, raw_key, payload, fetched_at)
            stats.raw_rows += 1
        return payload

    try:
        summaries_payload = _run_endpoint(
            "daily_summaries",
            range_key,
            lambda: client.get_daily_summaries(start_iso, end_iso),
            is_core=True,
        )
        for item in _extract_list(summaries_payload, "data"):
            day = item.get("calendarDate")
            if not isinstance(day, str):
                continue
            upsert_daily_metric(conn, day, _parse_daily_summary_fields(item), fetched_at)
            daily_touched.add(day)

        steps_payload = _run_endpoint(
            "daily_steps",
            range_key,
            lambda: client.get_daily_steps(start_iso, end_iso),
            is_core=True,
        )
        for item in _extract_list(steps_payload, "data"):
            day = item.get("calendarDate")
            if not isinstance(day, str):
                continue
            upsert_daily_metric(
                conn,
                day,
                {
                    "steps": _as_int(item.get("totalSteps")),
                    "step_goal": _as_int(item.get("stepGoal")),
                    "distance_m": _as_float(item.get("totalDistance")),
                },
                fetched_at,
            )
            daily_touched.add(day)

        bb_payload = _run_endpoint(
            "daily_body_battery",
            range_key,
            lambda: client.get_daily_body_battery(start_iso, end_iso),
            is_core=True,
        )
        for item in _extract_list(bb_payload, "data"):
            day = item.get("date") or item.get("calendarDate")
            if not isinstance(day, str):
                continue
            _record_tz(day, 3, item)
            bb_high, bb_low, bb_latest = _extract_body_battery_levels(item)
            upsert_daily_metric(
                conn,
                day,
                {
                    "body_battery_high": bb_high,
                    "body_battery_low": bb_low,
                    "body_battery_latest": bb_latest,
                    "body_battery_charged": _as_int(item.get("charged")),
                    "body_battery_drained": _as_int(item.get("drained")),
                    "bb_events_json": _parse_body_battery_events(item),
                },
                fetched_at,
            )
            daily_touched.add(day)

        sleep_payload = _run_endpoint(
            "daily_sleep_summaries",
            range_key,
            lambda: client.get_daily_sleep_summaries(start_iso, end_iso),
            is_core=True,
        )
        for item in _extract_list(sleep_payload, "data"):
            day = item.get("calendarDate")
            if not isinstance(day, str):
                continue
            _record_tz(day, 2, item)
            upsert_daily_metric(conn, day, _parse_sleep_summary_fields(item), fetched_at)
            daily_touched.add(day)

        hrv_payload = _run_endpoint(
            "daily_hrv_summaries",
            range_key,
            lambda: client.get_daily_hrv_summaries(start_iso, end_iso),
            is_core=True,
        )
        for item in _extract_list(hrv_payload, "hrvSummaries", "data"):
            day = item.get("calendarDate")
            if not isinstance(day, str):
                continue
            upsert_daily_metric(conn, day, _parse_hrv_summary_fields(item), fetched_at)
            daily_touched.add(day)

        if core_ok == 0 and core_errors:
            raise RuntimeError(f"All core Garmin endpoints failed: {'; '.join(core_errors)}")

        # Fetch intraday HR for end_date, any day missing resting_hr, or days missing raw HR snapshot (for HR Dip %).
        window_days = [
            (start_date + dt.timedelta(days=offset)).isoformat()
            for offset in range((end_date - start_date).days + 1)
        ]
        existing_rhr = {
            str(row["date_iso"]): row["resting_hr"]
            for row in conn.execute(
                "SELECT date_iso, resting_hr FROM daily_metrics WHERE date_iso BETWEEN ? AND ?",
                (start_iso, end_iso),
            ).fetchall()
        }
        existing_raw_hr = {
            str(row["date_iso"])
            for row in conn.execute(
                "SELECT date_iso FROM raw_snapshots WHERE endpoint = 'daily_heart_rate' AND date_iso BETWEEN ? AND ?",
                (start_iso, end_iso),
            ).fetchall()
        }
        hr_days_to_fetch = [
            day
            for day in window_days
            if day == end_iso or existing_rhr.get(day) is None or day not in existing_raw_hr
        ]
        for day in hr_days_to_fetch:
            hr_payload = _run_endpoint(
                "daily_heart_rate",
                day,
                lambda d=day: client.get_daily_heart_rate(d),
            )
            if isinstance(hr_payload, Mapping):
                _record_tz(str(hr_payload.get("calendarDate") or day), 4, hr_payload)
                nocturnal = _hr_metrics_for_day(
                    conn,
                    day,
                    hr_payload,
                    fallback_tz_offset=latest_tz[2] if latest_tz is not None else None,
                )
                upsert_daily_metric(
                    conn,
                    day,
                    {
                        "resting_hr": _as_int(hr_payload.get("restingHeartRate")),
                        "min_hr": _as_int(hr_payload.get("minHeartRate")),
                        "max_hr": _as_int(hr_payload.get("maxHeartRate")),
                        **nocturnal,
                    },
                    fetched_at,
                )
                daily_touched.add(day)

        vo2_payload = _run_endpoint(
            "daily_vo2_max",
            vo2_range_key,
            lambda: client.get_daily_vo2_max(vo2_start_iso, end_iso),
        )
        for item in _extract_list(vo2_payload, "data"):
            for sport_key, col_name in (
                ("generic", "vo2_max_generic"),
                ("cycling", "vo2_max_cycling"),
                ("running", "vo2_max_running"),
            ):
                block = item.get(sport_key)
                if not isinstance(block, Mapping):
                    continue
                day = block.get("calendarDate")
                vo2_val = _extract_vo2_value(block)
                if isinstance(day, str) and vo2_val is not None:
                    upsert_vo2_max(
                        conn,
                        day,
                        {col_name: vo2_val},
                        source_endpoint="daily_vo2_max",
                        updated_at=fetched_at,
                    )
                    vo2_touched.add(day)

        fitness_payload = _run_endpoint(
            "fitness_age",
            end_iso,
            lambda: client.get_fitness_age(end_iso),
        )
        if isinstance(fitness_payload, Mapping):
            fitness_age = _as_float(fitness_payload.get("fitnessAge"))
            achievable = _as_float(fitness_payload.get("achievableFitnessAge"))
            last_updated = fitness_payload.get("lastUpdated")
            fitness_day = (
                last_updated[:10]
                if isinstance(last_updated, str) and len(last_updated) >= 10 and last_updated[4] == "-"
                else end_iso
            )
            if fitness_age is not None or achievable is not None:
                upsert_vo2_max(
                    conn,
                    fitness_day,
                    {
                        "fitness_age": fitness_age,
                        "achievable_fitness_age": achievable,
                    },
                    source_endpoint="fitness_age",
                    updated_at=fetched_at,
                )
                vo2_touched.add(fitness_day)

        weight_fn = getattr(client, "get_weight_measurements", None)
        if callable(weight_fn):
            weight_payload = _run_endpoint(
                "weight_measurements",
                vo2_range_key,
                lambda fn=weight_fn: fn(vo2_start_iso, end_iso),
            )
            for day, weight_kg in _extract_weight_entries(weight_payload):
                upsert_daily_metric(conn, day, {"weight_kg": weight_kg}, fetched_at)
                if start_iso <= day <= end_iso:
                    daily_touched.add(day)

        weight_goal_fn = getattr(client, "get_effective_weight_goals", None)
        if callable(weight_goal_fn):
            weight_goal_payload = _run_endpoint(
                "weight_goals",
                vo2_range_key,
                lambda fn=weight_goal_fn: fn(vo2_start_iso, end_iso),
            )
            goal_kg = _extract_weight_goal_kg(weight_goal_payload)
            if goal_kg is not None:
                set_sync_state(conn, "weight_goal_kg", str(goal_kg), fetched_at)

        hr_zones_fn = getattr(client, "get_heart_rate_zones", None)
        if callable(hr_zones_fn):
            _run_endpoint(
                "heart_rate_zones",
                end_iso,
                lambda fn=hr_zones_fn: fn(),
            )

        profile_fn = getattr(client, "get_user_profile_settings", None)
        if callable(profile_fn):
            _run_endpoint(
                "user_profile",
                end_iso,
                lambda fn=profile_fn: fn(),
            )

        activities_payload = _run_endpoint(
            "search_activities",
            range_key,
            lambda: client.search_activities(start=0, limit=50, start_date=start_iso, end_date=end_iso),
        )
        for item in _extract_list(activities_payload, "activities", "data"):
            activity_id = item.get("activityId")
            if activity_id is None:
                continue
            activity_type = _nested_get(item, "activityType", "typeKey")
            if not isinstance(activity_type, str):
                raw_type = item.get("activityType")
                activity_type = raw_type if isinstance(raw_type, str) else None
            activity_day = _extract_activity_date(item)
            _record_tz(activity_day, 1, item)
            upsert_activity(
                conn,
                {
                    "activity_id": str(activity_id),
                    "start_time_utc": item.get("startTimeGMT"),
                    "start_time_local": item.get("startTimeLocal"),
                    "date_iso": activity_day,
                    "activity_type": activity_type,
                    "name": item.get("activityName"),
                    "duration_s": _as_float(item.get("duration")),
                    "distance_m": _as_float(item.get("distance")),
                    "avg_hr": _as_float(item.get("averageHR")),
                    "max_hr": _as_float(item.get("maxHR")),
                    "calories": _as_float(item.get("calories")),
                    "elevation_gain_m": _as_float(item.get("elevationGain")),
                    "vo2_max": _as_float(item.get("vO2MaxValue")),
                    "training_load": _as_float(item.get("activityTrainingLoad")),
                    "aerobic_te": _as_float(item.get("aerobicTrainingEffect")),
                    "anaerobic_te": _as_float(item.get("anaerobicTrainingEffect")),
                    "diff_body_battery": _as_float(item.get("differenceBodyBattery")),
                    "raw_json": json.dumps(item, ensure_ascii=False, separators=(",", ":")),
                },
                fetched_at,
            )
            stats.activity_rows += 1

        detail_rows, detail_warnings = sync_missing_activity_details(
            conn,
            client,
            today=end_date,
            fetched_at=fetched_at,
            max_fetches=max_detail_fetches,
            pace_s=detail_pace_s,
        )
        stats.detail_rows = detail_rows
        stats.warnings.extend(detail_warnings)

        stats.daily_rows = len(daily_touched)
        stats.vo2_rows = len(vo2_touched)
        if latest_tz is not None:
            set_sync_state(conn, USER_TZ_OFFSET_KEY, str(latest_tz[2]), fetched_at)
        set_sync_state(conn, "last_sync_ok_at", fetched_at, fetched_at)
        set_sync_state(conn, "last_error", "", fetched_at)
        conn.commit()
        return stats
    except Exception as exc:
        conn.rollback()
        err_dt = _to_iso_z(current_dt)
        set_sync_state(conn, "last_error", f"{type(exc).__name__}: {exc}", err_dt)
        conn.commit()
        raise


def sync_recent(
    conn: sqlite3.Connection,
    client: Any,
    *,
    days: int = 4,
    today: dt.date | None = None,
    now: dt.datetime | None = None,
) -> SyncStats:
    """Sync rolling recent window ending at today (default: today + previous 3 days)."""
    if days <= 0:
        raise ValueError(f"days must be > 0, got {days}")
    if today is not None:
        end_date = today
        start_date = end_date - dt.timedelta(days=days - 1)
    elif get_user_tz_offset_minutes(conn) is not None:
        end_date = user_today(conn, now=now)
        start_date = end_date - dt.timedelta(days=days - 1)
    else:
        # Bootstrap before first offset is known: include UTC+ tomorrow so watch local date is captured.
        end_date = _utc_now(now).date() + dt.timedelta(days=1)
        start_date = end_date - dt.timedelta(days=days)
    return sync_window(conn, client, start_date, end_date, now=now)


def backfill(
    conn: sqlite3.Connection,
    client: Any,
    *,
    days: int,
    chunk_days: int = 28,
    today: dt.date | None = None,
    now: dt.datetime | None = None,
) -> list[SyncStats]:
    """Backfill history oldest-to-newest in bounded <= chunk_days slices."""
    if days <= 0:
        raise ValueError(f"days must be > 0, got {days}")
    if chunk_days <= 0:
        raise ValueError(f"chunk_days must be > 0, got {chunk_days}")

    end_date = today if today is not None else user_today(conn, now=now)
    cursor = end_date - dt.timedelta(days=days - 1)
    results: list[SyncStats] = []
    while cursor <= end_date:
        chunk_end = min(cursor + dt.timedelta(days=chunk_days - 1), end_date)
        results.append(
            sync_window(
                conn,
                client,
                cursor,
                chunk_end,
                vo2_lookback_days=(chunk_end - cursor).days + 1,
                now=now,
            )
        )
        cursor = chunk_end + dt.timedelta(days=1)
    return results
