"""Pure FIT activity file parser emitting compact zero-GPS series, insights, laps, and strength sets."""

from __future__ import annotations

import datetime as dt
import io
import zipfile
from collections.abc import Sequence
from typing import Any

import fitdecode

FIT_PARSER_VERSION = 2


def _as_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if num == num else None  # reject NaN


def _ts_epoch_s(val: Any) -> float | None:
    if isinstance(val, dt.datetime):
        aware = val if val.tzinfo is not None else val.replace(tzinfo=dt.UTC)
        return aware.timestamp()
    return None


_FIT_EXERCISE_CATEGORIES: dict[int, str] = {
    0: "Bench press",
    1: "Calf raise",
    2: "Cardio",
    3: "Carry",
    4: "Chop",
    5: "Core",
    6: "Crunch",
    7: "Curl",
    8: "Deadlift",
    9: "Flye",
    10: "Hip raise",
    11: "Hip stability",
    12: "Hip swing",
    13: "Hyperextension",
    14: "Lateral raise",
    15: "Leg curl",
    16: "Leg raise",
    17: "Lunge",
    18: "Olympic lift",
    19: "Plank",
    20: "Plyo",
    21: "Pull up",
    22: "Push up",
    23: "Row",
    24: "Shoulder press",
    25: "Shoulder stability",
    26: "Shrug",
    27: "Sit up",
    28: "Squat",
    29: "Total body",
    30: "Triceps extension",
    31: "Warm up",
    32: "Run",
    33: "Bike",
}


def _clean_category(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, (tuple, list)):
        for item in raw:
            cleaned = _clean_category(item)
            if cleaned:
                return cleaned
        return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return _FIT_EXERCISE_CATEGORIES.get(raw)
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        return _FIT_EXERCISE_CATEGORIES.get(int(text))
    low = text.lower()
    if low in {"unknown", "none", "65535"}:
        return None
    return low.replace("_", " ").capitalize()


def extract_fit_bytes(raw_blob: bytes) -> bytes | None:
    """Extract a valid .FIT binary from raw bytes or a ZIP archive; return None otherwise."""
    if not raw_blob:
        return None
    if raw_blob[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_blob)) as zf:
                infos = zf.infolist()
                fit_infos = [zi for zi in infos if zi.filename.lower().endswith(".fit")]
                for zi in fit_infos + [zi for zi in infos if zi not in fit_infos]:
                    try:
                        data = zf.read(zi.filename)
                    except (KeyError, zipfile.BadZipFile, RuntimeError):
                        continue
                    if len(data) >= 14 and data[8:12] == b".FIT":
                        return data
        except zipfile.BadZipFile:
            return None
        return None
    if len(raw_blob) >= 14 and raw_blob[8:12] == b".FIT":
        return raw_blob
    return None


def _avg(values: Sequence[float | None]) -> float | None:
    nums = [v for v in values if v is not None]
    if not nums:
        return None
    return sum(nums) / len(nums)


def _downsample_records(
    records: Sequence[dict[str, Any]],
    *,
    max_points: int = 100,
) -> dict[str, list[float | int | None]]:
    if not records:
        return {}
    n = len(records)
    buckets = min(max(1, max_points), n)
    t_min: list[float | int | None] = []
    hr: list[float | int | None] = []
    speed_kmh: list[float | int | None] = []
    pace_sec: list[float | int | None] = []
    alt_m: list[float | int | None] = []
    cadence: list[float | int | None] = []
    power_w: list[float | int | None] = []

    for i in range(buckets):
        start = (i * n) // buckets
        end = ((i + 1) * n) // buckets
        chunk = records[start:end] or [records[start]]
        t_val = _avg([r["t_min"] for r in chunk])
        hr_val = _avg([r["hr"] for r in chunk])
        spd_mps = _avg([r["speed_mps"] for r in chunk])
        alt_val = _avg([r["alt_m"] for r in chunk])
        cad_val = _avg([r["cadence"] for r in chunk])
        pow_val = _avg([r["power_w"] for r in chunk])

        t_min.append(round(t_val, 2) if t_val is not None else None)
        hr.append(int(round(hr_val)) if hr_val is not None else None)
        if spd_mps is not None and spd_mps > 0:
            speed_kmh.append(round(spd_mps * 3.6, 1))
            pace_sec.append(int(round(1000.0 / spd_mps)) if spd_mps >= 0.5 else None)
        else:
            speed_kmh.append(None)
            pace_sec.append(None)
        alt_m.append(round(alt_val, 1) if alt_val is not None else None)
        cadence.append(int(round(cad_val)) if cad_val is not None else None)
        power_w.append(int(round(pow_val)) if pow_val is not None else None)

    out: dict[str, list[float | int | None]] = {"t_min": t_min}
    for key, arr in (
        ("hr", hr),
        ("speed_kmh", speed_kmh),
        ("pace_sec", pace_sec),
        ("alt_m", alt_m),
        ("cadence", cadence),
        ("power_w", power_w),
    ):
        if any(v is not None for v in arr):
            out[key] = arr
    return out


def parse_fit_activity(
    raw_blob: bytes,
    *,
    activity_type: str | None = None,
    max_points: int = 100,
) -> dict[str, Any] | None:
    """Parse FIT activity bytes into compact zero-GPS series, insights, laps, and strength sets."""
    fit_bytes = extract_fit_bytes(raw_blob)
    if fit_bytes is None:
        return None

    kind = str(activity_type or "").strip().lower()
    is_running = "run" in kind
    is_strength = kind == "strength_training"

    raw_records: list[dict[str, Any]] = []
    raw_laps: list[dict[str, Any]] = []
    raw_sets: list[dict[str, Any]] = []

    try:
        with fitdecode.FitReader(io.BytesIO(fit_bytes)) as reader:
            for frame in reader:
                if not isinstance(frame, fitdecode.FitDataMessage):
                    continue
                msg_name = frame.name
                if msg_name == "record":
                    ts = _ts_epoch_s(frame.get_value("timestamp", fallback=None))
                    hr_raw = _as_float(frame.get_value("heart_rate", fallback=None))
                    hr_val = hr_raw if (hr_raw is not None and 30.0 <= hr_raw <= 240.0) else None

                    spd = _as_float(frame.get_value("enhanced_speed", fallback=None))
                    if spd is None:
                        spd = _as_float(frame.get_value("speed", fallback=None))
                    if spd is not None and spd < 0:
                        spd = None

                    alt = _as_float(frame.get_value("enhanced_altitude", fallback=None))
                    if alt is None:
                        alt = _as_float(frame.get_value("altitude", fallback=None))

                    cad = _as_float(frame.get_value("cadence", fallback=None))
                    if cad is not None and cad > 0:
                        if is_running and cad < 120.0:
                            cad *= 2.0
                    else:
                        cad = None

                    pow_w = _as_float(frame.get_value("power", fallback=None))
                    if pow_w is not None and pow_w <= 0:
                        pow_w = None

                    gct_raw = _as_float(frame.get_value("stance_time", fallback=None))
                    gct_ms = gct_raw if (gct_raw is not None and 100.0 <= gct_raw <= 500.0) else None

                    stride_raw = _as_float(frame.get_value("step_length", fallback=None))
                    stride_cm: float | None = None
                    if stride_raw is not None and stride_raw > 0:
                        if stride_raw > 250.0:
                            stride_cm = stride_raw / 10.0
                        elif stride_raw < 5.0:
                            stride_cm = stride_raw * 100.0
                        else:
                            stride_cm = stride_raw

                    dist = _as_float(frame.get_value("distance", fallback=None))

                    # Intentionally NEVER read position_lat / position_long (zero-GPS invariant).
                    if ts is not None or hr_val is not None or spd is not None or alt is not None:
                        raw_records.append(
                            {
                                "ts": ts,
                                "hr": hr_val,
                                "speed_mps": spd,
                                "alt_m": alt,
                                "cadence": cad,
                                "power_w": pow_w,
                                "gct_ms": gct_ms,
                                "stride_cm": stride_cm,
                                "dist_m": dist,
                            }
                        )
                elif msg_name == "lap":
                    dur = _as_float(frame.get_value("total_timer_time", fallback=None))
                    if dur is None:
                        dur = _as_float(frame.get_value("total_elapsed_time", fallback=None))
                    dist = _as_float(frame.get_value("total_distance", fallback=None))
                    avg_hr = _as_float(frame.get_value("avg_heart_rate", fallback=None))
                    max_hr = _as_float(frame.get_value("max_heart_rate", fallback=None))
                    spd = _as_float(frame.get_value("enhanced_avg_speed", fallback=None))
                    if spd is None:
                        spd = _as_float(frame.get_value("avg_speed", fallback=None))
                    ascent = _as_float(frame.get_value("total_ascent", fallback=None))
                    descent = _as_float(frame.get_value("total_descent", fallback=None))
                    avg_pow = _as_float(frame.get_value("avg_power", fallback=None))
                    raw_laps.append(
                        {
                            "duration_s": round(dur, 1) if dur is not None else None,
                            "distance_m": round(dist, 1) if dist is not None else None,
                            "avg_hr": int(round(avg_hr)) if (avg_hr is not None and avg_hr > 0) else None,
                            "max_hr": int(round(max_hr)) if (max_hr is not None and max_hr > 0) else None,
                            "avg_speed_kmh": round(spd * 3.6, 1) if (spd is not None and spd > 0) else None,
                            "ascent_m": round(ascent, 1) if (ascent is not None and ascent > 0) else None,
                            "descent_m": round(descent, 1) if (descent is not None and descent > 0) else None,
                            "avg_power_w": int(round(avg_pow)) if (avg_pow is not None and avg_pow > 0) else None,
                        }
                    )
                elif msg_name == "set" and is_strength:
                    set_type_raw = frame.get_value("set_type", fallback=None)
                    set_type = str(set_type_raw or "").strip().lower()
                    start_ts = _ts_epoch_s(frame.get_value("start_time", fallback=None))
                    dur = _as_float(frame.get_value("duration", fallback=None))
                    reps = _as_float(frame.get_value("repetitions", fallback=None))
                    weight = _as_float(frame.get_value("weight", fallback=None))
                    cat = _clean_category(frame.get_value("category", fallback=None))
                    raw_sets.append(
                        {
                            "set_type": "active" if "active" in set_type else ("rest" if "rest" in set_type else set_type),
                            "start_ts": start_ts,
                            "duration_s": round(dur, 1) if (dur is not None and dur >= 0) else None,
                            "reps": int(round(reps)) if (reps is not None and reps >= 0) else None,
                            "weight_kg": round(weight, 1) if (weight is not None and weight > 0) else None,
                            "category": cat,
                        }
                    )
    except (fitdecode.FitError, OSError, ValueError):
        return None

    if not raw_records and not raw_laps and not raw_sets:
        return None

    # Build X-axis timeline (elapsed_min for strength, active_min skipping >15s pauses for cardio).
    x_axis = "elapsed_min" if is_strength else "active_min"
    first_ts = next((r["ts"] for r in raw_records if r["ts"] is not None), None)
    active_s = 0.0
    prev_ts: float | None = None
    for idx, rec in enumerate(raw_records):
        ts = rec["ts"]
        if is_strength:
            if ts is not None and first_ts is not None:
                rec["t_min"] = max(0.0, (ts - first_ts) / 60.0)
            else:
                rec["t_min"] = idx / 60.0
        else:
            if ts is not None and prev_ts is not None:
                delta = ts - prev_ts
                if 0 < delta <= 15.0:
                    active_s += delta
            elif idx > 0 and ts is None:
                active_s += 1.0
            if ts is not None:
                prev_ts = ts
            rec["t_min"] = active_s / 60.0

    series = _downsample_records(raw_records, max_points=max_points)

    # Derived deterministic insights
    insights: dict[str, Any] = {"record_count": len(raw_records)}
    all_hr = [r["hr"] for r in raw_records if r["hr"] is not None]
    if all_hr:
        insights["peak_hr"] = int(round(max(all_hr)))
        insights["avg_hr"] = int(round(sum(all_hr) / len(all_hr)))
    if len(raw_records) >= 20 and not is_strength:
        mid = len(raw_records) // 2
        h1_hr = _avg([r["hr"] for r in raw_records[:mid]])
        h2_hr = _avg([r["hr"] for r in raw_records[mid:]])
        if h1_hr is not None and h2_hr is not None:
            insights["first_half_hr"] = int(round(h1_hr))
            insights["second_half_hr"] = int(round(h2_hr))
            insights["hr_drift_bpm"] = int(round(h2_hr - h1_hr))
        h1_spd = _avg([r["speed_mps"] for r in raw_records[:mid] if r["speed_mps"] and r["speed_mps"] > 0.3])
        h2_spd = _avg([r["speed_mps"] for r in raw_records[mid:] if r["speed_mps"] and r["speed_mps"] > 0.3])
        if h1_spd is not None and h2_spd is not None and h1_spd > 0:
            insights["first_half_speed_kmh"] = round(h1_spd * 3.6, 1)
            insights["second_half_speed_kmh"] = round(h2_spd * 3.6, 1)
            ratio = (h2_spd - h1_spd) / h1_spd
            if ratio >= 0.03:
                insights["pace_split"] = "negative"
            elif ratio <= -0.03:
                insights["pace_split"] = "positive"
            else:
                insights["pace_split"] = "even"
        h1_cad = _avg([r["cadence"] for r in raw_records[:mid]])
        h2_cad = _avg([r["cadence"] for r in raw_records[mid:]])
        if h1_cad is not None and h2_cad is not None:
            insights["cadence_drift_spm"] = int(round(h2_cad - h1_cad))
        h1_str = _avg([r["stride_cm"] for r in raw_records[:mid]])
        h2_str = _avg([r["stride_cm"] for r in raw_records[mid:]])
        if h1_str is not None and h2_str is not None:
            insights["stride_drift_cm"] = round(h2_str - h1_str, 1)
        h1_gct = _avg([r["gct_ms"] for r in raw_records[:mid]])
        h2_gct = _avg([r["gct_ms"] for r in raw_records[mid:]])
        if h1_gct is not None and h2_gct is not None:
            insights["gct_drift_ms"] = round(h2_gct - h1_gct, 1)
        h1_pow = _avg([r["power_w"] for r in raw_records[:mid]])
        h2_pow = _avg([r["power_w"] for r in raw_records[mid:]])
        if h1_pow is not None and h2_pow is not None:
            insights["power_drift_w"] = int(round(h2_pow - h1_pow))

    # Laps (skip noise; expose only when >= 2 real laps)
    filtered_laps: list[dict[str, Any]] = []
    for lp in raw_laps:
        dur = lp.get("duration_s") or 0.0
        dist = lp.get("distance_m")
        if dur < 10.0:
            continue
        if len(raw_laps) > 2 and dist is not None and dist < 50.0 and not is_strength:
            continue
        filtered_laps.append({k: v for k, v in lp.items() if v is not None})
    laps_out: list[dict[str, Any]] = []
    if len(filtered_laps) >= 2:
        for i, lp in enumerate(filtered_laps, start=1):
            laps_out.append({"idx": i, **lp})

    # Strength active sets & active_intervals for chart shading
    sets_out: list[dict[str, Any]] = []
    active_intervals: list[list[float]] = []
    if is_strength and raw_sets:
        set_idx = 0
        for i, st in enumerate(raw_sets):
            if st["set_type"] != "active":
                continue
            set_idx += 1
            start_ts = st["start_ts"]
            dur_s = st["duration_s"]
            end_ts = (start_ts + dur_s) if (start_ts is not None and dur_s is not None) else None
            if start_ts is not None and end_ts is not None and first_ts is not None and end_ts > start_ts:
                active_intervals.append(
                    [round(max(0.0, (start_ts - first_ts) / 60.0), 2), round((end_ts - first_ts) / 60.0, 2)]
                )
            rest_after_s: float | None = None
            if i + 1 < len(raw_sets) and raw_sets[i + 1]["set_type"] == "rest":
                rest_after_s = raw_sets[i + 1]["duration_s"]
            set_hr_vals = (
                [
                    r["hr"]
                    for r in raw_records
                    if r["hr"] is not None
                    and r["ts"] is not None
                    and start_ts is not None
                    and end_ts is not None
                    and start_ts <= r["ts"] <= end_ts
                ]
                if (start_ts is not None and end_ts is not None)
                else []
            )
            entry: dict[str, Any] = {"idx": set_idx}
            if st["category"]:
                entry["category"] = st["category"]
            if st["reps"] is not None:
                entry["reps"] = st["reps"]
            if st["weight_kg"] is not None:
                entry["weight_kg"] = st["weight_kg"]
            if dur_s is not None:
                entry["duration_s"] = dur_s
            if rest_after_s is not None:
                entry["rest_after_s"] = rest_after_s
            if set_hr_vals:
                entry["avg_hr"] = int(round(sum(set_hr_vals) / len(set_hr_vals)))
            sets_out.append(entry)

    return {
        "parser_version": FIT_PARSER_VERSION,
        "x_axis": x_axis,
        "series": series,
        "insights": insights,
        "laps": laps_out,
        "sets": sets_out,
        "active_intervals": active_intervals,
    }
