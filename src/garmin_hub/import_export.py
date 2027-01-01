"""Idempotent offline importer for official Garmin Connect GDPR export archives."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from garmin_hub.db import (
    insert_activity_if_missing,
    insert_service_event,
    upsert_daily_metric_backfill,
    upsert_vo2_max_backfill,
)


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    fval = _as_float(value)
    return int(round(fval)) if fval is not None else None


def _parse_iso_naive(raw: Any) -> dt.datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip().rstrip("Z")
    try:
        return dt.datetime.fromisoformat(cleaned).replace(tzinfo=None)
    except ValueError:
        return None


def _date_iso_from_any(raw: Any) -> str | None:
    if isinstance(raw, str) and len(raw) >= 10:
        cand = raw[:10]
        try:
            d = dt.date.fromisoformat(cand)
            if d < dt.date(2010, 1, 1) or d > dt.date(2100, 1, 1):
                return None
            return cand
        except ValueError:
            return None
    return None


def _tz_offset_minutes(local_raw: Any, gmt_raw: Any) -> int | None:
    loc_dt = _parse_iso_naive(local_raw)
    gmt_dt = _parse_iso_naive(gmt_raw)
    if loc_dt is None or gmt_dt is None:
        return None
    minutes = round((loc_dt - gmt_dt).total_seconds() / 60.0)
    if not (-720 <= minutes <= 840) or minutes % 15 != 0:
        return None
    return int(minutes)


def _epoch_ms_as_local_utc(gmt_raw: Any, offset_minutes: int) -> int | None:
    gmt_dt = _parse_iso_naive(gmt_raw)
    if gmt_dt is None:
        return None
    local_dt = gmt_dt + dt.timedelta(minutes=offset_minutes)
    return int(round(local_dt.replace(tzinfo=dt.UTC).timestamp() * 1000.0))


def _resolve_di_connect(export_dir: Path) -> Path:
    if (export_dir / "DI_CONNECT").is_dir():
        return export_dir / "DI_CONNECT"
    if (export_dir / "DI-Connect-Aggregator").is_dir() or (export_dir / "DI-Connect-Wellness").is_dir():
        return export_dir
    raise FileNotFoundError(f"DI_CONNECT folder not found inside {export_dir}")


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _extract_uds_fields(rec: Mapping[str, Any]) -> tuple[str | None, dict[str, Any], int | None]:
    date_iso = _date_iso_from_any(rec.get("calendarDate"))
    if date_iso is None:
        return None, {}, None
    tz_off = _tz_offset_minutes(rec.get("wellnessStartTimeLocal"), rec.get("wellnessStartTimeGmt"))
    fields: dict[str, Any] = {}

    if (v := _as_int(rec.get("totalSteps"))) is not None:
        fields["steps"] = v
    if (v := _as_int(rec.get("dailyStepGoal"))) is not None:
        fields["step_goal"] = v
    if (v := _as_float(rec.get("totalDistanceMeters"))) is not None:
        fields["distance_m"] = v
    if (v := _as_float(rec.get("activeKilocalories"))) is not None:
        fields["active_kcal"] = v
    if (v := _as_float(rec.get("bmrKilocalories"))) is not None:
        fields["resting_kcal"] = v
    if (v := _as_float(rec.get("totalKilocalories"))) is not None:
        fields["total_kcal"] = v
    if (v := _as_int(rec.get("restingHeartRate"))) is not None and v > 0:
        fields["resting_hr"] = v
    if (v := _as_int(rec.get("minHeartRate"))) is not None and v > 0:
        fields["min_hr"] = v
    if (v := _as_int(rec.get("maxHeartRate"))) is not None and v > 0:
        fields["max_hr"] = v
    if (v := _as_float(rec.get("floorsAscendedInMeters"))) is not None:
        fields["floors_ascended"] = round(v / 3.048, 2)
    if (v := _as_float(rec.get("floorsDescendedInMeters"))) is not None:
        fields["floors_descended"] = round(v / 3.048, 2)
    if (v := _as_int(rec.get("userFloorsAscendedGoal"))) is not None:
        fields["floors_goal"] = v
    if (v := _as_int(rec.get("moderateIntensityMinutes"))) is not None:
        fields["intensity_moderate_min"] = v
    if (v := _as_int(rec.get("vigorousIntensityMinutes"))) is not None:
        fields["intensity_vigorous_min"] = v
    if (v := _as_int(rec.get("userIntensityMinutesGoal"))) is not None:
        fields["intensity_goal_min"] = v
    if (v := _as_float(rec.get("averageSpo2Value"))) is not None and v > 0:
        fields["spo2_avg"] = v
    if (v := _as_int(rec.get("lowestSpo2Value"))) is not None and v > 0:
        fields["spo2_min"] = v
    if (dur_ms := _as_float(rec.get("durationInMilliseconds"))) is not None and dur_ms > 0:
        fields["wear_hours"] = min(24.0, round(dur_ms / 3_600_000.0, 2))

    stress_obj = rec.get("allDayStress")
    if isinstance(stress_obj, Mapping):
        agg_list = stress_obj.get("aggregatorList")
        if isinstance(agg_list, list):
            total_agg = next(
                (a for a in agg_list if isinstance(a, Mapping) and str(a.get("type") or "").upper() == "TOTAL"),
                None,
            )
            if isinstance(total_agg, Mapping):
                avg_st = _as_int(total_agg.get("averageStressLevel"))
                if avg_st is not None and avg_st >= 0:
                    fields["stress_avg"] = avg_st
                total_dur = _as_float(total_agg.get("totalDuration"))
                if total_dur is not None and total_dur > 0:
                    rest_dur = _as_float(total_agg.get("restDuration"))
                    high_dur = _as_float(total_agg.get("highDuration"))
                    if rest_dur is not None:
                        fields["stress_rest_pct"] = round(rest_dur / total_dur * 100.0, 1)
                    if high_dur is not None:
                        fields["stress_high_pct"] = round(high_dur / total_dur * 100.0, 1)

    bb_obj = rec.get("bodyBattery")
    if isinstance(bb_obj, Mapping):
        if (v := _as_int(bb_obj.get("chargedValue"))) is not None:
            fields["body_battery_charged"] = v
        if (v := _as_int(bb_obj.get("drainedValue"))) is not None:
            fields["body_battery_drained"] = v
        stats = bb_obj.get("bodyBatteryStatList")
        if isinstance(stats, list):
            by_type: dict[str, int] = {}
            for st in stats:
                if isinstance(st, Mapping):
                    stype = str(st.get("bodyBatteryStatType") or "").upper()
                    sval = _as_int(st.get("statsValue"))
                    if stype and sval is not None and sval >= 0:
                        by_type[stype] = sval
            if "HIGHEST" in by_type:
                fields["body_battery_high"] = by_type["HIGHEST"]
            if "LOWEST" in by_type:
                fields["body_battery_low"] = by_type["LOWEST"]
            if "MOSTRECENT" in by_type:
                fields["body_battery_latest"] = by_type["MOSTRECENT"]
            elif "ENDOFDAY" in by_type:
                fields["body_battery_latest"] = by_type["ENDOFDAY"]

    resp_obj = rec.get("respiration")
    if isinstance(resp_obj, Mapping):
        if (v := _as_float(resp_obj.get("avgWakingRespirationValue"))) is not None and v > 0:
            fields["respiration_avg"] = v

    return date_iso, fields, tz_off


def _extract_sleep_fields(rec: Mapping[str, Any], tz_offset_min: int) -> tuple[str | None, dict[str, Any]]:
    date_iso = _date_iso_from_any(rec.get("calendarDate"))
    if date_iso is None:
        return None, {}
    fields: dict[str, Any] = {}

    deep = _as_int(rec.get("deepSleepSeconds"))
    light = _as_int(rec.get("lightSleepSeconds"))
    rem = _as_int(rec.get("remSleepSeconds"))
    awake = _as_int(rec.get("awakeSleepSeconds"))
    if deep is not None:
        fields["deep_sleep_seconds"] = deep
    if light is not None:
        fields["light_sleep_seconds"] = light
    if rem is not None:
        fields["rem_sleep_seconds"] = rem
    if awake is not None:
        fields["awake_sleep_seconds"] = awake

    stage_sum = sum(v for v in (deep, light, rem) if v is not None)
    confirm = str(rec.get("sleepWindowConfirmationType") or "").upper()
    if stage_sum == 0 and confirm == "UNCONFIRMED":
        return None, {}
    if stage_sum > 0:
        fields["sleep_seconds"] = stage_sum

    if (v := _as_int(rec.get("awakeCount"))) is not None:
        fields["sleep_awake_count"] = v
    if (v := _as_float(rec.get("avgSleepStress"))) is not None and v >= 0:
        fields["sleep_avg_stress"] = round(v, 1)
    if (v := _as_float(rec.get("averageRespiration"))) is not None and v > 0:
        fields["respiration_avg"] = round(v, 1)
    disr = rec.get("breathingDisruptionSeverity")
    if isinstance(disr, str) and disr.strip():
        fields["breathing_disruption"] = disr.strip()

    scores = rec.get("sleepScores")
    if isinstance(scores, Mapping):
        if (v := _as_int(scores.get("overallScore"))) is not None:
            fields["sleep_score"] = v

    need = rec.get("sleepNeedDTO")
    if isinstance(need, Mapping):
        if (v := _as_int(need.get("actual"))) is not None and v > 0:
            fields["sleep_need_min"] = v

    spo2 = rec.get("spo2SleepSummary")
    if isinstance(spo2, Mapping):
        if (v := _as_float(spo2.get("averageSPO2"))) is not None and v > 0:
            fields["spo2_avg"] = v
        if (v := _as_int(spo2.get("lowestSPO2"))) is not None and v > 0:
            fields["spo2_min"] = v

    naps = rec.get("napList")
    if isinstance(naps, list) and naps:
        nap_total = sum(
            v for n in naps if isinstance(n, Mapping) and (v := _as_int(n.get("napTimeSec"))) is not None and v > 0
        )
        if nap_total > 0:
            fields["sleep_nap_seconds"] = nap_total

    st_ms = _epoch_ms_as_local_utc(rec.get("sleepStartTimestampGMT"), tz_offset_min)
    en_ms = _epoch_ms_as_local_utc(rec.get("sleepEndTimestampGMT"), tz_offset_min)
    if st_ms is not None:
        fields["sleep_start_ts"] = st_ms
    if en_ms is not None:
        fields["sleep_end_ts"] = en_ms

    return date_iso, fields


def _extract_activity_record(rec: Mapping[str, Any]) -> dict[str, Any] | None:
    aid = rec.get("activityId")
    if aid is None:
        return None
    activity_id = str(aid).strip()
    if not activity_id:
        return None

    start_gmt_ms = _as_float(rec.get("startTimeGmt")) or _as_float(rec.get("beginTimestamp"))
    start_loc_ms = _as_float(rec.get("startTimeLocal"))
    start_utc = (
        dt.datetime.fromtimestamp(start_gmt_ms / 1000.0, tz=dt.UTC).strftime("%Y-%m-%d %H:%M:%S")
        if start_gmt_ms is not None
        else None
    )
    start_local = (
        dt.datetime.fromtimestamp(start_loc_ms / 1000.0, tz=dt.UTC).strftime("%Y-%m-%d %H:%M:%S")
        if start_loc_ms is not None
        else start_utc
    )
    date_iso = (start_local or start_utc or "")[:10] or None
    if date_iso is None:
        return None

    dur_ms = _as_float(rec.get("duration"))
    dist_cm = _as_float(rec.get("distance"))
    elev_cm = _as_float(rec.get("elevationGain"))
    elev_loss_cm = _as_float(rec.get("elevationLoss"))
    cal_kj = _as_float(rec.get("calories"))
    bmr_kj = _as_float(rec.get("bmrCalories"))
    moving_ms = _as_float(rec.get("movingDuration"))
    elapsed_ms = _as_float(rec.get("elapsedDuration"))
    avg_spd = _as_float(rec.get("avgSpeed"))

    # Build Personal-API-compatible raw_json without GPS coordinates or user identifiers.
    raw_compat: dict[str, Any] = {}
    if moving_ms is not None:
        raw_compat["movingDuration"] = round(moving_ms / 1000.0, 3)
    if elapsed_ms is not None:
        raw_compat["elapsedDuration"] = round(elapsed_ms / 1000.0, 3)
    if avg_spd is not None:
        raw_compat["averageSpeed"] = round(avg_spd * 10.0, 4)
    if elev_loss_cm is not None:
        raw_compat["elevationLoss"] = round(elev_loss_cm / 100.0, 2)
    if bmr_kj is not None:
        raw_compat["bmrCalories"] = round(bmr_kj / 4.184, 1)
    for z in range(1, 6):
        z_ms = _as_float(rec.get(f"hrTimeInZone_{z}"))
        if z_ms is not None and z_ms > 0:
            raw_compat[f"hrTimeInZone_{z}"] = round(z_ms / 1000.0, 3)
    for src_k, dst_k in (
        ("steps", "steps"),
        ("avgRunCadence", "averageRunningCadenceInStepsPerMinute"),
        ("avgStrideLength", "avgStrideLength"),
        ("waterEstimated", "waterEstimated"),
        ("moderateIntensityMinutes", "moderateIntensityMinutes"),
        ("vigorousIntensityMinutes", "vigorousIntensityMinutes"),
        ("aerobicTrainingEffectMessage", "trainingEffectLabel"),
        ("activeSets", "activeSets"),
    ):
        if rec.get(src_k) is not None:
            raw_compat[dst_k] = rec[src_k]
    if isinstance(rec.get("summarizedExerciseSets"), list):
        raw_compat["summarizedExerciseSets"] = rec["summarizedExerciseSets"]

    return {
        "activity_id": activity_id,
        "start_time_utc": start_utc,
        "start_time_local": start_local,
        "date_iso": date_iso,
        "activity_type": str(rec.get("activityType") or "other").strip().lower(),
        "name": rec.get("name"),
        "duration_s": round(dur_ms / 1000.0, 3) if dur_ms is not None else None,
        "distance_m": round(dist_cm / 100.0, 2) if dist_cm is not None else None,
        "avg_hr": _as_float(rec.get("avgHr")),
        "max_hr": _as_float(rec.get("maxHr")),
        "calories": round(cal_kj / 4.184, 1) if cal_kj is not None else None,
        "elevation_gain_m": round(elev_cm / 100.0, 2) if elev_cm is not None else None,
        "vo2_max": _as_float(rec.get("vO2MaxValue")),
        "training_load": _as_float(rec.get("activityTrainingLoad")),
        "aerobic_te": _as_float(rec.get("aerobicTrainingEffect")),
        "anaerobic_te": _as_float(rec.get("anaerobicTrainingEffect")),
        "diff_body_battery": _as_float(rec.get("differenceBodyBattery")),
        "raw_json": json.dumps(raw_compat, ensure_ascii=False, separators=(",", ":")),
    }


def import_garmin_export(
    conn: sqlite3.Connection,
    export_dir: Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import Garmin GDPR export JSON summaries into SQLite without overwriting existing API data.

    Skips DI-Connect-Uploaded-Files (raw FIT blobs stay on disk outside SQLite).
    """
    di_root = _resolve_di_connect(Path(export_dir))
    now_iso = _utc_now_iso()

    tz_offset_by_date: dict[str, int] = {}
    daily_dates: set[str] = set()
    sleep_dates: set[str] = set()
    weight_dates: set[str] = set()
    vo2_dates: set[str] = set()
    hrv_weekly_dates: set[str] = set()
    activities_seen = 0
    activities_inserted = 0
    activities_skipped = 0

    # 1. UDS daily summaries (+ per-date timezone offsets for sleep timestamp conversion).
    agg_dir = di_root / "DI-Connect-Aggregator"
    if agg_dir.is_dir():
        for path in sorted(agg_dir.glob("UDSFile_*.json")):
            for rec in _load_json_list(path):
                date_iso, fields, tz_off = _extract_uds_fields(rec)
                if date_iso is None:
                    continue
                if tz_off is not None:
                    tz_offset_by_date[date_iso] = tz_off
                if not fields:
                    continue
                daily_dates.add(date_iso)
                if not dry_run:
                    upsert_daily_metric_backfill(conn, date_iso, fields, now_iso)

    # 2. Sleep summaries.
    well_dir = di_root / "DI-Connect-Wellness"
    if well_dir.is_dir():
        for path in sorted(well_dir.glob("*_sleepData.json")):
            for rec in _load_json_list(path):
                raw_date = _date_iso_from_any(rec.get("calendarDate"))
                tz_off = tz_offset_by_date.get(raw_date, 0) if raw_date else 0
                date_iso, fields = _extract_sleep_fields(rec, tz_off)
                if date_iso is None or not fields:
                    continue
                if "sleep_seconds" in fields:
                    sleep_dates.add(date_iso)
                daily_dates.add(date_iso)
                if not dry_run:
                    upsert_daily_metric_backfill(conn, date_iso, fields, now_iso)

        # 3. Weight measurements from userBioMetrics.json (grams -> kg).
        for path in sorted(well_dir.glob("*_userBioMetrics.json")):
            for rec in _load_json_list(path):
                weight_obj = rec.get("weight")
                if not isinstance(weight_obj, Mapping):
                    continue
                w_grams = _as_float(weight_obj.get("weight"))
                if w_grams is None or w_grams <= 0:
                    continue
                meta = rec.get("metaData") if isinstance(rec.get("metaData"), Mapping) else {}
                date_iso = _date_iso_from_any(meta.get("calendarDate")) or _date_iso_from_any(weight_obj.get("timestampGMT"))
                if date_iso is None:
                    continue
                weight_kg = round(w_grams / 1000.0, 2)
                weight_dates.add(date_iso)
                daily_dates.add(date_iso)
                if not dry_run:
                    upsert_daily_metric_backfill(conn, date_iso, {"weight_kg": weight_kg}, now_iso)

        # 4. Fitness Age & VO2 fallback.
        for path in sorted(well_dir.glob("*_fitnessAgeData.json")):
            for rec in _load_json_list(path):
                date_iso = _date_iso_from_any(rec.get("asOfDateGmt"))
                if date_iso is None:
                    continue
                vo2_fields: dict[str, Any] = {}
                if (v := _as_float(rec.get("currentBioAge"))) is not None:
                    vo2_fields["fitness_age"] = v
                if (v := _as_float(rec.get("healthyAllBioAge"))) is not None:
                    vo2_fields["achievable_fitness_age"] = v
                if (v := _as_float(rec.get("biometricVo2Max"))) is not None:
                    vo2_fields["vo2_max_generic"] = v
                if not vo2_fields:
                    continue
                vo2_dates.add(date_iso)
                if not dry_run:
                    upsert_vo2_max_backfill(conn, date_iso, vo2_fields, "export_fitness_age", now_iso)

    # 5. Metrics: VO2 max + HRV weekly average from TrainingReadinessDTO.
    metrics_dir = di_root / "DI-Connect-Metrics"
    if metrics_dir.is_dir():
        for pattern in ("MetricsMaxMetData_*.json", "ActivityVo2Max_*.json"):
            for path in sorted(metrics_dir.glob(pattern)):
                for rec in _load_json_list(path):
                    date_iso = _date_iso_from_any(rec.get("calendarDate"))
                    vo2_val = _as_float(rec.get("vo2MaxValue"))
                    if date_iso is None or vo2_val is None or vo2_val <= 0:
                        continue
                    sport = str(rec.get("sport") or "").upper()
                    if sport == "RUNNING":
                        col = "vo2_max_running"
                    elif sport == "CYCLING":
                        col = "vo2_max_cycling"
                    else:
                        col = "vo2_max_generic"
                    vo2_dates.add(date_iso)
                    if not dry_run:
                        upsert_vo2_max_backfill(conn, date_iso, {col: vo2_val}, "export_max_met", now_iso)

        hrv_weekly_by_date: dict[str, float] = {}
        for path in sorted(metrics_dir.glob("TrainingReadinessDTO_*.json")):
            for rec in _load_json_list(path):
                date_iso = _date_iso_from_any(rec.get("calendarDate"))
                hrv_wk = _as_float(rec.get("hrvWeeklyAverage"))
                if date_iso is None or hrv_wk is None or hrv_wk <= 0:
                    continue
                hrv_weekly_by_date[date_iso] = hrv_wk
        for date_iso, hrv_wk in hrv_weekly_by_date.items():
            hrv_weekly_dates.add(date_iso)
            daily_dates.add(date_iso)
            if not dry_run:
                upsert_daily_metric_backfill(conn, date_iso, {"hrv_weekly_avg": hrv_wk}, now_iso)

    # 6. Summarized activities (insert-only, skip existing Personal API activities).
    fit_dir = di_root / "DI-Connect-Fitness"
    seen_act_ids: set[str] = set()
    if fit_dir.is_dir():
        for path in sorted(fit_dir.glob("*summarizedActivities*.json")):
            raw_list = _load_json_list(path)
            if raw_list and "summarizedActivitiesExport" in raw_list[0]:
                items = [
                    it
                    for wrap in raw_list
                    for it in (wrap.get("summarizedActivitiesExport") or [])
                    if isinstance(it, Mapping)
                ]
            else:
                items = raw_list
            for rec in items:
                parsed = _extract_activity_record(rec)
                if parsed is None:
                    continue
                aid = parsed["activity_id"]
                if aid in seen_act_ids:
                    continue
                seen_act_ids.add(aid)
                activities_seen += 1
                if dry_run:
                    exists = conn.execute(
                        "SELECT 1 FROM activities WHERE activity_id = ?",
                        (aid,),
                    ).fetchone()
                    if exists:
                        activities_skipped += 1
                    else:
                        activities_inserted += 1
                else:
                    if insert_activity_if_missing(conn, parsed, now_iso):
                        activities_inserted += 1
                    else:
                        activities_skipped += 1

    all_dates = daily_dates | vo2_dates
    summary = {
        "dry_run": dry_run,
        "daily_dates_processed": len(daily_dates),
        "sleep_nights_processed": len(sleep_dates),
        "weight_dates_processed": len(weight_dates),
        "hrv_weekly_dates_processed": len(hrv_weekly_dates),
        "vo2_dates_processed": len(vo2_dates),
        "activities_seen": activities_seen,
        "activities_inserted": activities_inserted,
        "activities_skipped_existing": activities_skipped,
        "date_min": min(all_dates) if all_dates else None,
        "date_max": max(all_dates) if all_dates else None,
    }
    if not dry_run:
        insert_service_event(
            conn,
            ts_utc=now_iso,
            source="import",
            level="info",
            event="import_export_ok",
            message=(
                f"Imported Garmin export ({summary['date_min']}..{summary['date_max']}: "
                f"daily={summary['daily_dates_processed']}, sleep={summary['sleep_nights_processed']}, "
                f"activities_new={activities_inserted})"
            ),
            details=summary,
        )
        conn.commit()
        conn.execute("ANALYZE")
    return summary
