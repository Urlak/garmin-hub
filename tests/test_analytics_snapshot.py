"""Offline tests for deterministic baseline analytics and atomic garmin.json snapshots."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from garmin_hub.analytics import (
    compute_active_minutes,
    compute_acwr,
    compute_baselines,
    compute_readiness,
    compute_window_comparison,
    enrich_activity,
    select_latest_vo2_max,
    select_latest_weight,
)
from garmin_hub.db import connect_db, init_db, set_sync_state, upsert_daily_metric, upsert_vo2_max
from garmin_hub.snapshot import SCHEMA_VERSION, build_snapshot, refresh_snapshot_meta, write_snapshot_atomic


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


if __name__ == "__main__":
    unittest.main()
