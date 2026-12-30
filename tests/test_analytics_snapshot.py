"""Offline tests for deterministic baseline analytics and atomic garmin.json snapshots."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from garmin_hub.analytics import (
    build_day_energy_timeline,
    build_nocturnal_hr_curve,
    compute_active_minutes,
    compute_activity_load,
    compute_activity_hrr,
    compute_activity_prs,
    classify_vo2_max,
    compute_acwr,
    compute_baselines,
    compute_cardio_and_load,
    compute_daily_load_target,
    compute_daily_pmc_series,
    compute_daily_status,
    compute_data_coverage,
    compute_daily_weight_ema_series,
    compute_health_signals,
    compute_hrr_trends,
    compute_nocturnal_hr_metrics,
    compute_pmc,
    compute_readiness,
    compute_sleep_intelligence,
    compute_sleep_schedule_7d,
    compute_sport_context,
    compute_sport_hrr_summary,
    format_sport_label,
    compute_weight_analytics,
    compute_window_comparison,
    enrich_activity,
    format_minutes_hm,
    is_training_activity,
    parse_fitness_age_levers,
    parse_hr_profile,
    parse_hr_zone_bounds,
    parse_user_profile,
    select_latest_vo2_max,
    select_latest_weight,
    vo2_max_norms,
)
from garmin_hub.db import (
    USER_TZ_OFFSET_KEY,
    connect_db,
    init_db,
    insert_llm_run,
    insert_service_event,
    set_sync_state,
    upsert_daily_metric,
    upsert_vo2_max,
)
from garmin_hub.snapshot import (
    SCHEMA_VERSION,
    build_snapshot,
    build_system_status,
    refresh_snapshot_meta,
    write_snapshot_atomic,
)


class TestAnalyticsAndSnapshot(unittest.TestCase):
    def test_compute_baselines_and_midnight_wrapped_sleep_regularity(self) -> None:
        today = dt.date(2026, 12, 21)
        rows = []
        for offset in range(28):
            day = today - dt.timedelta(days=offset)
            # Alternate bedtime between 23:30 (-30 min) and 00:30 (+30 min) -> std dev = 30.0 min.
            hour, minute = (23, 30) if offset % 2 == 0 else (0, 30)
            bed_dt = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=dt.UTC)
            in_last_7d = offset < 7
            rows.append(
                {
                    "date_iso": day.isoformat(),
                    "resting_hr": 54 if in_last_7d else 50,
                    "hrv_last_night": 55.0 if in_last_7d else 65.0,
                    "sleep_seconds": 25200 if in_last_7d else 28800,
                    "steps": 9000 if in_last_7d else 7000,
                    "body_battery_high": 80,
                    "sleep_start_ts": int(bed_dt.timestamp() * 1000),
                }
            )

        baselines = compute_baselines(rows, today=today)
        self.assertEqual(baselines["window_counts"]["days_7d"], 7)
        self.assertEqual(baselines["window_counts"]["days_28d"], 28)
        self.assertEqual(baselines["medians_7d"]["resting_hr"], 54.0)
        self.assertEqual(baselines["medians_28d"]["resting_hr"], 50.0)
        self.assertEqual(baselines["rhr_delta"], 4.0)
        self.assertAlmostEqual(baselines["hrv_delta_pct"], -15.38, places=2)
        self.assertEqual(baselines["sleep_delta_min"], -60.0)
        self.assertEqual(baselines["steps_7d_avg"], 9000.0)
        self.assertEqual(baselines["sleep_regularity_std_min"], 30.0)

    def test_select_latest_vo2_max_handles_sparse_records(self) -> None:
        today = dt.date(2026, 12, 21)
        rows = [
            {"date_iso": "2026-12-20", "vo2_max_generic": None, "vo2_max_running": None, "vo2_max_cycling": None, "fitness_age": 30.5, "achievable_fitness_age": 28.0},
            {"date_iso": "2026-12-16", "vo2_max_generic": 48.2, "vo2_max_running": None, "vo2_max_cycling": 50.1, "fitness_age": None, "achievable_fitness_age": None},
        ]
        selected = select_latest_vo2_max(rows, today=today)
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual(selected["value"], 48.2)
        self.assertEqual(selected["sport"], "generic")
        self.assertEqual(selected["recorded_date"], "2026-12-16")
        self.assertEqual(selected["days_ago"], 5)
        self.assertEqual(selected["fitness_age"], 30.5)
        self.assertEqual(selected["achievable_fitness_age"], 28.0)

    def test_build_snapshot_stale_key_warning_and_atomic_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                now = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.UTC)
                upsert_daily_metric(conn, "2026-12-21", {"steps": 7500, "resting_hr": 51}, "2026-12-21T02:00:00Z")
                upsert_vo2_max(conn, "2026-12-19", {"vo2_max_generic": 49.0}, "daily_vo2_max", "2026-12-21T02:00:00Z")
                set_sync_state(conn, "last_sync_ok_at", "2026-12-21T02:00:00Z", "2026-12-21T02:00:00Z")
                conn.commit()

                snap = build_snapshot(
                    conn,
                    api_key_expires_at="2027-01-10",
                    stale_after_hours=6.0,
                    now=now,
                )
                self.assertEqual(snap["schema_version"], SCHEMA_VERSION)
                self.assertTrue(snap["meta"]["stale"])
                self.assertEqual(snap["meta"]["stale_hours"], 10.0)
                self.assertTrue(snap["meta"]["api_key_warning"])
                self.assertEqual(snap["meta"]["api_key_days_left"], 20)
                self.assertEqual(snap["today"]["steps"], 7500)
                self.assertEqual(snap["today"]["vo2_max"]["value"], 49.0)
                self.assertIsNone(snap["llm_brief"])

                out_path = write_snapshot_atomic(snap, Path(tmpdir) / "garmin.json")
                loaded = json.loads(out_path.read_text(encoding="utf-8"))
                self.assertEqual(loaded["schema_version"], 1)
                self.assertEqual(loaded["today"]["resting_hr"], 51)
            finally:
                conn.close()

    def test_build_snapshot_empty_db_is_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                snap = build_snapshot(conn, now=dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.UTC))
                self.assertTrue(snap["meta"]["stale"])
                self.assertIsNone(snap["meta"]["stale_hours"])
                self.assertIsNone(snap["today"]["vo2_max"])
                self.assertIsNone(snap["today"]["weight"])
                self.assertIsNone(snap["today"]["readiness"]["score"])
                self.assertEqual(snap["today"]["acwr"]["status"], "insufficient_data")
                self.assertEqual(snap["recent_activities"], [])
            finally:
                conn.close()

    def test_proxy_metrics_active_minutes_weight_acwr_and_readiness(self) -> None:
        today = dt.date(2026, 12, 21)
        self.assertEqual(compute_active_minutes({"intensity_moderate_min": 28, "intensity_vigorous_min": 10}), 48)
        self.assertIsNone(compute_active_minutes({}))

        weight = select_latest_weight(
            [
                {"date_iso": "2026-11-20", "weight_kg": 79.0},
                {"date_iso": "2026-12-20", "weight_kg": 78.4},
            ],
            today=today,
        )
        assert weight is not None
        self.assertEqual(weight["value"], 78.4)
        self.assertEqual(weight["delta_30d"], -0.6)
        self.assertEqual(weight["days_ago"], 1)

        acts = [
            {"date_iso": (today - dt.timedelta(days=2)).isoformat(), "training_load": 100.0},
            {"date_iso": (today - dt.timedelta(days=10)).isoformat(), "training_load": 100.0},
            {"date_iso": (today - dt.timedelta(days=17)).isoformat(), "training_load": 100.0},
            {"date_iso": (today - dt.timedelta(days=24)).isoformat(), "training_load": 100.0},
        ]
        acwr = compute_acwr(acts, today=today)
        self.assertEqual(acwr["acute_7d"], 100.0)
        self.assertEqual(acwr["chronic_28d_weekly"], 100.0)
        self.assertEqual(acwr["ratio"], 1.0)
        self.assertEqual(acwr["status"], "optimal")

        # Short history (< 14 days) must not emit an artificial 4.00 ratio.
        short_acts = [
            {"date_iso": (today - dt.timedelta(days=1)).isoformat(), "training_load": 80.0},
            {"date_iso": (today - dt.timedelta(days=3)).isoformat(), "training_load": 60.0},
        ]
        short_acwr = compute_acwr(short_acts, today=today)
        self.assertIsNone(short_acwr["ratio"])
        self.assertEqual(short_acwr["status"], "insufficient_data")

        # TRIMP fallback: activities without native training_load share canonical load with PMC.
        trimp_acts = [
            {
                "date_iso": (today - dt.timedelta(days=offset)).isoformat(),
                "training_load": None,
                "duration_s": 1800,
                "avg_hr": 140,
                "raw_json": json.dumps({"hrTimeInZone_2": 1800}),
            }
            for offset in (2, 10, 17, 24)
        ]
        trimp_acwr = compute_acwr(trimp_acts, today=today)
        self.assertGreater(trimp_acwr["acute_7d"], 0.0)
        self.assertEqual(trimp_acwr["ratio"], 1.0)
        self.assertEqual(trimp_acwr["status"], "optimal")

        # Readiness re-normalizes weights cleanly when HRV/RHR baselines are absent.
        baselines = {"medians_28d": {"hrv_last_night": None, "resting_hr": None}}
        readiness = compute_readiness(
            [{"date_iso": today.isoformat(), "sleep_score": 85, "body_battery_high": 90, "stress_avg": 20}],
            acts,
            today=today,
            baselines=baselines,
        )
        self.assertTrue(readiness["is_estimate"])
        self.assertIsNotNone(readiness["score"])
        self.assertEqual(sum(f["weight_pct"] for f in readiness["factors"]), 100)
        self.assertGreaterEqual(readiness["score"], 80)

    def test_weight_only_rows_refresh_meta_timezone_and_window_comparison(self) -> None:
        today = dt.date(2026, 12, 22)
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                # Core day on Dec 21 + newer weight-only row on Dec 22.
                upsert_daily_metric(conn, "2026-12-21", {"steps": 8000, "resting_hr": 51}, "2026-12-21T20:00:00Z")
                upsert_daily_metric(conn, "2026-12-22", {"weight_kg": 78.2}, "2026-12-22T08:00:00Z")
                upsert_daily_metric(conn, "2026-11-22", {"weight_kg": 79.0}, "2026-12-22T08:00:00Z")
                set_sync_state(conn, "last_sync_ok_at", "2026-12-22T08:00:00Z", "2026-12-22T08:00:00Z")
                conn.commit()

                # Explicit local today differs from UTC date boundary.
                snap = build_snapshot(
                    conn,
                    api_key_expires_at="2027-01-10",
                    stale_after_hours=6.0,
                    now=dt.datetime(2026, 12, 22, 10, 0, tzinfo=dt.UTC),
                    today=today,
                )
                self.assertEqual(snap["today"]["date_iso"], "2026-12-21")
                self.assertEqual(snap["today"]["steps"], 8000)
                self.assertEqual(snap["today"]["weight"]["value"], 78.2)
                self.assertEqual(snap["today"]["weight"]["delta_30d"], -0.8)
                self.assertEqual(snap["baselines"]["window_counts"]["days_7d"], 1)
                self.assertFalse(snap["meta"]["stale"])

                refreshed = refresh_snapshot_meta(
                    snap,
                    api_key_expires_at="2027-01-10",
                    stale_after_hours=6.0,
                    now=dt.datetime(2026, 12, 22, 18, 0, tzinfo=dt.UTC),
                    today=today,
                )
                self.assertTrue(refreshed["meta"]["stale"])
                self.assertEqual(refreshed["meta"]["stale_hours"], 10.0)
                self.assertTrue(refreshed["meta"]["api_key_warning"])
            finally:
                conn.close()

        # Custom window comparison (14d vs 60d).
        rows = []
        for off in range(60):
            day = today - dt.timedelta(days=off)
            rows.append(
                {
                    "date_iso": day.isoformat(),
                    "resting_hr": 50 if off < 14 else 54,
                    "hrv_last_night": 66.0 if off < 14 else 60.0,
                    "sleep_seconds": 28800 if off < 14 else 25200,
                }
            )
        comp = compute_window_comparison(rows, today=today, window_days=14, baseline_days=60)
        self.assertEqual(comp["window_days"], 14)
        self.assertEqual(comp["baseline_days"], 60)
        self.assertEqual(comp["window_count"], 14)
        self.assertEqual(comp["baseline_count"], 60)
        self.assertEqual(comp["rhr_delta"], -4.0)
        self.assertEqual(comp["sleep_delta_min"], 60.0)

    def test_enrich_activity_walk_run_route_shape_and_empty_fallback(self) -> None:
        stroll = enrich_activity(
            {
                "activity_id": "1",
                "activity_type": "walking",
                "distance_m": 4300.0,
                "duration_s": 9240.0,
                "elevation_gain_m": 12.0,
                "raw_json": json.dumps(
                    {
                        "movingDuration": 4800.0,
                        "elapsedDuration": 9240.0,
                        "averageSpeed": 0.9,
                        "hrTimeInZone_1": 900.0,
                        "hrTimeInZone_2": 100.0,
                        "steps": 5800,
                        "elevationLoss": 11.0,
                        "averageRunningCadenceInStepsPerMinute": 92.0,
                        "avgStrideLength": 0.74,
                        "waterEstimated": 320.0,
                        "startLatitude": 30.0000,
                        "startLongitude": -81.0000,
                        "endLatitude": 30.0005,
                        "endLongitude": -81.0004,
                    }
                ),
            }
        )
        self.assertEqual(stroll["effort_tag"], "Leisure stroll")
        self.assertEqual(stroll["route_shape"], "Loop")
        self.assertEqual(stroll["avg_speed_kmh"], 3.2)
        self.assertEqual(stroll["steps"], 5800)
        self.assertEqual(stroll["stride_length_cm"], 74.0)
        self.assertEqual(stroll["water_ml"], 320)
        self.assertEqual([z["label"] for z in stroll["hr_zones"]], ["Z1", "Z2"])
        self.assertEqual(stroll["hr_zones"][0]["pct"], 90)
        self.assertNotIn("raw_json", stroll)
        self.assertNotIn("startLatitude", stroll)

        brisk = enrich_activity(
            {
                "activity_id": "2",
                "activity_type": "walking",
                "distance_m": 3200.0,
                "duration_s": 2100.0,
                "elevation_gain_m": 10.0,
                "raw_json": json.dumps(
                    {
                        "movingDuration": 2050.0,
                        "elapsedDuration": 2100.0,
                        "averageSpeed": 1.5,
                        "startLatitude": 30.0000,
                        "startLongitude": -81.0000,
                        "endLatitude": 30.0250,
                        "endLongitude": -81.0000,
                    }
                ),
            }
        )
        self.assertEqual(brisk["effort_tag"], "Brisk walk")
        self.assertEqual(brisk["route_shape"], "Point-to-point")

        run = enrich_activity(
            {
                "activity_id": "3",
                "activity_type": "running",
                "distance_m": 8000.0,
                "duration_s": 2400.0,
                "elevation_gain_m": 35.0,
                "raw_json": json.dumps(
                    {
                        "movingDuration": 2380.0,
                        "elapsedDuration": 2400.0,
                        "averageSpeed": 3.33,
                        "trainingEffectLabel": "TEMPO",
                    }
                ),
            }
        )
        self.assertEqual(run["effort_tag"], "Tempo")
        self.assertIsNotNone(run["avg_pace_sec_per_km"])

        empty = enrich_activity({"activity_id": "4", "activity_type": "strength", "raw_json": "{}"})
        self.assertEqual(empty["hr_zones"], [])
        self.assertIsNone(empty["route_shape"])
        self.assertNotIn("raw_json", empty)

    def test_insights_signals_sleep_weight_fitness_and_cardio_load(self) -> None:
        today = dt.date(2026, 12, 22)
        rows = []
        for off in range(28):
            day = today - dt.timedelta(days=off)
            is_today = off == 0
            is_weekend = day.weekday() >= 5
            bed_h = 1 if is_weekend else 23
            bed_day = day if is_weekend else day - dt.timedelta(days=1)
            bed_ts = int(dt.datetime(bed_day.year, bed_day.month, bed_day.day, bed_h, 0, tzinfo=dt.UTC).timestamp() * 1000)
            wake_ts = bed_ts + (27000 + 1800) * 1000
            rows.append(
                {
                    "date_iso": day.isoformat(),
                    "steps": 10500 if off < 3 else 7000,
                    "step_goal": 10000,
                    "resting_hr": 58 if is_today else 50,
                    "hrv_last_night": 42.0 if is_today else 64.0,
                    "hrv_baseline_low": 54.0,
                    "hrv_baseline_upper": 72.0,
                    "respiration_avg": 17.0 if is_today else 14.0,
                    "spo2_min": 88 if is_today else 94,
                    "breathing_disruption": "MODERATE" if is_today else "NONE",
                    "sleep_seconds": 21600 if is_today else 27000,
                    "sleep_need_min": 480,
                    "next_sleep_need_min": 510,
                    "sleep_score": 68 if is_today else 84,
                    "sleep_avg_hr": 53.0 if is_today else 49.0,
                    "sleep_avg_stress": 30.0 if is_today else 16.0,
                    "sleep_awake_count": 3 if is_today else 1,
                    "sleep_nap_seconds": 1800 if is_today else 0,
                    "sleep_start_ts": bed_ts,
                    "sleep_end_ts": wake_ts,
                    "body_battery_high": 80,
                    "body_battery_charged": 55,
                    "body_battery_drained": 60,
                    "stress_rest_pct": 40.0,
                    "stress_high_pct": 12.0,
                    "hr_dip_pct": 15.0,
                    "intensity_moderate_min": 20,
                    "intensity_vigorous_min": 10,
                    "intensity_goal_min": 150,
                    "weight_kg": 79.0 - off * 0.05,
                }
            )

        hs = compute_health_signals(rows, today=today)
        self.assertEqual(hs["status"], "alert")
        self.assertEqual(hs["anomaly_count"], 5)
        spo2_sig = {s["key"]: s for s in hs["signals"]}["spo2_breathing"]
        self.assertEqual(spo2_sig["dips_7d"], 1)
        self.assertEqual(spo2_sig["nights_7d"], 7)
        for sig in hs["signals"]:
            self.assertIn("numeric_value", sig)
            self.assertIn("baseline_value", sig)
            self.assertIsNotNone(sig["numeric_value"])

        # Single flag with >2 available signals -> watch status + "1 flag · N normal".
        single_flag_rows = [dict(r) for r in rows]
        for r in single_flag_rows:
            if r["date_iso"] == today.isoformat():
                r["resting_hr"] = 52
                r["hrv_last_night"] = 62.0
                r["respiration_avg"] = 14.0
                r["sleep_avg_stress"] = 16.0
                r["breathing_disruption"] = "NONE"
                r["spo2_avg"] = 96.0
                r["spo2_min"] = 86
        hs_single = compute_health_signals(single_flag_rows, today=today)
        self.assertEqual(hs_single["anomaly_count"], 1)
        self.assertEqual(hs_single["status"], "watch")
        self.assertEqual(hs_single["label"], "1 flag · 5 normal")
        sf_signals = {s["key"]: s for s in hs_single["signals"]}
        sf_spo2 = sf_signals["spo2_breathing"]
        self.assertEqual(sf_spo2["value"], "avg 96% · min 86%")
        self.assertFalse(sf_spo2["severe"])
        self.assertIn("Avg 96% is normal", sf_spo2["note"])
        self.assertEqual(sf_signals["resting_hr"]["baseline_kind"], "avg")
        self.assertEqual(sf_signals["resting_hr"]["baseline"], "50 bpm")

        # Repeated brief SpO2 dips (85-89%) with healthy avg (>=95%) stay calm amber "watch".
        repeated_rows = [dict(r) for r in single_flag_rows]
        for r in repeated_rows:
            if r["date_iso"] == (today - dt.timedelta(days=1)).isoformat():
                r["spo2_min"] = 87
        hs_repeat = compute_health_signals(repeated_rows, today=today)
        self.assertEqual(hs_repeat["status"], "watch")
        self.assertEqual(hs_repeat["label"], "1 flag · 5 normal")
        rep_spo2 = {s["key"]: s for s in hs_repeat["signals"]}["spo2_breathing"]
        self.assertFalse(rep_spo2["severe"])
        self.assertIn("Avg 96% is normal", rep_spo2["note"])

        # True severe SpO2 triggers (low avg <94%, deep dip <85%, or breathing disruption) escalate to alert.
        for patch in (
            {"spo2_avg": 93.0, "spo2_min": 88},
            {"spo2_avg": 96.0, "spo2_min": 84},
            {"spo2_avg": 96.0, "spo2_min": 91, "breathing_disruption": "MODERATE"},
        ):
            sev_rows = [dict(r) for r in single_flag_rows]
            for r in sev_rows:
                if r["date_iso"] == today.isoformat():
                    r.update(patch)
            hs_sev = compute_health_signals(sev_rows, today=today)
            self.assertEqual(hs_sev["status"], "alert")
            sev_spo2 = {s["key"]: s for s in hs_sev["signals"]}["spo2_breathing"]
            self.assertTrue(sev_spo2["severe"])

        # User profile parsing (zero PII) & VO2 max classification.
        prof = parse_user_profile(
            {"userData": {"gender": "MALE", "height": 178.0, "birthDate": "1983-06-01", "displayName": "Redacted"}},
            today=dt.date(2026, 12, 23),
        )
        self.assertEqual(prof, {"gender": "male", "height_cm": 178.0, "age_years": 43})
        self.assertEqual(classify_vo2_max(42.7, gender="male", age_years=43), "Good")
        self.assertEqual(classify_vo2_max(53.0, gender="male", age_years=43), "Superior")
        self.assertIsNone(classify_vo2_max(42.7, gender=None, age_years=43))
        norms_good = vo2_max_norms(45.0, gender="male", age_years=35)
        self.assertEqual(
            norms_good,
            {
                "category": "Good",
                "gender": "male",
                "age_bracket": "30–39",
                "thresholds": {"fair": 38.0, "good": 43.0, "excellent": 49.0, "superior": 54.0},
                "next_category": "Excellent",
                "to_next": 4.0,
            },
        )
        norms_top = vo2_max_norms(55.0, gender="male", age_years=35)
        assert norms_top is not None
        self.assertEqual(norms_top["category"], "Superior")
        self.assertIsNone(norms_top["next_category"])
        self.assertIsNone(norms_top["to_next"])

        self.assertEqual(format_minutes_hm(696), "11h 36m")
        self.assertEqual(format_minutes_hm(-65, signed=True), "-1h 5m")
        self.assertEqual(format_minutes_hm(120), "2h")
        self.assertEqual(format_minutes_hm(45), "45m")

        si = compute_sleep_intelligence(rows, today=today)
        self.assertIsNotNone(si["sleep_debt_7d_min"])
        self.assertLess(si["sleep_debt_7d_min"], 0)
        self.assertIsNotNone(si["sleep_debt_nights"])
        self.assertLess(si["sleep_debt_nights"], 0)
        self.assertEqual(si["next_sleep_need_min"], 510)
        self.assertEqual(si["nap_min"], 30)
        self.assertGreater(si["social_jetlag_min"], 60)

        w = compute_weight_analytics(rows, today=today, goal_kg=76.0)
        assert w is not None
        self.assertEqual(w["goal_kg"], 76.0)
        self.assertAlmostEqual(w["to_goal_kg"], 3.0, places=1)
        self.assertIsNotNone(w["start_kg"])
        self.assertIsNotNone(w["progress_pct"])
        self.assertGreaterEqual(w["progress_pct"], 0.0)
        self.assertLessEqual(w["progress_pct"], 100.0)
        self.assertIsNotNone(w["ema_kg"])
        self.assertIsNotNone(w["weekly_rate_kg"])
        ema_series = compute_daily_weight_ema_series(rows)
        self.assertEqual(len(ema_series), len(rows))
        self.assertIn(today.isoformat(), ema_series)

        fa = parse_fitness_age_levers(
            {
                "chronologicalAge": 40,
                "fitnessAge": 36.5,
                "achievableFitnessAge": 33.0,
                "components": {
                    "bmi": {"value": 24.8, "targetValue": 23.0, "potentialAge": 35.0, "priority": 2, "stale": False},
                    "vigorousMinutesAvg": {"value": 40, "targetValue": 75, "potentialAge": 34.0, "priority": 1, "numOfWeeksForIm": 6, "stale": False},
                },
            }
        )
        assert fa is not None
        self.assertEqual(fa["chronological_age"], 40.0)
        self.assertEqual(fa["levers"][0]["key"], "vigorousMinutesAvg")
        self.assertEqual(fa["levers"][0]["num_weeks"], 6)

        fa_bf = parse_fitness_age_levers(
            {
                "chronologicalAge": 43,
                "fitnessAge": 42.0,
                "achievableFitnessAge": 37.1,
                "components": {
                    "bodyFat": {"value": 28.4, "targetValue": 18.0, "potentialAge": 39.5, "priority": 1, "stale": False},
                },
            }
        )
        assert fa_bf is not None
        self.assertEqual(fa_bf["levers"][0]["label"], "Body Fat %")

        bounds = parse_hr_zone_bounds(
            [{"sport": "DEFAULT", "zone1Floor": 95, "zone2Floor": 115, "zone3Floor": 135, "zone4Floor": 155, "zone5Floor": 172, "maxHeartRateUsed": 190}]
        )
        self.assertEqual(bounds[1], {"min": 95, "max": 114})
        self.assertEqual(bounds[5], {"min": 172, "max": 190})

        acts = [
            {
                "date_iso": (today - dt.timedelta(days=1)).isoformat(),
                "activity_type": "running",
                "distance_m": 6000.0,
                "duration_s": 1800.0,
                "avg_hr": 145.0,
                "training_load": 80.0,
                "raw_json": json.dumps({"hrTimeInZone_2": 1400, "hrTimeInZone_4": 400}),
            },
            {
                "date_iso": (today - dt.timedelta(days=3)).isoformat(),
                "activity_type": "running",
                "distance_m": 5000.0,
                "duration_s": 1600.0,
                "avg_hr": 140.0,
                "training_load": 60.0,
                "raw_json": json.dumps({"hrTimeInZone_1": 1200, "hrTimeInZone_3": 400}),
            },
            {
                "date_iso": (today - dt.timedelta(days=5)).isoformat(),
                "activity_type": "running",
                "distance_m": 5500.0,
                "duration_s": 1700.0,
                "avg_hr": 142.0,
                "training_load": 70.0,
                "raw_json": json.dumps({"hrTimeInZone_2": 1500, "hrTimeInZone_5": 200}),
            },
        ]
        cl = compute_cardio_and_load(rows, acts, today=today, hr_zone_bounds=bounds)
        self.assertIsNotNone(cl["cardio_efficiency"])
        self.assertEqual(cl["cardio_efficiency"]["sport"], "running")
        self.assertIsNotNone(cl["zone_mix_30d"])
        self.assertEqual(cl["zone_mix_30d"]["zones"][0]["min_bpm"], 95)
        self.assertIsNotNone(cl["monotony_7d"])
        self.assertIsNotNone(cl["strain_7d"])
        self.assertEqual(cl["streaks"]["step_goal_days"], 3)
        self.assertEqual(cl["stress_balance_7d"]["bb_net_7d"], -35)

    def test_snapshot_and_refresh_meta_use_user_tz_offset_across_utc_midnight(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                set_sync_state(conn, USER_TZ_OFFSET_KEY, "-300", "2026-12-23T01:00:00Z")
                set_sync_state(conn, "last_sync_ok_at", "2026-12-23T01:00:00Z", "2026-12-23T01:00:00Z")
                upsert_daily_metric(conn, "2026-12-22", {"steps": 7500}, "2026-12-23T01:00:00Z")
                conn.commit()

                # At 2026-12-23T02:00Z, user local time in UTC-05:00 is 2026-12-22 21:00.
                now_utc = dt.datetime(2026, 12, 23, 2, 0, tzinfo=dt.UTC)
                snap = build_snapshot(conn, api_key_expires_at="2027-01-21", now=now_utc)
                self.assertEqual(snap["meta"]["user_tz_offset_minutes"], -300)
                self.assertEqual(snap["meta"]["api_key_days_left"], 30)
                self.assertEqual(snap["today"]["date_iso"], "2026-12-22")

                refreshed = refresh_snapshot_meta(snap, now=now_utc)
                self.assertEqual(refreshed["meta"]["user_tz_offset_minutes"], -300)
                self.assertEqual(refreshed["meta"]["api_key_days_left"], 30)
            finally:
                conn.close()

    def test_build_system_status_reports_ok_and_issues(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                now_utc = dt.datetime(2026, 12, 23, 12, 0, tzinfo=dt.UTC)
                set_sync_state(conn, "last_sync_ok_at", "2026-12-23T11:30:00Z", "2026-12-23T11:30:00Z")
                set_sync_state(conn, "last_attempt_at", "2026-12-23T11:30:00Z", "2026-12-23T11:30:00Z")
                set_sync_state(conn, "last_error", "", "2026-12-23T11:30:00Z")
                insert_service_event(
                    conn,
                    ts_utc="2026-12-23T11:30:00Z",
                    source="sync",
                    level="info",
                    event="sync_ok",
                    message="Synced OK",
                )
                conn.commit()

                ok_status = build_system_status(conn, api_key_expires_at="2027-06-01", now=now_utc)
                self.assertEqual(ok_status["overall_status"], "ok")
                self.assertEqual(ok_status["issues"], [])
                self.assertEqual(ok_status["counts"]["service_events"], 1)
                self.assertEqual(len(ok_status["recent_events"]), 1)

                # Trigger expired key, sync error, silent sync, and failed LLM run.
                set_sync_state(conn, "last_attempt_at", "2026-12-23T06:00:00Z", "2026-12-23T06:00:00Z")
                set_sync_state(conn, "last_error", "HttpError: 401", "2026-12-23T06:00:00Z")
                insert_llm_run(
                    conn,
                    created_at="2026-12-23T07:00:00Z",
                    window_days=14,
                    provider="openrouter",
                    model="deepseek/test",
                    prompt_hash="abc",
                    input_tokens=10,
                    output_tokens=0,
                    cost_usd=None,
                    latency_ms=100,
                    summary_json=None,
                    status="error",
                    error_text="HTTP 502",
                )
                conn.commit()

                bad_status = build_system_status(conn, api_key_expires_at="2026-12-20", now=now_utc)
                self.assertEqual(bad_status["overall_status"], "error")
                codes = {item["code"] for item in bad_status["issues"]}
                self.assertTrue(
                    {"api_key_expired", "last_sync_failed", "sync_silent", "last_llm_failed"}.issubset(codes)
                )
                self.assertTrue(bad_status["api_key"]["expired"])
            finally:
                conn.close()

    def test_daytime_only_coverage_health_signals_and_readiness(self) -> None:
        today = dt.date(2026, 12, 23)
        daily_rows = [
            {
                "date_iso": (today - dt.timedelta(days=off)).isoformat(),
                "steps": 8500,
                "resting_hr": 56,
                "body_battery_high": 82,
                "body_battery_latest": 55,
                "stress_avg": 24,
            }
            for off in range(30)
        ]
        acts = [{"date_iso": (today - dt.timedelta(days=1)).isoformat(), "training_load": 55.0}]

        cov = compute_data_coverage(daily_rows, [], acts, today=today)
        self.assertEqual(cov["wear_pattern"], "daytime_only")
        self.assertFalse(cov["domains"]["sleep"]["available"])
        self.assertFalse(cov["domains"]["hrv"]["available"])
        self.assertTrue(cov["domains"]["resting_hr"]["available"])
        self.assertIn("sleep", cov["unavailable_domains"])
        self.assertIn("hrv", cov["unavailable_domains"])

        hs = compute_health_signals(daily_rows, today=today)
        self.assertEqual(hs["available_count"], 1)
        self.assertEqual(hs["total_count"], 6)
        self.assertEqual(hs["status"], "ok")
        self.assertEqual(hs["label"], "1/6 vitals normal")
        by_key = {s["key"]: s for s in hs["signals"]}
        self.assertEqual(by_key["resting_hr"]["status"], "ok")
        for key in ("hrv", "respiration", "spo2_breathing", "sleep_stress"):
            self.assertEqual(by_key[key]["status"], "no_data")

        # Single available signal flagged -> watch (not "All mostly normal").
        flagged_rows = [dict(r) for r in daily_rows]
        flagged_rows[0]["resting_hr"] = 62
        hs_flagged = compute_health_signals(flagged_rows, today=today)
        self.assertEqual(hs_flagged["status"], "watch")
        self.assertEqual(hs_flagged["label"], "1/1 flagged")

        # Zero available signals -> no_data.
        empty_hs = compute_health_signals(
            [{"date_iso": today.isoformat(), "steps": 5000}],
            today=today,
        )
        self.assertEqual(empty_hs["status"], "no_data")
        self.assertEqual(empty_hs["available_count"], 0)
        self.assertEqual(empty_hs["label"], "No vitals data")

        # 3-day overnight fallback: last night worn 2 days ago surfaces with is_stale=True & as_of_date.
        worn_2d = (today - dt.timedelta(days=2)).isoformat()
        sparse_rows = [
            {
                "date_iso": worn_2d,
                "steps": 6000,
                "resting_hr": 58,
                "hrv_last_night": 35.0,
                "hrv_baseline_low": 30.0,
                "hrv_baseline_upper": 45.0,
                "spo2_avg": 97.0,
                "spo2_min": 92,
                "sleep_avg_stress": 18.0,
                "hr_dip_pct": 12.5,
            },
            {"date_iso": today.isoformat(), "steps": 7000, "resting_hr": 59},
        ]
        hs_2d = compute_health_signals(sparse_rows, today=today)
        by_2d = {s["key"]: s for s in hs_2d["signals"]}
        for k in ("hrv", "spo2_breathing", "sleep_stress", "hr_dip"):
            self.assertEqual(by_2d[k]["status"], "ok")
            self.assertTrue(by_2d[k]["is_stale"])
            self.assertEqual(by_2d[k]["as_of_date"], worn_2d)

        # Older than 3 days (4d ago) -> stays no_data so UI hides those overnight cards.
        worn_4d = (today - dt.timedelta(days=4)).isoformat()
        stale_rows = [
            {**sparse_rows[0], "date_iso": worn_4d},
            {"date_iso": today.isoformat(), "steps": 7000, "resting_hr": 59},
        ]
        hs_4d = compute_health_signals(stale_rows, today=today)
        by_4d = {s["key"]: s for s in hs_4d["signals"]}
        for k in ("hrv", "spo2_breathing", "sleep_stress", "hr_dip"):
            self.assertEqual(by_4d[k]["status"], "no_data")

        # Daytime-only readiness -> 45% coverage (RHR 15 + BB/stress 20 + 3d load 10), partial confidence.
        baselines = compute_baselines(daily_rows, today=today)
        readiness = compute_readiness(daily_rows, acts, today=today, baselines=baselines)
        self.assertIsNotNone(readiness["score"])
        self.assertEqual(readiness["coverage_pct"], 45)
        self.assertEqual(readiness["confidence"], "partial")
        self.assertIn("Sleep score & duration", readiness["missing_factors"])
        self.assertIn("HRV vs 28d baseline", readiness["missing_factors"])

        # Load-only row (no physiological signals) -> score must be None.
        load_only = compute_readiness(
            [{"date_iso": today.isoformat(), "steps": 4000}],
            acts,
            today=today,
            baselines={"medians_28d": {}},
        )
        self.assertIsNone(load_only["score"])
        self.assertEqual(load_only["confidence"], "none")
        self.assertEqual(load_only["label"], "Insufficient data")

        # Snapshot includes insights.data_coverage.
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                upsert_daily_metric(
                    conn,
                    today.isoformat(),
                    {"steps": 8500, "resting_hr": 56, "body_battery_high": 82, "stress_avg": 24},
                    "2026-12-23T12:00:00Z",
                )
                conn.commit()
                snap = build_snapshot(conn, today=today)
                self.assertEqual(snap["insights"]["data_coverage"]["wear_pattern"], "daytime_only")
            finally:
                conn.close()

    def test_phase2_pmc_trimp_hr_profile_and_activity_metrics(self) -> None:
        today = dt.date(2026, 12, 23)

        # parse_hr_profile keeps max_hr_used, lthr_used, and training_method
        profile = parse_hr_profile(
            [
                {
                    "sport": "DEFAULT",
                    "trainingMethod": "HR_MAX",
                    "maxHeartRateUsed": 199,
                    "lactateThresholdHeartRateUsed": 169,
                    "zone1Floor": 100,
                    "zone2Floor": 120,
                    "zone3Floor": 140,
                    "zone4Floor": 160,
                    "zone5Floor": 180,
                }
            ]
        )
        self.assertEqual(profile["max_hr_used"], 199)
        self.assertEqual(profile["lthr_used"], 169)
        self.assertEqual(profile["training_method"], "HR_MAX")
        self.assertEqual(profile["zones"][2], {"min": 120, "max": 139})

        # TRIMP fallback when training_load is missing
        self.assertEqual(compute_activity_load({"training_load": 80.0}), (80.0, "garmin_load"))
        fb_load, fb_src = compute_activity_load({"raw_json": json.dumps({"hrTimeInZone_2": 2700.0})})
        self.assertEqual(fb_src, "trimp_fallback")
        self.assertEqual(fb_load, 45.0)

        # Warm-up thresholds: <7d insufficient, 14d atl_only, 35d warming_up, 50d high
        short_acts = [{"date_iso": (today - dt.timedelta(days=3)).isoformat(), "training_load": 60.0}]
        pmc_short = compute_pmc(short_acts, today=today)
        self.assertEqual(pmc_short["confidence"], "insufficient_data")
        self.assertIsNone(pmc_short["atl"])
        self.assertIsNone(pmc_short["ctl"])

        mid_acts = [
            {"date_iso": (today - dt.timedelta(days=13)).isoformat(), "training_load": 70.0},
            {"date_iso": (today - dt.timedelta(days=2)).isoformat(), "training_load": 90.0},
        ]
        pmc_mid = compute_pmc(mid_acts, today=today)
        self.assertEqual(pmc_mid["confidence"], "atl_only")
        self.assertIsNotNone(pmc_mid["atl"])
        self.assertIsNone(pmc_mid["ctl"])

        warm_acts = [{"date_iso": (today - dt.timedelta(days=off)).isoformat(), "training_load": 60.0} for off in range(1, 36, 2)]
        pmc_warm = compute_pmc(warm_acts, today=today)
        self.assertEqual(pmc_warm["confidence"], "warming_up")
        self.assertIsNotNone(pmc_warm["ctl"])
        self.assertIsNotNone(pmc_warm["ramp_rate_7d"])

        # Same-day TSB matches Fitness - Fatigue exactly, and load_ratio / ramp_rate_pct are populated.
        base_acts = [
            {"date_iso": (today - dt.timedelta(days=off)).isoformat(), "training_load": 50.0 if off % 2 == 0 else 0.0}
            for off in range(1, 51)
        ]
        pmc_before = compute_pmc(base_acts, today=today)
        pmc_after = compute_pmc([*base_acts, {"date_iso": today.isoformat(), "training_load": 250.0}], today=today)
        self.assertEqual(pmc_before["confidence"], "high")
        self.assertEqual(pmc_before["tsb"], round(pmc_before["ctl"] - pmc_before["atl"], 1))
        self.assertEqual(pmc_after["tsb"], round(pmc_after["ctl"] - pmc_after["atl"], 1))
        self.assertIsNotNone(pmc_before["load_ratio"])
        self.assertIsNotNone(pmc_before["ramp_rate_pct"])
        self.assertGreater(pmc_after["atl"], pmc_before["atl"])
        self.assertGreater(pmc_after["ctl"], pmc_before["ctl"])
        self.assertLess(pmc_after["tsb"], pmc_before["tsb"])

        series = compute_daily_pmc_series(base_acts, [(today - dt.timedelta(days=1)).isoformat(), today.isoformat()])
        self.assertEqual(series[today.isoformat()]["tsb"], pmc_before["tsb"])

        # Activity enrichment: relative_effort, net_active_kcal, gap_distance_m, vam_m_per_h, watch_strength_summary
        walk = enrich_activity(
            {
                "activity_id": "w1",
                "activity_type": "walking",
                "distance_m": 4000.0,
                "duration_s": 3600.0,
                "calories": 350.0,
                "elevation_gain_m": 120.0,
                "raw_json": json.dumps(
                    {
                        "bmrCalories": 80.0,
                        "movingDuration": 3600.0,
                        "hrTimeInZone_1": 1800.0,
                        "hrTimeInZone_2": 1800.0,
                    }
                ),
            }
        )
        self.assertEqual(walk["relative_effort"], 45)
        self.assertEqual(walk["net_active_kcal"], 270.0)
        self.assertEqual(walk["gap_distance_m"], 5200.0)
        self.assertEqual(walk["vam_m_per_h"], 120.0)
        self.assertIsNone(walk["watch_strength_summary"])

        strength = enrich_activity(
            {
                "activity_id": "s1",
                "activity_type": "strength_training",
                "duration_s": 2400.0,
                "calories": 260.0,
                "raw_json": json.dumps(
                    {
                        "bmrCalories": 60.0,
                        "totalSets": 15,
                        "activeSets": 12,
                        "totalReps": 120,
                        "summarizedExerciseSets": [
                            {"category": "BENCH_PRESS", "sets": 4},
                            {"category": "UNKNOWN", "sets": 2},
                            {"category": "ROW", "sets": 4},
                        ],
                    }
                ),
            }
        )
        self.assertEqual(strength["net_active_kcal"], 200.0)
        self.assertEqual(
            strength["watch_strength_summary"],
            {
                "total_sets": 15,
                "active_sets": 12,
                "total_reps": 120,
                "categories": ["BENCH_PRESS", "ROW"],
                "is_estimated_by_watch": True,
            },
        )

    def test_phase3_tdee_weight_eta_sleep_fallback_and_bb_drivers(self) -> None:
        today = dt.date(2026, 12, 23)

        # Partial `today` (wear_hours=6, total_kcal=800) must be excluded from TDEE median.
        rows = []
        for off in range(14, -1, -1):
            day = today - dt.timedelta(days=off)
            is_today = off == 0
            rows.append(
                {
                    "date_iso": day.isoformat(),
                    "steps": 8000,
                    "weight_kg": 80.0 - (14 - off) * 0.08 if off % 3 == 0 else None,
                    "total_kcal": 800.0 if is_today else 2400.0,
                    "wear_hours": 6.0 if is_today else 22.0,
                    "sleep_seconds": None if is_today else 25200,
                    "sleep_score": None if is_today else 72,
                    "sleep_need_min": None if is_today else 480,
                    "sleep_need_factors_json": None
                    if is_today
                    else json.dumps(
                        {
                            "feedback": "INCREASED",
                            "hrv_adjustment": "INCREASING",
                            "sleep_history_adjustment": "INCREASING_LOW_QUALITY",
                            "training_feedback": "NO_CHANGE",
                            "nap_adjustment": "NO_CHANGE",
                        }
                    ),
                    "sleep_score_qualifiers_json": None
                    if is_today
                    else json.dumps({"rem": "POOR", "deep": "FAIR", "stress": "EXCELLENT"}),
                    "bb_events_json": json.dumps(
                        [
                            {"type": "SLEEP", "impact": 50, "duration_min": 420, "feedback": "NONE"},
                            {"type": "ACTIVITY", "impact": -15, "duration_min": 45, "feedback": "EASY_AEROBIC_BASE"},
                        ]
                    ),
                }
            )

        w_on_track = compute_weight_analytics(rows, today=today, goal_kg=75.0)
        assert w_on_track is not None
        self.assertEqual(w_on_track["tdee_7d_median"], 2400)
        self.assertEqual(w_on_track["tdee_days_7d"], 7)
        self.assertIsNotNone(w_on_track["implied_daily_kcal_delta"])
        self.assertLess(w_on_track["implied_daily_kcal_delta"], 0)
        self.assertEqual(w_on_track["eta_status"], "on_track")
        self.assertGreater(w_on_track["eta_days"], 0)
        self.assertIsNotNone(w_on_track["eta_date"])

        # Reached, stalled, moving_away, and insufficient_data ETA states
        w_reached = compute_weight_analytics(rows, today=today, goal_kg=w_on_track["value"])
        assert w_reached is not None
        self.assertEqual(w_reached["eta_status"], "reached")
        self.assertEqual(w_reached["eta_days"], 0)

        w_away = compute_weight_analytics(rows, today=today, goal_kg=85.0)
        assert w_away is not None
        self.assertEqual(w_away["eta_status"], "moving_away")
        self.assertIsNone(w_away["eta_days"])

        flat_rows = [
            {"date_iso": (today - dt.timedelta(days=off)).isoformat(), "weight_kg": 80.0}
            for off in (14, 7, 0)
        ]
        w_stalled = compute_weight_analytics(flat_rows, today=today, goal_kg=75.0)
        assert w_stalled is not None
        self.assertEqual(w_stalled["eta_status"], "stalled")

        w_insuff = compute_weight_analytics(flat_rows[:2], today=today, goal_kg=75.0)
        assert w_insuff is not None
        self.assertEqual(w_insuff["eta_status"], "insufficient_data")

        # Late-sync sleep fallback: today has no sleep -> falls back to yesterday with is_stale_sleep=True
        si = compute_sleep_intelligence(rows, today=today)
        self.assertTrue(si["is_stale_sleep"])
        self.assertEqual(si["as_of_date"], (today - dt.timedelta(days=1)).isoformat())
        self.assertEqual(si["sleep_need_feedback"], "INCREASED")
        self.assertEqual(si["sleep_need_drivers"], ["hrv_dip", "sleep_low_quality"])
        # Only POOR components are flagged as weak (FAIR deep is excluded).
        self.assertEqual(si["weak_components"], ["rem"])

        # Stress rated POOR must still be suppressed when sleep_avg_stress <= 25.
        calm_rows = [dict(r) for r in rows]
        calm_rows[-2]["sleep_avg_stress"] = 21.0
        calm_rows[-2]["sleep_score_qualifiers_json"] = json.dumps({"stress": "POOR", "rem": "POOR"})
        calm_rows[-2]["deep_sleep_seconds"] = 3600
        calm_rows[-2]["rem_sleep_seconds"] = 3600
        calm_rows[-2]["light_sleep_seconds"] = 18000
        si_calm = compute_sleep_intelligence(calm_rows, today=today)
        self.assertEqual(si_calm["weak_components"], ["rem"])
        self.assertEqual(si_calm["deep_pct"], 14)
        self.assertEqual(si_calm["rem_pct"], 14)
        self.assertEqual(si_calm["light_pct"], 71)

        # Low-volume positive TSB must report "light" instead of misleading "optimal".
        light_acts = [
            {"date_iso": (today - dt.timedelta(days=off)).isoformat(), "training_load": 10.0}
            for off in range(5, 55, 2)
        ]
        self.assertEqual(compute_pmc(light_acts, today=today)["form_status"], "light")

        # Body battery drivers summary across 7 completed days (today excluded)
        cl = compute_cardio_and_load(rows, [], today=today)
        bb = cl["bb_drivers_7d"]
        self.assertIsNotNone(bb)
        self.assertEqual(bb["days_counted"], 6)
        self.assertEqual(bb["by_type"]["SLEEP"]["total_impact"], 300)
        self.assertEqual(bb["by_type"]["ACTIVITY"]["total_impact"], -90)

    def test_phase4_nocturnal_hr_dip_nadir_tz_and_spike_filter(self) -> None:
        # Sleep window in UTC: 05:00 -> 13:00 (8h = 28800s).
        # Local UTC-5 representation: 00:00 -> 08:00.
        sleep_start_utc = dt.datetime(2026, 12, 22, 5, 0, tzinfo=dt.UTC)
        sleep_end_utc = dt.datetime(2026, 12, 22, 13, 0, tzinfo=dt.UTC)
        sleep_start_local_ms = int((sleep_start_utc - dt.timedelta(hours=5)).timestamp() * 1000)
        sleep_end_local_ms = int((sleep_end_utc - dt.timedelta(hours=5)).timestamp() * 1000)

        hr_values = []
        # 240 sleep samples (every 2 min): steady 56 bpm, lowest sustained valley around 25% of sleep (07:00 UTC)
        for i in range(240):
            ts_ms = int((sleep_start_utc + dt.timedelta(minutes=2 * i)).timestamp() * 1000)
            if 55 <= i <= 65:
                bpm = 48
            elif i == 180:
                bpm = 35  # single sensor glitch — must be smoothed out by 5-point rolling median!
            else:
                bpm = 56
            hr_values.append([ts_ms, bpm])
        # 300 daytime samples (every 2 min): steady 70 bpm
        for i in range(300):
            ts_ms = int((sleep_end_utc + dt.timedelta(minutes=2 * i)).timestamp() * 1000)
            hr_values.append([ts_ms, 70])

        metrics = compute_nocturnal_hr_metrics(
            hr_values,
            sleep_start_local_ms,
            sleep_end_local_ms,
            tz_offset_minutes=-300,
            sleep_timestamps_are_local=True,
        )
        # (70 - 56) / 70 * 100 = 20.0%
        self.assertEqual(metrics["hr_dip_pct"], 20.0)
        self.assertIsNotNone(metrics["hr_nadir_ts"])
        # Nadir should land near the sustained 48 bpm valley (~25% into sleep), NOT the glitch at 75%!
        self.assertGreaterEqual(metrics["hr_nadir_offset_pct"], 0.2)
        self.assertLessEqual(metrics["hr_nadir_offset_pct"], 0.3)

        # Partial morning today (< 120 daytime samples): nadir is populated, hr_dip_pct is None.
        morning_only = hr_values[: 240 + 40]
        partial = compute_nocturnal_hr_metrics(
            morning_only,
            sleep_start_local_ms,
            sleep_end_local_ms,
            tz_offset_minutes=-300,
            sleep_timestamps_are_local=True,
        )
        self.assertIsNone(partial["hr_dip_pct"])
        self.assertIsNotNone(partial["hr_nadir_offset_pct"])

        # Health signal flags shallow dip < 10%.
        hs = compute_health_signals(
            [{"date_iso": "2026-12-22", "resting_hr": 52, "hr_dip_pct": 6.5}],
            today=dt.date(2026, 12, 22),
        )
        hr_dip_sig = next(s for s in hs["signals"] if s["key"] == "hr_dip")
        self.assertEqual(hr_dip_sig["status"], "flagged")

        # Overnight HR curve sparkline: 15-min median buckets, local HH:MM labels, nadir BPM & time
        curve = build_nocturnal_hr_curve(
            hr_values,
            sleep_start_local_ms,
            sleep_end_local_ms,
            tz_offset_minutes=-300,
            sleep_timestamps_are_local=True,
        )
        assert curve is not None
        self.assertEqual(curve["bed_time"], "00:00")
        self.assertEqual(curve["wake_time"], "08:00")
        self.assertEqual(curve["min_bpm"], 48)
        self.assertEqual(curve["status"], "early")
        self.assertGreaterEqual(len(curve["points"]), 20)
        self.assertIsNone(build_nocturnal_hr_curve(hr_values[:10], sleep_start_local_ms, sleep_end_local_ms))

    def test_snapshot_user_profile_env_overrides(self) -> None:
        today = dt.date(2026, 12, 23)
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                upsert_vo2_max(
                    conn,
                    today.isoformat(),
                    {"vo2_max_generic": 45.0, "vo2_max_running": 45.0},
                    "daily_vo2_max",
                    "2026-12-23T12:00:00Z",
                )
                upsert_daily_metric(
                    conn,
                    today.isoformat(),
                    {"weight_kg": 81.0},
                    "2026-12-23T12:00:00Z",
                )
                set_sync_state(conn, "weight_goal_kg", "72.0", "2026-12-23T12:00:00Z")
                conn.commit()

                # No raw user_profile snapshot: overrides populate profile and VO2 max category.
                snap_no_raw = build_snapshot(
                    conn,
                    today=today,
                    user_gender="male",
                    user_birth_year=1991,
                    user_height_cm=180.0,
                )
                self.assertEqual(
                    snap_no_raw["insights"]["user_profile"],
                    {"gender": "male", "height_cm": 180.0, "age_years": 35},
                )
                self.assertEqual(
                    snap_no_raw["today"]["vo2_max"]["category"],
                    classify_vo2_max(45.0, gender="male", age_years=35),
                )
                self.assertEqual(snap_no_raw["today"]["vo2_max"]["norms"]["category"], "Good")
                # BMI, goal BMI, Mifflin-St Jeor BMR, and Tanaka max HR fallback
                self.assertEqual(snap_no_raw["today"]["weight"]["bmi"], 25.0)
                self.assertEqual(snap_no_raw["today"]["weight"]["goal_bmi"], 22.2)
                self.assertEqual(
                    snap_no_raw["today"]["weight"]["bmr_est_kcal"],
                    int(round(10.0 * 81.0 + 6.25 * 180.0 - 5.0 * 35 + 5.0)),
                )
                self.assertEqual(snap_no_raw["insights"]["hr_profile"]["max_hr_used"], int(round(208.0 - 0.7 * 35)))
                self.assertEqual(snap_no_raw["insights"]["hr_profile"]["max_hr_source"], "tanaka_est")

                # With raw user_profile snapshot: partial override preserves unoverridden fields.
                conn.execute(
                    """
                    INSERT INTO raw_snapshots (endpoint, date_iso, fetched_at, payload_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        "user_profile",
                        today.isoformat(),
                        "2026-12-23T12:00:00Z",
                        json.dumps({"userData": {"gender": "FEMALE", "height": 165.0, "birthDate": "1990-01-01"}}),
                    ),
                )
                conn.commit()
                snap_partial = build_snapshot(conn, today=today, user_birth_year=1986)
                self.assertEqual(
                    snap_partial["insights"]["user_profile"],
                    {"gender": "female", "height_cm": 165.0, "age_years": 40},
                )
                self.assertEqual(
                    snap_partial["today"]["vo2_max"]["category"],
                    classify_vo2_max(45.0, gender="female", age_years=40),
                )
            finally:
                conn.close()

    def test_compute_daily_load_target_scales_and_handles_sparse_history(self) -> None:
        today = dt.date(2026, 12, 24)
        self.assertIsNone(compute_daily_load_target([], [], None, None, today=today))

        daily_rows = [
            {
                "date_iso": (today - dt.timedelta(days=i)).isoformat(),
                "sleep_score": 82,
                "hrv_last_night": 60.0,
                "resting_hr": 50,
                "body_battery_high": 90,
                "body_battery_low": 35,
                "stress_avg": 22,
                "sleep_seconds": 8 * 3600,
            }
            for i in range(14, -1, -1)
        ]
        acts = [
            {
                "date_iso": (today - dt.timedelta(days=i)).isoformat(),
                "training_load": 40.0,
                "duration_s": 2400.0,
            }
            for i in range(1, 15, 2)
        ]
        acts.append({"date_iso": today.isoformat(), "training_load": 45.0, "duration_s": 2400.0})

        rec = compute_daily_load_target(daily_rows, acts, {"score": 38}, {"ctl": 40.0}, today=today)
        assert rec is not None
        self.assertEqual(rec["band_label"], "Recovery day")
        self.assertEqual(rec["min_load"], 0)
        self.assertEqual(rec["status"], "over")

        steady = compute_daily_load_target(daily_rows, acts, {"score": 60}, {"ctl": 40.0}, today=today)
        assert steady is not None
        self.assertEqual(steady["band_label"], "Steady day")
        self.assertEqual(steady["status"], "on_target")
        self.assertGreater(steady["tracked_days_7d"], 0)

        push = compute_daily_load_target(daily_rows, acts, {"score": 88}, {"ctl": 40.0}, today=today)
        assert push is not None
        self.assertEqual(push["band_label"], "Push day")
        self.assertGreater(push["max_load"], steady["max_load"])

        # Low-volume week (~6.5 load/day) must NOT inflate target to 10-25/day or penalize rest days
        light_acts = [
            {"date_iso": (today - dt.timedelta(days=1)).isoformat(), "training_load": 6.0, "duration_s": 3000.0},
            {"date_iso": (today - dt.timedelta(days=3)).isoformat(), "training_load": 7.0, "duration_s": 2400.0},
            {"date_iso": (today - dt.timedelta(days=5)).isoformat(), "training_load": 8.0, "duration_s": 3600.0},
        ]
        light = compute_daily_load_target(daily_rows, light_acts, {"score": 60}, {"ctl": 6.5}, today=today)
        assert light is not None
        self.assertLessEqual(light["min_load"], 6)
        self.assertLessEqual(light["max_load"], 15)
        self.assertEqual(light["tracked_days_7d"], 3)
        self.assertEqual(light["days_on_target_7d"], 3)

        # 2-3x/week athlete: push-day target must align with workout-day load (~34-70), not calendar CTL (~10.5)
        mixed_acts = [
            {"date_iso": (today - dt.timedelta(days=2)).isoformat(), "activity_type": "running", "training_load": 58.0, "duration_s": 1260.0},
            {"date_iso": (today - dt.timedelta(days=5)).isoformat(), "activity_type": "floor_climbing", "training_load": 26.0, "duration_s": 660.0},
            {"date_iso": (today - dt.timedelta(days=9)).isoformat(), "activity_type": "strength_training", "training_load": 40.0, "duration_s": 2400.0},
            {"date_iso": (today - dt.timedelta(days=1)).isoformat(), "activity_type": "walking", "training_load": 4.0, "duration_s": 1800.0},
            {"date_iso": (today - dt.timedelta(days=3)).isoformat(), "activity_type": "casual_walking", "training_load": 4.0, "duration_s": 1500.0},
        ]
        mixed_push = compute_daily_load_target(daily_rows, mixed_acts, {"score": 88}, {"ctl": 10.5}, today=today)
        assert mixed_push is not None
        self.assertEqual(mixed_push["band_label"], "Push day")
        self.assertGreaterEqual(mixed_push["min_load"], 25)
        self.assertGreaterEqual(mixed_push["max_load"], 55)

    def test_build_day_energy_timeline_parses_raw_and_fallback(self) -> None:
        raw_list = [
            {
                "date": "2026-12-22",
                "bodyBatteryActivityEvent": [
                    {
                        "eventType": "ACTIVITY",
                        "eventStartTimeGmt": "2026-12-22T23:00:00.0",
                        "timezoneOffset": -18000000,
                        "durationInMilliseconds": 3000000,
                        "bodyBatteryImpact": -12,
                    },
                    {
                        "eventType": "SLEEP",
                        "eventStartTimeGmt": int(dt.datetime(2026, 12, 22, 5, 10, tzinfo=dt.UTC).timestamp() * 1000),
                        "timezoneOffset": -18000000,
                        "durationInMilliseconds": 28800000,
                        "bodyBatteryImpact": 64,
                    },
                ],
            },
            {"date": "2026-12-23", "bodyBatteryActivityEvent": []},
        ]
        tl = build_day_energy_timeline(raw_list, target_date_iso="2026-12-23", tz_offset_minutes=-300)
        assert tl is not None
        self.assertEqual(tl["as_of_date"], "2026-12-22")
        self.assertFalse(tl["is_today"])
        self.assertEqual([e["type"] for e in tl["events"]], ["SLEEP", "ACTIVITY"])
        self.assertEqual(tl["events"][0]["start_hhmm"], "00:10")
        self.assertEqual(tl["events"][0]["end_hhmm"], "08:10")
        self.assertEqual(tl["events"][0]["impact"], 64)
        self.assertEqual(tl["events"][1]["start_hhmm"], "18:00")
        self.assertEqual(tl["events"][1]["label"], "Workout")

        fb = build_day_energy_timeline(
            None,
            json.dumps([{"type": "STRESS", "duration_min": 45, "impact": -8}]),
            target_date_iso="2026-12-23",
            fallback_date_iso="2026-12-23",
        )
        assert fb is not None
        self.assertTrue(fb["is_today"])
        self.assertEqual(fb["events"][0]["label"], "High stress")
        self.assertIsNone(fb["events"][0]["start_hhmm"])
        self.assertIsNone(build_day_energy_timeline(None, None))

    def test_compute_sleep_schedule_7d_handles_midnight_wrap(self) -> None:
        today = dt.date(2026, 12, 24)
        self.assertIsNone(compute_sleep_schedule_7d([], None, today=today))

        def _local_ms(d: dt.date, hh: int, mm: int) -> int:
            return int(dt.datetime(d.year, d.month, d.day, hh, mm, tzinfo=dt.UTC).timestamp() * 1000)

        rows = [
            {
                "date_iso": (today - dt.timedelta(days=3)).isoformat(),
                "sleep_start_ts": _local_ms(today - dt.timedelta(days=4), 23, 30),
                "sleep_end_ts": _local_ms(today - dt.timedelta(days=3), 7, 30),
                "sleep_seconds": 8 * 3600,
            },
            {
                "date_iso": (today - dt.timedelta(days=2)).isoformat(),
                "sleep_start_ts": _local_ms(today - dt.timedelta(days=2), 1, 0),
                "sleep_end_ts": _local_ms(today - dt.timedelta(days=2), 8, 30),
                "sleep_seconds": 7 * 3600 + 30 * 60,
            },
            {
                "date_iso": (today - dt.timedelta(days=1)).isoformat(),
                "sleep_start_ts": _local_ms(today - dt.timedelta(days=2), 23, 45),
                "sleep_end_ts": _local_ms(today - dt.timedelta(days=1), 7, 30),
                "sleep_seconds": 7 * 3600 + 45 * 60,
            },
        ]
        sched = compute_sleep_schedule_7d(rows, {"next_sleep_need_min": 480}, today=today)
        assert sched is not None
        self.assertEqual(len(sched["nights"]), 3)
        self.assertEqual(sched["median_wake_hhmm"], "07:30")
        self.assertEqual(sched["suggested_bed_start_hhmm"], "23:15")
        self.assertEqual(sched["suggested_bed_end_hhmm"], "23:45")
        # Post-midnight night (01:00) sits to the right of pre-midnight night (23:30)
        self.assertGreater(sched["nights"][1]["left_pct"], sched["nights"][0]["left_pct"])

    def test_compute_activity_prs_gates_single_session_and_supports_all_sports(self) -> None:
        acts = [
            # Single cycling ride -> must NOT generate PRs yet
            {"activity_id": "c1", "date_iso": "2026-12-01", "activity_type": "cycling", "distance_m": 20000, "duration_s": 3600, "elevation_gain_m": 150},
            # Two running activities (including treadmill normalization)
            {"activity_id": "r1", "date_iso": "2026-12-02", "activity_type": "running", "distance_m": 5000, "duration_s": 1500, "elevation_gain_m": 30},
            {"activity_id": "r2", "date_iso": "2026-12-05", "activity_type": "treadmill_running", "distance_m": 6000, "duration_s": 1680, "elevation_gain_m": 10},
            # Two walking activities
            {"activity_id": "w1", "date_iso": "2026-12-03", "activity_type": "walking", "distance_m": 4000, "duration_s": 2400, "elevation_gain_m": 15},
            {"activity_id": "w2", "date_iso": "2026-12-04", "activity_type": "walking", "distance_m": 7500, "duration_s": 4200, "elevation_gain_m": 65},
            # Two floor climbing sessions
            {"activity_id": "f1", "date_iso": "2026-12-06", "activity_type": "floor_climbing", "distance_m": 0, "duration_s": 600, "elevation_gain_m": 80, "vam_m_per_h": 480},
            {"activity_id": "f2", "date_iso": "2026-12-08", "activity_type": "floor_climbing", "distance_m": 0, "duration_s": 720, "elevation_gain_m": 120, "vam_m_per_h": 600},
            # Strength training -> excluded
            {"activity_id": "s1", "date_iso": "2026-12-07", "activity_type": "strength_training", "distance_m": 0, "duration_s": 3000},
            {"activity_id": "s2", "date_iso": "2026-12-09", "activity_type": "strength_training", "distance_m": 0, "duration_s": 3200},
        ]
        prs = compute_activity_prs(acts)
        self.assertNotIn("cycling", prs["by_sport"])
        self.assertNotIn("strength_training", prs["by_sport"])
        self.assertIn("running", prs["by_sport"])
        self.assertIn("walking", prs["by_sport"])
        self.assertIn("floor_climbing", prs["by_sport"])
        self.assertIn("Longest walk", prs["pr_badges_by_activity"]["w2"])
        self.assertIn("Fastest pace (5K+)", prs["pr_badges_by_activity"]["r2"])
        self.assertIn("Biggest climb", prs["pr_badges_by_activity"]["f2"])

        # Cycling speed_10k PR uses moving_duration_s when present
        bike_prs = compute_activity_prs(
            [
                {"activity_id": "b1", "date_iso": "2026-12-01", "activity_type": "road_biking", "distance_m": 18300, "duration_s": 8340, "moving_duration_s": 5820, "elevation_gain_m": 120},
                {"activity_id": "b2", "date_iso": "2026-12-05", "activity_type": "cycling", "distance_m": 12000, "duration_s": 4000, "moving_duration_s": 3950, "elevation_gain_m": 60},
            ]
        )
        speed_pr = next(p for p in bike_prs["by_sport"]["cycling"] if p["key"] == "speed_10k")
        self.assertEqual(speed_pr["activity_id"], "b1")
        self.assertEqual(speed_pr["value"], "11.3 km/h")

    def test_enrich_activity_moving_speed_zone_sum_and_flat_noise_filters(self) -> None:
        # Paused cycling ride: averageSpeed reflects total time (7.9 km/h), moving speed is 11.3 km/h
        ride = enrich_activity(
            {
                "activity_id": "ride-1",
                "activity_type": "road_biking",
                "distance_m": 18300.0,
                "duration_s": 8340.0,
                "elevation_gain_m": 110.0,
                "training_load": 0.0,
                "raw_json": json.dumps(
                    {
                        "movingDuration": 5820.0,
                        "elapsedDuration": 8340.0,
                        "averageSpeed": 18300.0 / 8340.0,
                        # 38.6% + 23.6% + 37.8% -> naive round gives 39+24+38=101; largest remainder sums to 100
                        "hrTimeInZone_1": 386.0,
                        "hrTimeInZone_2": 236.0,
                        "hrTimeInZone_3": 378.0,
                    }
                ),
            }
        )
        self.assertEqual(ride["avg_speed_kmh"], 11.3)
        self.assertEqual(sum(z["pct"] for z in ride["hr_zones"]), 100)
        self.assertEqual(ride["load_source"], "trimp_fallback")
        self.assertIsNotNone(ride["effective_load"])

        # Flat short run suppresses GAP and VAM noise
        flat_run = enrich_activity(
            {
                "activity_id": "run-flat",
                "activity_type": "running",
                "distance_m": 3092.0,
                "duration_s": 1280.0,
                "elevation_gain_m": 25.0,
                "training_load": 58.0,
                "raw_json": json.dumps({"movingDuration": 1278.0, "elapsedDuration": 1280.0}),
            }
        )
        self.assertIsNone(flat_run["gap_distance_m"])
        self.assertIsNone(flat_run["vam_m_per_h"])
        self.assertEqual(flat_run["effective_load"], 58.0)
        self.assertEqual(flat_run["load_source"], "garmin_load")

        # Floor climbing keeps VAM even for small elevation gain
        climb = enrich_activity(
            {
                "activity_id": "climb-1",
                "activity_type": "floor_climbing",
                "distance_m": 0.0,
                "duration_s": 665.0,
                "elevation_gain_m": 40.0,
                "raw_json": json.dumps({"elapsedDuration": 665.0}),
            }
        )
        self.assertIsNotNone(climb["vam_m_per_h"])

    def test_compute_daily_status_all_enums_and_daytime_only(self) -> None:
        today = dt.date(2026, 12, 25)

        # Empty DB -> Moderate fallback (never falsely Push)
        empty_res = compute_daily_status([], {}, {}, {"status": "no_data"}, {}, {}, today=today)
        self.assertEqual(empty_res["status"], "Moderate")

        # Rest: alert vitals or high ACWR or very low sleep score
        rest_acwr = compute_daily_status(
            [{"date_iso": today.isoformat(), "sleep_score": 76, "stress_avg": 25}],
            {"ratio": 1.62},
            {"sleep_debt_7d_min": 0},
            {"status": "ok"},
            {"unavailable_domains": []},
            {"hrv_delta_pct": 0.0},
            today=today,
        )
        self.assertEqual(rest_acwr["status"], "Rest")
        self.assertEqual(rest_acwr["badge_tone"], "red")

        rest_debt = compute_daily_status(
            [{"date_iso": today.isoformat(), "sleep_score": 60, "hrv_status": "BALANCED", "stress_avg": 30}],
            {"ratio": 0.9},
            {"sleep_debt_7d_min": -600},
            {"status": "ok"},
            {"unavailable_domains": []},
            {"hrv_delta_pct": -2.0},
            today=today,
        )
        self.assertEqual(rest_debt["status"], "Rest")

        # Take it easy: moderate sleep debt or watch vital or elevated stress
        easy = compute_daily_status(
            [{"date_iso": today.isoformat(), "sleep_score": 75, "hrv_status": "BALANCED", "stress_avg": 28}],
            {"ratio": 0.72},
            {"sleep_debt_7d_min": -320},
            {"status": "ok"},
            {"unavailable_domains": []},
            {"hrv_delta_pct": 0.0},
            today=today,
        )
        self.assertEqual(easy["status"], "Take it easy")
        self.assertEqual(easy["badge_tone"], "yellow")

        # Push: clean recovery markers
        push = compute_daily_status(
            [{"date_iso": today.isoformat(), "sleep_score": 86, "hrv_status": "BALANCED", "stress_avg": 22}],
            {"ratio": 1.02},
            {"sleep_debt_7d_min": 20},
            {"status": "ok"},
            {"unavailable_domains": []},
            {"hrv_delta_pct": 4.0},
            today=today,
        )
        self.assertEqual(push["status"], "Push")
        self.assertEqual(push["badge_tone"], "green")

        # Moderate: mixed signals not triggering Take it easy or Push
        mod = compute_daily_status(
            [{"date_iso": today.isoformat(), "sleep_score": 74, "hrv_status": "BALANCED", "stress_avg": 32}],
            {"ratio": 1.20},
            {"sleep_debt_7d_min": -140},
            {"status": "ok"},
            {"unavailable_domains": []},
            {"hrv_delta_pct": -4.0},
            today=today,
        )
        self.assertEqual(mod["status"], "Moderate")
        self.assertEqual(mod["badge_tone"], "blue")

        # Daytime-only wear ignores unavailable sleep/hrv domains
        daytime = compute_daily_status(
            [{"date_iso": today.isoformat(), "sleep_score": 30, "hrv_status": "POOR", "stress_avg": 24}],
            {"ratio": 1.0},
            {"sleep_debt_7d_min": -900},
            {"status": "ok"},
            {"unavailable_domains": ["sleep", "hrv"]},
            {"hrv_delta_pct": -40.0},
            today=today,
        )
        self.assertEqual(daytime["status"], "Push")
        self.assertIsNone(daytime["inputs"]["sleep_score"])
        self.assertIsNone(daytime["inputs"]["sleep_debt_7d_min"])
        self.assertIsNone(daytime["inputs"]["hrv_status"])

        # Snapshot wires today.daily_status
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                upsert_daily_metric(
                    conn,
                    today.isoformat(),
                    {"sleep_score": 84, "hrv_status": "BALANCED", "stress_avg": 24, "steps": 6000},
                    "2026-12-25T12:00:00Z",
                )
                conn.commit()
                snap = build_snapshot(conn, today=today)
            finally:
                conn.close()
        self.assertIn("daily_status", snap["today"])
        self.assertIn(snap["today"]["daily_status"]["status"], ("Rest", "Take it easy", "Moderate", "Push"))

    def test_compute_activity_hrr_interpolation_cooldown_strength_and_midnight(self) -> None:
        end_dt = dt.datetime(2026, 12, 24, 23, 55, 0, tzinfo=dt.UTC)
        end_ms = int(end_dt.timestamp() * 1000)

        def _pt(offset_min: float, bpm: int) -> list[int]:
            return [int(end_ms + offset_min * 60_000), bpm]

        # Run ending near midnight, post points spill into next day (merged list)
        run_act = {
            "activity_id": "run-1",
            "date_iso": "2026-12-24",
            "activity_type": "running",
            "avg_hr": 152.0,
            "max_hr": 168.0,
            "raw_json": json.dumps({"endTimeGMT": "2026-12-24 23:55:00"}),
        }
        # Points at -1m=160, +1m=140, +3m=120 -> linear interp at +2m = 130 (drop = 30 -> Good)
        # +4m=115, +6m=105 -> interp at +5m = 110 (drop = 50)
        # Never <= resting(60)+35 -> threshold 100 bpm; +10m=96 drops <= 100 -> reached (calm_min=11.0 from -1m anchor)
        hr_vals = [
            _pt(-1, 160),
            _pt(1, 140),
            _pt(3, 120),
            _pt(4, 115),
            _pt(6, 105),
            _pt(10, 96),
            _pt(14, 92),
        ]
        hrr = compute_activity_hrr(run_act, hr_vals, resting_hr=60.0)
        assert hrr is not None
        self.assertEqual(hrr["hr_end"], 160)
        # Anchor is -1m (160 bpm), so exact +2m is +1m (140 bpm) -> 20 bpm (Fair),
        # and exact +5m is +4m (115 bpm) -> 45 bpm.
        self.assertEqual(hrr["hrr_2m_bpm"], 20)
        self.assertEqual(hrr["hrr_5m_bpm"], 45)
        self.assertEqual(hrr["rating"], "Fair")
        self.assertFalse(hrr["cooldown_detected"])
        self.assertEqual(hrr["calm_threshold_bpm"], 100)
        self.assertEqual(hrr["calm_status"], "reached")
        self.assertEqual(hrr["calm_min"], 11.0)

        # Staying above 100 bpm past +12m -> over_15m
        hr_vals_high = [_pt(-1, 160), _pt(1, 145), _pt(3, 130), _pt(6, 118), _pt(10, 110), _pt(14, 104)]
        hrr_high = compute_activity_hrr(run_act, hr_vals_high, resting_hr=59.0)
        assert hrr_high is not None
        self.assertEqual(hrr_high["calm_threshold_bpm"], 100)
        self.assertEqual(hrr_high["calm_status"], "over_15m")
        self.assertIsNone(hrr_high["calm_min"])

        # Higher resting HR lifts threshold above 100 (70 + 35 = 105)
        hrr_hi_rhr = compute_activity_hrr(run_act, hr_vals_high, resting_hr=70.0)
        assert hrr_hi_rhr is not None
        self.assertEqual(hrr_hi_rhr["calm_threshold_bpm"], 105)
        self.assertEqual(hrr_hi_rhr["calm_status"], "reached")

        # Gap > 4.5m around +2m -> hrr_2m_bpm is None (no bogus interpolation)
        gapped = [_pt(-1, 160), _pt(0.5, 145), _pt(6.0, 100)]
        hrr_gap = compute_activity_hrr(run_act, gapped, resting_hr=60.0)
        assert hrr_gap is not None
        self.assertIsNone(hrr_gap["hrr_2m_bpm"])

        # Non-training walking activity -> None even when max_hr >= 120
        walk_brisk = {
            "activity_id": "walk-2",
            "activity_type": "walking",
            "avg_hr": 96.0,
            "max_hr": 122.0,
            "raw_json": json.dumps({"endTimeGMT": "2026-12-24 23:55:00"}),
        }
        self.assertIsNone(compute_activity_hrr(walk_brisk, [_pt(-1, 98), _pt(1, 94), _pt(3, 90)], resting_hr=60.0))

        # Already calm at workout end (hr_end <= threshold) -> calm_status = already_calm, calm_min = None
        calm_run = {
            "activity_id": "run-calm",
            "date_iso": "2026-12-24",
            "activity_type": "running",
            "avg_hr": 135.0,
            "max_hr": 160.0,
            "raw_json": json.dumps({"endTimeGMT": "2026-12-24 23:55:00"}),
        }
        hrr_calm = compute_activity_hrr(calm_run, [_pt(-1, 99), _pt(1, 96), _pt(3, 92)], resting_hr=60.0)
        assert hrr_calm is not None
        self.assertEqual(hrr_calm["calm_status"], "already_calm")
        self.assertIsNone(hrr_calm["calm_min"])

        # Low-HR casual walk -> None
        walk = {
            "activity_id": "walk-1",
            "activity_type": "walking",
            "avg_hr": 85.0,
            "max_hr": 105.0,
            "raw_json": json.dumps({"endTimeGMT": "2026-12-24 23:55:00"}),
        }
        self.assertIsNone(compute_activity_hrr(walk, [_pt(-1, 95), _pt(1, 90), _pt(3, 85)]))

        # Cooldown detected (hr_end well below avg_hr - 10) -> suppresses Slow rating
        cd_vals = [_pt(-1, 118), _pt(1, 114), _pt(3, 110)]
        hrr_cd = compute_activity_hrr(run_act, cd_vals, resting_hr=60.0)
        assert hrr_cd is not None
        self.assertTrue(hrr_cd["cooldown_detected"])
        self.assertIsNone(hrr_cd["rating"])

        # Strength training -> no cardio HRR rating
        str_act = {
            "activity_id": "str-1",
            "activity_type": "strength_training",
            "avg_hr": 128.0,
            "max_hr": 158.0,
            "raw_json": json.dumps({"endTimeGMT": "2026-12-24 23:55:00"}),
        }
        hrr_str = compute_activity_hrr(str_act, [_pt(-1, 130), _pt(1, 122), _pt(3, 118)], resting_hr=60.0)
        assert hrr_str is not None
        self.assertTrue(hrr_str["is_strength"])
        self.assertIsNone(hrr_str["rating"])

        # Garmin 2m lag: peak lands at +0.8m (140 bpm) while -1.1m was 114 -> anchors to +0.8m
        lag_act = {
            "activity_id": "fc-1",
            "activity_type": "floor_climbing",
            "avg_hr": 112.0,
            "max_hr": 156.0,
            "raw_json": json.dumps({"endTimeGMT": "2026-12-24 23:55:00"}),
        }
        lag_vals = [_pt(-1.1, 114), _pt(0.8, 140), _pt(2.9, 119), _pt(4.8, 101), _pt(6.8, 93)]
        hrr_lag = compute_activity_hrr(lag_act, lag_vals, resting_hr=60.0)
        assert hrr_lag is not None
        self.assertEqual(hrr_lag["hr_end"], 140)
        self.assertGreaterEqual(hrr_lag["hrr_2m_bpm"], 20)
        self.assertEqual(hrr_lag["rating"], "Fair")

    def test_is_training_activity_hrr_summary_and_sport_context(self) -> None:
        today = dt.date(2026, 12, 25)
        self.assertFalse(is_training_activity({"activity_type": "walking", "training_load": 50}))
        self.assertFalse(is_training_activity({"activity_type": "hiking", "training_load": 10, "elevation_gain_m": 40, "max_hr": 110}))
        self.assertTrue(is_training_activity({"activity_type": "hiking", "training_load": 40, "elevation_gain_m": 250, "max_hr": 145}))
        self.assertTrue(is_training_activity({"activity_type": "running"}))

        acts = [
            {
                "activity_id": "r1",
                "date_iso": "2026-12-25",
                "activity_type": "running",
                "duration_s": 1500.0,
                "distance_m": 4000.0,
                "avg_pace_sec_per_km": 375,
                "cadence_spm": 162,
                "avg_hr": 153.0,
                "max_hr": 166.0,
                "hr_zones": {"easy_pct": 48.0, "hard_pct": 52.0},
                "hrr": {"hrr_2m_bpm": 28, "cooldown_detected": False},
            },
            {
                "activity_id": "r-cd",
                "date_iso": "2026-10-01",
                "activity_type": "running",
                "avg_hr": 148.0,
                "hrr": {"hrr_2m_bpm": 8, "cooldown_detected": True},
            },
            {
                "activity_id": "s1",
                "date_iso": "2026-12-20",
                "activity_type": "strength_training",
                "hrr": {"hrr_2m_bpm": 12, "cooldown_detected": False},
            },
            {
                "activity_id": "w1",
                "date_iso": "2026-12-25",
                "start_time_local": "2026-12-25 19:00:00",
                "activity_type": "walking",
                "hrr": {"hrr_2m_bpm": 20, "cooldown_detected": False},
            },
        ]
        summary = compute_sport_hrr_summary(acts)
        # Excludes cooldown and strength_training
        self.assertEqual(summary["running"]["count"], 1)
        self.assertEqual(summary["running"]["avg_2m_bpm"], 28)
        self.assertNotIn("strength_training", summary)

        # Previous run was 85d ago (>60d) -> first_in_archive; walking is ignored!
        ctx = compute_sport_context(acts, today=today, max_age_days=14)
        assert ctx is not None
        self.assertEqual(ctx["activity_id"], "r1")
        self.assertEqual(ctx["experience_stage"], "first_in_archive")
        self.assertEqual(ctx["days_since_prev"], 85)
        self.assertEqual(ctx["cadence_spm"], 162)

        # Explicit target_activity_id bypasses max_age_days for older sessions
        old_ctx = compute_sport_context(acts, today=today, max_age_days=14, target_activity_id="r-cd")
        assert old_ctx is not None
        self.assertEqual(old_ctx["activity_id"], "r-cd")
        self.assertIsNone(compute_sport_context(acts, today=today, target_activity_id="missing"))

    def test_sport_hrr_summary_rolling_median_and_trends(self) -> None:
        def _act(aid: str, date_iso: str, sport: str, drop: int, hr_end: int = 150, *, cooldown: bool = False) -> dict:
            return {
                "activity_id": aid,
                "date_iso": date_iso,
                "start_time_utc": f"{date_iso} 08:00:00",
                "activity_type": sport,
                "hrr": {"hrr_2m_bpm": drop, "hr_end": hr_end, "cooldown_detected": cooldown},
            }

        # Floor climbing improving with one low outlier in recent window (median resists outlier)
        improving_acts = [
            _act("f1", "2026-11-01", "floor_climbing", 18, 146),
            _act("f2", "2026-11-08", "floor_climbing", 20, 148),
            _act("f3", "2026-11-15", "floor_climbing", 19, 147),
            _act("f4", "2026-11-22", "floor_climbing", 26, 152),
            _act("f5", "2026-11-29", "floor_climbing", 12, 140),  # single outlier
            _act("f6", "2026-12-06", "floor_climbing", 28, 153),
            # Noise/ineligible records must be excluded
            _act("w1", "2026-12-07", "walking", 35, 110),
            _act("s1", "2026-12-08", "strength_training", 14, 130),
            _act("fc", "2026-12-09", "floor_climbing", 5, 105, cooldown=True),
            # Two running sessions (< 3) -> trend=None, building baseline advice
            _act("r1", "2026-12-10", "running", 22, 160),
            _act("r2", "2026-12-12", "treadmill_running", 24, 162),
        ]
        summary = compute_sport_hrr_summary(improving_acts)
        self.assertNotIn("walking", summary)
        self.assertNotIn("strength_training", summary)
        fc = summary["floor_climbing"]
        self.assertEqual(fc["count"], 6)
        self.assertEqual(fc["baseline_median_2m_bpm"], 19)
        self.assertEqual(fc["recent_median_2m_bpm"], 26)
        self.assertEqual(fc["delta_bpm"], 7)
        self.assertEqual(fc["trend"], "improving")
        self.assertEqual(fc["median_hr_end"], 148)
        self.assertIn("avg_2m_bpm", fc)
        self.assertIn("latest_2m_bpm", fc)

        self.assertIsNone(summary["running"]["trend"])
        self.assertEqual(summary["running"]["count"], 2)
        self.assertIsNone(summary["running"]["delta_bpm"])

        # Steady and slower classifications
        steady_acts = [
            _act("c1", "2026-11-01", "cycling", 24),
            _act("c2", "2026-11-08", "cycling", 25),
            _act("c3", "2026-11-15", "cycling", 26),
            _act("c4", "2026-11-22", "cycling", 25),
        ]
        self.assertEqual(compute_sport_hrr_summary(steady_acts)["cycling"]["trend"], "steady")

        slower_acts = [
            _act("c1", "2026-11-01", "cycling", 30),
            _act("c2", "2026-11-08", "cycling", 28),
            _act("c3", "2026-11-15", "cycling", 29),
            _act("c4", "2026-11-22", "cycling", 20),
            _act("c5", "2026-11-29", "cycling", 22),
            _act("c6", "2026-12-06", "cycling", 21),
        ]
        self.assertEqual(compute_sport_hrr_summary(slower_acts)["cycling"]["trend"], "slower")

        trends = compute_hrr_trends(improving_acts, today=dt.date(2026, 12, 15))
        self.assertEqual(trends["default_sport"], "running")  # most recent clean session
        self.assertEqual(trends["sports"][0]["sport"], "floor_climbing")  # highest count
        self.assertEqual(len(trends["sports"][0]["points"]), 6)
        self.assertEqual(trends["sports"][0]["points"][0]["rolling_2m_bpm"], 18.0)
        self.assertEqual(trends["sports"][0]["points"][-1]["rolling_2m_bpm"], 26.0)
        self.assertIn("trending up", trends["sports"][0]["advice"])
        running_entry = next(s for s in trends["sports"] if s["sport"] == "running")
        self.assertIn("1 more clean cardio session", running_entry["advice"])

        self.assertEqual(format_sport_label("kayaking_v2"), "Kayaking")
        self.assertEqual(format_sport_label("floor_climbing"), "Floor Climbing")
        kayak_trends = compute_hrr_trends(
            [_act("k1", "2026-12-10", "kayaking_v2", 24)],
            today=dt.date(2026, 12, 15),
        )
        self.assertEqual(kayak_trends["sports"][0]["label"], "Kayaking")

    def test_parse_activity_detail_watch_hrr_priority_and_deltas(self) -> None:
        from garmin_hub.analytics import compute_activity_detail_deltas, parse_activity_detail

        raw_detail = {
            "userProfileId": 9999999,
            "locationName": "SECRET HOME",
            "summaryDTO": {
                "recoveryHeartRate": 31,
                "minHR": 112,
                "averageTemperature": 14.3,
                "averageMovingSpeed": 2.8,
                "averagePower": 265,
                "normalizedPower": 274,
                "groundContactTime": 248.4,
                "verticalOscillation": 84.0,  # mm -> 8.4 cm
                "verticalRatio": 8.1,
                "beginPotentialStamina": 100,
                "endPotentialStamina": 72,
                "minAvailableStamina": 68,
                "directWorkoutRpe": 60,  # -> 6
                "directWorkoutFeel": 75,  # -> Strong
                "startLatitude": 45.123,
                "startLongitude": 13.456,
            },
            "splitSummaries": [
                {
                    "splitType": "RWD_RUN",
                    "noOfSplits": 1,
                    "duration": 1200.0,
                    "distance": 3000.0,
                    "averageHR": 153,
                    "averageMovingSpeed": 2.5,
                    "averagePower": 260,
                }
            ],
        }
        parsed = parse_activity_detail(raw_detail, include_splits=True)
        assert parsed is not None
        self.assertEqual(parsed["watch_hrr_2m_bpm"], 31)
        self.assertEqual(parsed["vertical_osc_cm"], 8.4)
        self.assertEqual(parsed["workout_rpe"], 6)
        self.assertEqual(parsed["workout_feel_label"], "Strong")
        self.assertEqual(len(parsed["splits"]), 1)
        serialized = json.dumps(parsed)
        self.assertNotIn("SECRET HOME", serialized)
        self.assertNotIn("9999999", serialized)
        self.assertNotIn("startLatitude", serialized)

        # enrich_activity prefers watch_hrr_2m_bpm over intraday estimate
        enriched = enrich_activity(
            {
                "activity_id": "r1",
                "activity_type": "running",
                "duration_s": 1200.0,
                "raw_json": "{}",
            },
            hrr={"hrr_2m_bpm": 12, "hrr_5m_bpm": 22, "rating": "Slow", "cooldown_detected": False, "is_strength": False},
            detail_row={"detail_json": json.dumps(raw_detail)},
        )
        self.assertTrue(enriched["has_detail"])
        self.assertFalse(enriched["has_fit"])
        self.assertEqual(enriched["hrr"]["source"], "watch_2m")
        self.assertEqual(enriched["hrr"]["watch_hrr_2m_bpm"], 31)
        self.assertEqual(enriched["hrr"]["rating"], "Good")

        deltas = compute_activity_detail_deltas(
            parsed,
            [
                {"watch_hrr_2m_bpm": 27, "gct_ms": 254.4, "avg_power_w": 255},
                {"watch_hrr_2m_bpm": 29, "gct_ms": 256.4, "avg_power_w": 261},
            ],
        )
        self.assertEqual(deltas["watch_hrr_2m_bpm"]["delta"], 3.0)
        self.assertEqual(deltas["gct_ms"]["delta"], -7.0)
        self.assertEqual(deltas["avg_power_w"]["sessions"], 2)


if __name__ == "__main__":
    unittest.main()
