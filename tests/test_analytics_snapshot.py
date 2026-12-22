"""Offline tests for deterministic baseline analytics and atomic garmin.json snapshots."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from garmin_hub.analytics import compute_baselines, select_latest_vo2_max
from garmin_hub.db import connect_db, init_db, set_sync_state, upsert_daily_metric, upsert_vo2_max
from garmin_hub.snapshot import SCHEMA_VERSION, build_snapshot, write_snapshot_atomic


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
                self.assertEqual(snap["recent_activities"], [])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
