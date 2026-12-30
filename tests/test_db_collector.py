"""Offline tests for SQLite schema/merges, Garmin client retry/refresh, and collector."""

from __future__ import annotations

import datetime as dt
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any

from garmin_personal_api.errors import HttpError

from garmin_hub.cli import _run_sync_cycle
from garmin_hub.collector import (
    backfill,
    reparse_all_from_raw,
    reparse_daily_summaries_from_raw,
    sync_recent,
    sync_window,
)
from garmin_hub.config import Settings
from garmin_hub.db import (
    USER_TZ_OFFSET_KEY,
    backup_db,
    connect_db,
    get_sync_state,
    get_user_tz_offset_minutes,
    init_db,
    insert_service_event,
    list_service_events,
    upsert_raw_snapshot,
)
from garmin_hub.garmin_client import GarminClientWrapper


class _FakeAuth:
    def __init__(self) -> None:
        self.refresh_calls = 0

    def obtain_token(self, api_key: str, *, force_refresh: bool = False) -> Any:
        if force_refresh:
            self.refresh_calls += 1
        return types.SimpleNamespace(access_token=f"tok-{self.refresh_calls}")

    def close(self) -> None:
        return None


class _FakeClient:
    def __init__(self, *, fail_hr_dates: set[str] | None = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fail_hr_dates = fail_hr_dates or set()
        self.tokens_seen: list[str] = []

    def update_bearer_token(self, bearer_token: str) -> None:
        self.tokens_seen.append(bearer_token)

    def get_daily_summaries(self, start_date: str, end_date: str) -> dict[str, Any]:
        self.calls.append(("daily_summaries", (start_date, end_date)))
        return {
            "data": [
                {
                    "calendarDate": start_date,
                    "movement": {
                        "steps": {"value": 8000, "goal": 10000, "distanceInMeters": 6200.5},
                        "floorsAscended": {"value": 8, "goal": 10, "distanceInMeters": 24.0},
                        "floorsDescended": {"value": 7, "distanceInMeters": 21.0},
                    },
                    "intensityMinutes": {"moderate": 20, "vigorous": 5, "goal": 150},
                    "calories": {"burnedActive": 450.0},
                    "heartRate": {"restingValue": 52, "minValue": 46, "maxValue": 140},
                    "stress": {"avgLevel": 0},
                    "bodyBattery": {"maxValue": 90, "minValue": 40, "latestValue": 65, "chargedValue": 50, "drainedValue": 35},
                    "pulseOx": {"avgValue": 97.0},
                },
                {
                    "calendarDate": end_date,
                    "movement": {
                        "steps": {"value": 5000, "goal": 10000, "distanceInMeters": 3900.0},
                        "floorsAscended": {"value": 11, "goal": 10, "distanceInMeters": 33.0},
                        "floorsDescended": {"value": 9, "distanceInMeters": 27.0},
                    },
                    "intensityMinutes": {"moderate": 28, "vigorous": 10, "goal": 150},
                    "calories": {"burnedActive": 300.0},
                    "heartRate": {"restingValue": None},
                    "stress": {"avgLevel": 28},
                    "bodyBattery": {"maxValue": 85, "minValue": 35, "latestValue": 55, "chargedValue": 60, "drainedValue": 40},
                    "pulseOx": {"avgValue": 96.5},
                },
            ]
        }

    def get_weight_measurements(self, start_date: str, end_date: str) -> dict[str, Any]:
        self.calls.append(("weight_measurements", (start_date, end_date)))
        return {
            "dailyWeightSummaries": [
                {
                    "summaryDate": end_date,
                    "latestWeight": {"weight": 78400},
                }
            ],
            "previousDateWeight": {
                "calendarDate": "2026-12-01",
                "weight": 78.8,
            },
        }

    def get_daily_steps(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        self.calls.append(("daily_steps", (start_date, end_date)))
        return [
            {
                "calendarDate": end_date,
                "totalSteps": 5400,
                "stepGoal": 10000,
                "totalDistance": 4100.0,
            }
        ]

    def get_daily_body_battery(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        self.calls.append(("daily_body_battery", (start_date, end_date)))
        return [
            {
                "date": end_date,
                "charged": 60,
                "drained": 40,
                "bodyBatteryValuesArray": [[1, 35], [2, 85], [3, None], [4, 55]],
            }
        ]

    def get_daily_sleep_summaries(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        self.calls.append(("daily_sleep_summaries", (start_date, end_date)))
        return [
            {
                "calendarDate": end_date,
                "sleepTimeSeconds": 27000,
                "deepSleepSeconds": 5400,
                "lightSleepSeconds": 14400,
                "remSleepSeconds": 7200,
                "awakeSleepSeconds": 600,
                "sleepStartTimestampLocal": 1766273400000,
                "sleepEndTimestampLocal": 1766301000000,
                "averageSpO2Value": 96.5,
                "sleepScores": {"overall": {"value": 82}},
            }
        ]

    def get_daily_hrv_summaries(self, start_date: str, end_date: str) -> dict[str, Any]:
        self.calls.append(("daily_hrv_summaries", (start_date, end_date)))
        return {
            "hrvSummaries": [
                {
                    "calendarDate": end_date,
                    "lastNightAvg": 64.0,
                    "weeklyAvg": 61.5,
                    "status": "BALANCED",
                }
            ]
        }

    def get_daily_heart_rate(self, calendar_date: str) -> dict[str, Any]:
        self.calls.append(("daily_heart_rate", (calendar_date,)))
        if calendar_date in self.fail_hr_dates:
            raise HttpError(status_code=404, method="GET", url="/hr", response_text="not found")
        return {"calendarDate": calendar_date, "restingHeartRate": 50, "minHeartRate": 45, "maxHeartRate": 148}

    def get_daily_vo2_max(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        self.calls.append(("daily_vo2_max", (start_date, end_date)))
        return [
            {
                "generic": {"calendarDate": "2026-12-18", "vo2MaxPreciseValue": 49.5},
                "cycling": {"calendarDate": "2026-12-18", "vo2MaxValue": 51.0},
            }
        ]

    def get_fitness_age(self, calendar_date: str) -> dict[str, Any]:
        self.calls.append(("fitness_age", (calendar_date,)))
        return {
            "fitnessAge": 31.2,
            "achievableFitnessAge": 28.5,
            "lastUpdated": "2026-12-18T08:00:00",
        }

    def search_activities(
        self,
        *,
        start: int = 0,
        limit: int = 50,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        self.calls.append(("search_activities", (start_date, end_date)))
        return [
            {
                "activityId": 999001,
                "activityName": "Morning Run",
                "activityType": {"typeKey": "running"},
                "startTimeGMT": "2026-12-21 07:00:00",
                "startTimeLocal": "2026-12-21 09:00:00",
                "duration": 2400.0,
                "distance": 8000.0,
                "averageHR": 146.0,
                "maxHR": 168.0,
                "calories": 520.0,
                "elevationGain": 42.0,
                "vO2MaxValue": 49.5,
                "activityTrainingLoad": 95.0,
                "aerobicTrainingEffect": 3.4,
                "anaerobicTrainingEffect": 0.6,
                "differenceBodyBattery": -12.0,
            }
        ]


class TestDbAndCollector(unittest.TestCase):
    def test_sync_idempotent_coalesce_raw_and_vo2_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "garmin.sqlite"
            conn = connect_db(db_path)
            try:
                init_db(conn)
                client = _FakeClient()
                today = dt.date(2026, 12, 21)
                now = dt.datetime(2026, 12, 21, 10, 0, tzinfo=dt.UTC)

                stats1 = sync_recent(conn, client, days=4, today=today, now=now)
                # 2 days from summaries + 2 middle days backfilled by daily_heart_rate (missing resting_hr)
                self.assertEqual(stats1.daily_rows, 4)
                self.assertEqual(stats1.vo2_rows, 1)
                self.assertEqual(stats1.activity_rows, 1)
                self.assertGreater(stats1.raw_rows, 0)

                # Re-running the overlapping window is idempotent and preserves non-null fields.
                sync_recent(conn, client, days=4, today=today, now=now)

                row = conn.execute("SELECT * FROM daily_metrics WHERE date_iso = ?", ("2026-12-21",)).fetchone()
                self.assertEqual(row["steps"], 5400)
                self.assertEqual(row["body_battery_high"], 85)
                self.assertEqual(row["body_battery_low"], 35)
                self.assertEqual(row["body_battery_latest"], 55)
                self.assertEqual(row["body_battery_charged"], 60)
                self.assertEqual(row["body_battery_drained"], 40)
                self.assertEqual(row["sleep_score"], 82)
                self.assertEqual(row["hrv_last_night"], 64.0)
                self.assertEqual(row["hrv_status"], "BALANCED")
                self.assertEqual(row["resting_hr"], 50)
                self.assertEqual(row["active_kcal"], 300.0)
                self.assertEqual(row["stress_avg"], 28)
                self.assertEqual(row["floors_ascended"], 11.0)
                self.assertEqual(row["floors_descended"], 9.0)
                self.assertEqual(row["intensity_moderate_min"], 28)
                self.assertEqual(row["intensity_vigorous_min"], 10)
                self.assertEqual(row["intensity_goal_min"], 150)
                self.assertEqual(row["weight_kg"], 78.4)

                prev_weight_row = conn.execute("SELECT weight_kg FROM daily_metrics WHERE date_iso = ?", ("2026-12-01",)).fetchone()
                self.assertEqual(prev_weight_row["weight_kg"], 78.8)

                start_row = conn.execute("SELECT * FROM daily_metrics WHERE date_iso = ?", ("2026-12-18",)).fetchone()
                self.assertEqual(start_row["stress_avg"], 0)

                # Fitness age merged cleanly into the sparse VO2 max row without wiping VO2 max.
                vo2_row = conn.execute("SELECT * FROM vo2_max_records WHERE date_iso = ?", ("2026-12-18",)).fetchone()
                self.assertEqual(vo2_row["vo2_max_generic"], 49.5)
                self.assertEqual(vo2_row["vo2_max_cycling"], 51.0)
                self.assertEqual(vo2_row["fitness_age"], 31.2)
                self.assertEqual(vo2_row["achievable_fitness_age"], 28.5)
                self.assertEqual(vo2_row["source_endpoint"], "daily_vo2_max")

                # Raw snapshot and sync_state preserved.
                raw_count = conn.execute("SELECT COUNT(*) FROM raw_snapshots").fetchone()[0]
                self.assertGreaterEqual(raw_count, 7)
                state = get_sync_state(conn)
                self.assertEqual(state["last_sync_ok_at"], "2026-12-21T10:00:00Z")
                self.assertEqual(state["last_error"], "")

                # Atomic backup produces a readable database copy.
                backup_path = backup_db(db_path, Path(tmpdir) / "backups" / "copy.sqlite")
                self.assertTrue(backup_path.exists())
                with connect_db(backup_path) as bconn:
                    self.assertEqual(bconn.execute("SELECT COUNT(*) FROM activities").fetchone()[0], 1)
            finally:
                conn.close()

    def test_backfill_splits_60_days_into_28_day_chunks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                client = _FakeClient()
                chunks = backfill(conn, client, days=60, chunk_days=28, today=dt.date(2026, 12, 21))
                self.assertEqual(len(chunks), 3)
                self.assertEqual((chunks[0].start_date, chunks[0].end_date), ("2026-10-23", "2026-11-19"))
                self.assertEqual((chunks[1].start_date, chunks[1].end_date), ("2026-11-20", "2026-12-17"))
                self.assertEqual((chunks[2].start_date, chunks[2].end_date), ("2026-12-18", "2026-12-21"))
            finally:
                conn.close()

    def test_non_critical_endpoint_failure_recorded_as_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                client = _FakeClient(fail_hr_dates={"2026-12-21"})
                stats = sync_recent(conn, client, days=2, today=dt.date(2026, 12, 21))
                self.assertTrue(any("daily_heart_rate: HTTP 404" in w for w in stats.warnings))
            finally:
                conn.close()

    def test_reparse_daily_summaries_from_raw_nested_movement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                upsert_raw_snapshot(
                    conn,
                    "daily_summaries",
                    "2026-12-21..2026-12-21",
                    {
                        "data": [
                            {
                                "calendarDate": "2026-12-21",
                                "movement": {
                                    "steps": {"value": 9200, "goal": 10000, "distanceInMeters": 7100.0},
                                    "floorsAscended": {"value": 12, "goal": 10, "distanceInMeters": 36.0},
                                    "floorsDescended": {"value": 10, "distanceInMeters": 30.0},
                                },
                            }
                        ]
                    },
                    "2026-12-21T10:00:00Z",
                )
                conn.commit()
                count = reparse_daily_summaries_from_raw(conn)
                self.assertEqual(count, 1)
                row = conn.execute("SELECT * FROM daily_metrics WHERE date_iso = '2026-12-21'").fetchone()
                self.assertEqual(row["steps"], 9200)
                self.assertEqual(row["floors_ascended"], 12.0)
                self.assertEqual(row["floors_descended"], 10.0)
            finally:
                conn.close()

    def test_reparse_daily_summaries_applies_newer_fetched_at_last(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                # Insert newer row first, older row second to verify ORDER BY fetched_at ASC.
                upsert_raw_snapshot(
                    conn,
                    "daily_summaries",
                    "2026-12-20..2026-12-21",
                    {"data": [{"calendarDate": "2026-12-21", "movement": {"steps": {"value": 9900}}}]},
                    "2026-12-21T12:00:00Z",
                )
                upsert_raw_snapshot(
                    conn,
                    "daily_summaries",
                    "2026-12-19..2026-12-21",
                    {"data": [{"calendarDate": "2026-12-21", "movement": {"steps": {"value": 4200}}}]},
                    "2026-12-21T08:00:00Z",
                )
                conn.commit()
                reparse_daily_summaries_from_raw(conn)
                row = conn.execute("SELECT steps FROM daily_metrics WHERE date_iso = '2026-12-21'").fetchone()
                self.assertEqual(row["steps"], 9900)
            finally:
                conn.close()

    def test_init_db_migrates_legacy_daily_metrics_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "legacy.sqlite"
            conn = connect_db(db_path)
            try:
                conn.execute(
                    """
                    CREATE TABLE daily_metrics (
                        date_iso TEXT PRIMARY KEY,
                        steps INTEGER,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute("INSERT INTO daily_metrics VALUES ('2026-12-20', 5000, '2026-12-20T00:00:00Z')")
                conn.commit()

                init_db(conn)
                cols = {row["name"] for row in conn.execute("PRAGMA table_info(daily_metrics)").fetchall()}
                self.assertIn("weight_kg", cols)
                self.assertIn("floors_ascended", cols)
                self.assertIn("intensity_moderate_min", cols)
                self.assertIn("sleep_need_min", cols)
                self.assertIn("hrv_baseline_low", cols)
                self.assertIn("floors_goal", cols)
                self.assertIn("stress_rest_pct", cols)
                for new_col in (
                    "total_kcal",
                    "resting_kcal",
                    "wear_hours",
                    "sleep_need_factors_json",
                    "sleep_score_qualifiers_json",
                    "bb_events_json",
                    "hr_dip_pct",
                    "hr_nadir_ts",
                    "hr_nadir_offset_pct",
                ):
                    self.assertIn(new_col, cols)
                self.assertEqual(conn.execute("SELECT steps FROM daily_metrics").fetchone()[0], 5000)
            finally:
                conn.close()

    def test_reparse_all_from_raw_and_optional_goals_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                client = _FakeClient()
                client.get_effective_weight_goals = lambda s, e: {"userGoals": [{"goalValue": 76500}]}  # type: ignore[attr-defined]
                client.get_heart_rate_zones = lambda: [{"trainingMethod": "HR_MAX", "zone1Floor": 95, "zone2Floor": 115, "zone3Floor": 135, "zone4Floor": 155, "zone5Floor": 172, "maxHeartRateUsed": 190}]  # type: ignore[attr-defined]
                client.get_user_profile_settings = lambda: {"userData": {"gender": "MALE", "height": 178.0, "birthDate": "1983-06-01"}}  # type: ignore[attr-defined]
                sync_recent(
                    conn,
                    client,
                    days=2,
                    today=dt.date(2026, 12, 21),
                    now=dt.datetime(2026, 12, 21, 10, 0, tzinfo=dt.UTC),
                )

                self.assertEqual(get_sync_state(conn)["weight_goal_kg"], "76.5")
                hr_zone_raw = conn.execute(
                    "SELECT COUNT(*) FROM raw_snapshots WHERE endpoint = 'heart_rate_zones'"
                ).fetchone()[0]
                self.assertEqual(hr_zone_raw, 1)
                profile_raw = conn.execute(
                    "SELECT COUNT(*) FROM raw_snapshots WHERE endpoint = 'user_profile'"
                ).fetchone()[0]
                self.assertEqual(profile_raw, 1)

                upsert_raw_snapshot(
                    conn,
                    "daily_summaries",
                    "2026-12-21..2026-12-21",
                    {
                        "data": [
                            {
                                "calendarDate": "2026-12-21",
                                "movement": {"floorsAscended": {"value": 9, "goal": 12}},
                                "respiration": {"avgValue": 14.5},
                                "pulseOx": {"minValue": 91},
                                "stress": {"restProportion": 0.42, "highStressProportion": 0.08},
                            }
                        ]
                    },
                    "2026-12-21T15:00:00Z",
                )
                upsert_raw_snapshot(
                    conn,
                    "daily_sleep_summaries",
                    "2026-12-21..2026-12-21",
                    [
                        {
                            "calendarDate": "2026-12-21",
                            "sleepNeed": {"actual": 480},
                            "nextSleepNeed": {"actual": 495},
                            "avgHeartRate": 51.0,
                            "avgSleepStress": 14.5,
                            "averageRespirationValue": 14.2,
                            "lowestSpO2Value": 90,
                            "awakeCount": 2,
                            "napTimeSeconds": 1200,
                            "breathingDisruptionSeverity": "NONE",
                        }
                    ],
                    "2026-12-21T15:00:00Z",
                )
                upsert_raw_snapshot(
                    conn,
                    "daily_hrv_summaries",
                    "2026-12-21..2026-12-21",
                    {
                        "hrvSummaries": [
                            {
                                "calendarDate": "2026-12-21",
                                "lastNightAvg": 62.0,
                                "lastNight5MinHigh": 88.0,
                                "baseline": {"balancedLow": 54.0, "balancedUpper": 72.0},
                            }
                        ]
                    },
                    "2026-12-21T15:00:00Z",
                )
                conn.commit()
                counts = reparse_all_from_raw(conn)
                self.assertGreaterEqual(counts["daily_summaries"], 1)
                self.assertGreaterEqual(counts["daily_sleep_summaries"], 1)
                self.assertGreaterEqual(counts["daily_hrv_summaries"], 1)

                row = conn.execute("SELECT * FROM daily_metrics WHERE date_iso = '2026-12-21'").fetchone()
                self.assertEqual(row["floors_goal"], 12)
                self.assertEqual(row["respiration_avg"], 14.2)
                self.assertEqual(row["spo2_min"], 90)
                self.assertEqual(row["stress_rest_pct"], 42.0)
                self.assertEqual(row["stress_high_pct"], 8.0)
                self.assertEqual(row["sleep_need_min"], 480)
                self.assertEqual(row["next_sleep_need_min"], 495)
                self.assertEqual(row["sleep_avg_hr"], 51.0)
                self.assertEqual(row["sleep_avg_stress"], 14.5)
                self.assertEqual(row["sleep_awake_count"], 2)
                self.assertEqual(row["sleep_nap_seconds"], 1200)
                self.assertEqual(row["breathing_disruption"], "NONE")
                self.assertEqual(row["hrv_baseline_low"], 54.0)
                self.assertEqual(row["hrv_baseline_upper"], 72.0)
                self.assertEqual(row["hrv_5min_high"], 88.0)
            finally:
                conn.close()

    def test_phase1_tdee_wear_sleep_factors_and_bb_events_reparse(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                upsert_raw_snapshot(
                    conn,
                    "daily_summaries",
                    "2026-12-21..2026-12-21",
                    {
                        "data": [
                            {
                                "calendarDate": "2026-12-21",
                                "calories": {"burnedActive": 520, "burnedResting": 1800, "burnedTotal": 2320},
                                "wellnessChronology": {"totalDurationInMillis": 32 * 3600000},
                            }
                        ]
                    },
                    "2026-12-21T15:00:00Z",
                )
                upsert_raw_snapshot(
                    conn,
                    "daily_sleep_summaries",
                    "2026-12-21..2026-12-21",
                    [
                        {
                            "calendarDate": "2026-12-21",
                            "sleepNeed": {
                                "actual": 510,
                                "baseline": 480,
                                "feedback": "INCREASED",
                                "hrvAdjustment": "INCREASING",
                                "sleepHistoryAdjustment": "INCREASING_LOW_QUALITY",
                                "trainingFeedback": "NO_CHANGE",
                                "napAdjustment": "NO_CHANGE",
                            },
                            "sleepScores": {
                                "deepPercentage": {"qualifierKey": "FAIR"},
                                "remPercentage": {"qualifierKey": "POOR"},
                                "stress": {"qualifierKey": "GOOD"},
                                "awakeCount": {"qualifierKey": "EXCELLENT"},
                                "totalDuration": {"qualifierKey": "EXCELLENT"},
                            },
                        }
                    ],
                    "2026-12-21T15:00:00Z",
                )
                upsert_raw_snapshot(
                    conn,
                    "daily_body_battery",
                    "2026-12-21..2026-12-21",
                    [
                        {
                            "date": "2026-12-21",
                            "charged": 55,
                            "drained": 42,
                            "bodyBatteryActivityEvent": [
                                {
                                    "eventType": "SLEEP",
                                    "bodyBatteryImpact": 48,
                                    "durationInMilliseconds": 25200000,
                                    "shortFeedback": "NONE",
                                    "deviceId": 123456789,
                                },
                                {
                                    "eventType": "ACTIVITY",
                                    "bodyBatteryImpact": -12,
                                    "durationInMilliseconds": 3600000,
                                    "shortFeedback": "EASY_AEROBIC_BASE",
                                    "deviceId": 123456789,
                                },
                            ],
                        }
                    ],
                    "2026-12-21T15:00:00Z",
                )
                conn.commit()

                counts = reparse_all_from_raw(conn)
                self.assertEqual(counts["daily_body_battery"], 1)
                # Idempotent second pass preserves everything.
                reparse_all_from_raw(conn)

                # Partial later summary must not clobber existing total_kcal / wear_hours.
                upsert_raw_snapshot(
                    conn,
                    "daily_summaries",
                    "2026-12-21..2026-12-21-partial",
                    {"data": [{"calendarDate": "2026-12-21", "calories": {"burnedActive": 530}}]},
                    "2026-12-21T16:00:00Z",
                )
                conn.commit()
                reparse_all_from_raw(conn)

                row = conn.execute("SELECT * FROM daily_metrics WHERE date_iso = '2026-12-21'").fetchone()
                self.assertEqual(row["total_kcal"], 2320.0)
                self.assertEqual(row["resting_kcal"], 1800.0)
                self.assertEqual(row["wear_hours"], 24.0)  # clamped from 32h
                self.assertEqual(row["active_kcal"], 530.0)

                need_factors = json.loads(row["sleep_need_factors_json"])
                self.assertEqual(need_factors["baseline_min"], 480)
                self.assertEqual(need_factors["hrv_adjustment"], "INCREASING")
                self.assertEqual(need_factors["sleep_history_adjustment"], "INCREASING_LOW_QUALITY")

                qualifiers = json.loads(row["sleep_score_qualifiers_json"])
                self.assertEqual(qualifiers["rem"], "POOR")
                self.assertEqual(qualifiers["deep"], "FAIR")
                self.assertEqual(qualifiers["stress"], "GOOD")

                self.assertNotIn("deviceId", row["bb_events_json"])
                bb_events = json.loads(row["bb_events_json"])
                self.assertEqual(len(bb_events), 2)
                self.assertEqual(bb_events[0], {"type": "SLEEP", "impact": 48, "duration_min": 420, "feedback": "NONE"})
                self.assertEqual(bb_events[1]["impact"], -12)
                self.assertEqual(bb_events[1]["duration_min"], 60)
            finally:
                conn.close()

    def test_sync_fetches_hr_when_raw_missing_and_reparse_computes_nocturnal_hr(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                client = _FakeClient()
                sleep_start_utc = dt.datetime(2026, 12, 20, 5, 0, tzinfo=dt.UTC)
                sleep_end_utc = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)
                sleep_start_local = int((sleep_start_utc - dt.timedelta(hours=5)).timestamp() * 1000)
                sleep_end_local = int((sleep_end_utc - dt.timedelta(hours=5)).timestamp() * 1000)

                hr_vals = []
                for i in range(210):
                    hr_vals.append([int((sleep_start_utc + dt.timedelta(minutes=2 * i)).timestamp() * 1000), 50])
                for i in range(200):
                    hr_vals.append([int((sleep_end_utc + dt.timedelta(minutes=2 * i)).timestamp() * 1000), 65])

                client.get_daily_sleep_summaries = lambda s, e: [  # type: ignore[method-assign]
                    {
                        "calendarDate": "2026-12-20",
                        "sleepTimeSeconds": 25200,
                        "sleepStartTimestampGMT": int(sleep_start_utc.timestamp() * 1000),
                        "sleepStartTimestampLocal": sleep_start_local,
                        "sleepEndTimestampGMT": int(sleep_end_utc.timestamp() * 1000),
                        "sleepEndTimestampLocal": sleep_end_local,
                    }
                ]
                hr_calls: list[str] = []

                def _fake_hr(d: str) -> dict[str, Any]:
                    hr_calls.append(d)
                    return {
                        "calendarDate": d,
                        "restingHeartRate": 48,
                        "startTimestampGMT": f"{d}T05:00:00.0",
                        "startTimestampLocal": f"{d}T00:00:00.0",
                        "heartRateValues": hr_vals if d == "2026-12-20" else [],
                    }

                client.get_daily_heart_rate = _fake_hr  # type: ignore[method-assign]

                # First sync fetches 2026-12-20 HR even if resting_hr was already present in daily_summaries.
                sync_window(conn, client, dt.date(2026, 12, 20), dt.date(2026, 12, 21))
                row = conn.execute("SELECT hr_dip_pct, hr_nadir_ts, hr_nadir_offset_pct FROM daily_metrics WHERE date_iso = '2026-12-20'").fetchone()
                self.assertEqual(row["hr_dip_pct"], 23.1)
                self.assertIsNotNone(row["hr_nadir_ts"])
                self.assertIsNotNone(row["hr_nadir_offset_pct"])

                # Second sync does NOT refetch 2026-12-20 since raw_snapshots already has it.
                hr_calls.clear()
                sync_window(conn, client, dt.date(2026, 12, 20), dt.date(2026, 12, 21))
                self.assertEqual(hr_calls, ["2026-12-21"])

                # Clear derived columns and verify reparse_all_from_raw recomputes them.
                conn.execute("UPDATE daily_metrics SET hr_dip_pct = NULL, hr_nadir_ts = NULL, hr_nadir_offset_pct = NULL")
                conn.commit()
                counts = reparse_all_from_raw(conn)
                self.assertGreaterEqual(counts["daily_heart_rate"], 1)
                row2 = conn.execute("SELECT hr_dip_pct FROM daily_metrics WHERE date_iso = '2026-12-20'").fetchone()
                self.assertEqual(row2["hr_dip_pct"], 23.1)
            finally:
                conn.close()

    def test_client_wrapper_401_refresh_and_429_backoff(self) -> None:
        auth = _FakeAuth()
        inner = _FakeClient()
        attempts = {"steps": 0, "stress": 0}
        sleeps: list[float] = []

        def flaky_steps(start_date: str, end_date: str) -> list[dict[str, Any]]:
            attempts["steps"] += 1
            if attempts["steps"] == 1:
                raise HttpError(status_code=401, method="GET", url="/steps", response_text="expired")
            return [{"calendarDate": end_date, "totalSteps": 1000}]

        def throttled_vo2(start_date: str, end_date: str) -> list[dict[str, Any]]:
            attempts["stress"] += 1
            if attempts["stress"] <= 2:
                raise HttpError(status_code=429, method="GET", url="/vo2", response_text="rate limit")
            return []

        inner.get_daily_steps = flaky_steps  # type: ignore[method-assign]
        inner.get_daily_vo2_max = throttled_vo2  # type: ignore[method-assign]
        inner.get_user_profile_settings = lambda: {"userData": {"height": 178.0}}  # type: ignore[attr-defined]

        wrapper = GarminClientWrapper(
            "fake-key",
            token_cache_file=Path("/tmp/unused-token-cache.json"),
            auth=auth,
            client=inner,
            sleep_fn=sleeps.append,
            max_retries=3,
            base_backoff_s=0.5,
        )
        with wrapper as client:
            steps = client.get_daily_steps("2026-12-20", "2026-12-21")
            vo2 = client.get_daily_vo2_max("2026-12-01", "2026-12-21")
            profile = client.get_user_profile_settings()

        self.assertEqual(steps, [{"calendarDate": "2026-12-21", "totalSteps": 1000}])
        self.assertEqual(vo2, [])
        self.assertEqual(profile, {"userData": {"height": 178.0}})
        self.assertEqual(auth.refresh_calls, 1)
        self.assertEqual(inner.tokens_seen, ["tok-1"])
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_auto_tz_offset_detection_travel_reparse_and_bootstrap(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                client = _FakeClient()
                client.search_activities = lambda **kw: []  # type: ignore[method-assign]
                # Bootstrap before offset is known: ends at UTC+1d so UTC+ zones are included.
                boot_now = dt.datetime(2026, 12, 23, 2, 0, tzinfo=dt.UTC)
                boot_stats = sync_recent(conn, client, days=4, now=boot_now)
                self.assertEqual(boot_stats.end_date, "2026-12-24")
                self.assertEqual(boot_stats.start_date, "2026-12-20")
                self.assertIsNone(get_user_tz_offset_minutes(conn))

                # Epoch-ms sleep pair (+120 min) on 2026-12-22 + ISO HR pair (-300 min) on 2026-12-22:
                # HR has higher priority on same date -> -300 wins.
                client.get_daily_sleep_summaries = lambda s, e: {  # type: ignore[method-assign]
                    "data": [
                        {
                            "calendarDate": "2026-12-22",
                            "sleepTimeSeconds": 25200,
                            "sleepStartTimestampGMT": 1766361600000,
                            "sleepStartTimestampLocal": 1766361600000 + 120 * 60000,
                        }
                    ]
                }
                client.get_daily_heart_rate = lambda d: {  # type: ignore[method-assign]
                    "calendarDate": d,
                    "restingHeartRate": 50,
                    "startTimestampGMT": "2026-12-22T05:00:00.0",
                    "startTimestampLocal": "2026-12-22T00:00:00.0",
                }
                sync_window(
                    conn,
                    client,
                    dt.date(2026, 12, 21),
                    dt.date(2026, 12, 22),
                    now=boot_now,
                )
                self.assertEqual(get_user_tz_offset_minutes(conn), -300)
                self.assertEqual(get_sync_state(conn)[USER_TZ_OFFSET_KEY], "-300")

                # With offset=-300 stored, sync_recent at 2026-12-23T02:00Z targets 2026-12-22 (not 2026-12-23).
                recent_stats = sync_recent(conn, client, days=4, now=boot_now)
                self.assertEqual(recent_stats.end_date, "2026-12-22")
                self.assertEqual(recent_stats.start_date, "2026-12-19")

                # Travel to UTC+02:00 (+120 min) on 2026-12-23 updates offset automatically.
                client.get_daily_heart_rate = lambda d: {  # type: ignore[method-assign]
                    "calendarDate": d,
                    "restingHeartRate": 51,
                    "startTimestampGMT": "2026-12-22T22:00:00.0",
                    "startTimestampLocal": "2026-12-23T00:00:00.0",
                }
                sync_window(
                    conn,
                    client,
                    dt.date(2026, 12, 23),
                    dt.date(2026, 12, 23),
                    now=dt.datetime(2026, 12, 23, 6, 0, tzinfo=dt.UTC),
                )
                self.assertEqual(get_user_tz_offset_minutes(conn), 120)

                # Clear sync_state key and verify offline reparse restores +120 from raw_snapshots.
                conn.execute("DELETE FROM sync_state WHERE key = ?", (USER_TZ_OFFSET_KEY,))
                conn.commit()
                self.assertIsNone(get_user_tz_offset_minutes(conn))
                reparse_all_from_raw(conn)
                self.assertEqual(get_user_tz_offset_minutes(conn), 120)
            finally:
                conn.close()

    def test_service_events_pruning_filter_and_sync_cycle_auth_error(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                for idx in range(5):
                    insert_service_event(
                        conn,
                        ts_utc=f"2026-12-23T00:0{idx}:00Z",
                        source="sync",
                        level="error" if idx % 2 == 1 else "info",
                        event=f"ev_{idx}",
                        message=f"msg {idx}",
                        details={"i": idx},
                        max_rows=3,
                    )
                conn.commit()
                all_events = list_service_events(conn, limit=10)
                self.assertEqual([e["event"] for e in all_events], ["ev_4", "ev_3", "ev_2"])
                self.assertEqual(all_events[0]["details"], {"i": 4})
                err_events = list_service_events(conn, limit=10, level="error")
                self.assertEqual([e["event"] for e in err_events], ["ev_3"])
            finally:
                conn.close()

            settings = Settings(
                garmin_api_key="fake-key",
                garmin_api_key_expires_at="2027-12-01",
                mcp_api_key="",
                data_dir=data_dir,
                sync_interval_minutes=60,
                llm_provider="none",
                llm_model="",
                llm_api_key="",
                llm_base_url="",
            )
            fake_exc = HttpError(status_code=401, method="POST", url="/token", response_text="expired key")
            with mock.patch("garmin_hub.cli.GarminClientWrapper") as patched_cls:
                patched_cls.return_value.__enter__.side_effect = fake_exc
                with self.assertRaises(HttpError):
                    _run_sync_cycle(settings, "fake-key", days=4)

            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                state = get_sync_state(conn)
                self.assertIn("HttpError", state["last_error"])
                self.assertTrue(state["last_attempt_at"])
                latest = list_service_events(conn, limit=1, level="error")
                self.assertEqual(len(latest), 1)
                self.assertEqual(latest[0]["event"], "auth_error")
            finally:
                conn.close()

    def test_activity_details_upsert_drip_feed_cap_and_429_stop(self) -> None:
        from garmin_hub.collector import sync_missing_activity_details
        from garmin_hub.db import get_activity_detail, upsert_activity, upsert_activity_detail

        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                # Preserve fit_* columns on detail upsert
                conn.execute(
                    """
                    INSERT INTO activity_details (activity_id, fit_summary_json, fit_status, fit_parser_version, fit_fetched_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    ("a1", '{"pts":[]}', "ok", 1, "2026-12-20T00:00:00Z"),
                )
                upsert_activity_detail(conn, "a1", {"summaryDTO": {"minHR": 110}}, "2026-12-21T00:00:00Z")
                row = get_activity_detail(conn, "a1")
                assert row is not None
                self.assertEqual(row["fit_status"], "ok")
                self.assertEqual(row["fit_parser_version"], 1)
                self.assertIn("minHR", row["detail_json"])

                # Seed 3 training + 1 walk missing details
                for aid, atype, day in (
                    ("t1", "running", "2026-12-29"),
                    ("t2", "strength_training", "2026-12-28"),
                    ("t3", "floor_climbing", "2026-12-27"),
                    ("w1", "walking", "2026-12-29"),
                ):
                    upsert_activity(
                        conn,
                        {
                            "activity_id": aid,
                            "start_time_utc": f"{day} 10:00:00",
                            "start_time_local": f"{day} 10:00:00",
                            "date_iso": day,
                            "activity_type": atype,
                            "duration_s": 1200.0,
                            "raw_json": "{}",
                        },
                        "2026-12-29T12:00:00Z",
                    )
                conn.commit()

                calls: list[str] = []

                class _FakeDetailClient:
                    def get_activity(self, aid: str) -> dict[str, Any]:
                        calls.append(aid)
                        return {"summaryDTO": {"recoveryHeartRate": 28}}

                fetched, warns = sync_missing_activity_details(
                    conn,
                    _FakeDetailClient(),
                    today=dt.date(2026, 12, 29),
                    fetched_at="2026-12-29T13:00:00Z",
                    max_fetches=2,
                    pace_s=0.0,
                )
                self.assertEqual(fetched, 2)
                self.assertEqual(warns, [])
                self.assertEqual(calls, ["t1", "t2"])  # skips w1 walk, caps at 2

                # HTTP 429 stops early cleanly without raising
                class _RateLimitedClient:
                    def get_activity(self, aid: str) -> dict[str, Any]:
                        raise HttpError(status_code=429, method="GET", url=f"/activity/{aid}", response_text="rate limited")

                fetched_429, warns_429 = sync_missing_activity_details(
                    conn,
                    _RateLimitedClient(),
                    today=dt.date(2026, 12, 29),
                    fetched_at="2026-12-29T14:00:00Z",
                    max_fetches=5,
                    pace_s=0.0,
                )
                self.assertEqual(fetched_429, 0)
                self.assertTrue(any("429" in w for w in warns_429))
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
