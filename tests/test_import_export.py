"""Offline unit and integration tests for Garmin GDPR export importer (synthetic fixtures only)."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from garmin_hub.db import (
    connect_db,
    init_db,
    upsert_activity,
    upsert_daily_metric,
    upsert_vo2_max,
)
from garmin_hub.import_export import import_garmin_export


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _build_synthetic_export(root: Path) -> None:
    di = root / "DI_CONNECT"
    # UDS daily summaries: 2024-05-10 (historical) + 2026-12-25 (existing API overlap)
    _write_json(
        di / "DI-Connect-Aggregator" / "UDSFile_2024-05-01_2026-12-31.json",
        [
            {
                "calendarDate": "2024-05-10",
                "totalSteps": 9100,
                "dailyStepGoal": 10000,
                "totalDistanceMeters": 7200,
                "activeKilocalories": 450.0,
                "bmrKilocalories": 1900.0,
                "totalKilocalories": 2350.0,
                "restingHeartRate": 55,
                "minHeartRate": 50,
                "maxHeartRate": 150,
                "floorsAscendedInMeters": 30.48,
                "floorsDescendedInMeters": 15.24,
                "userFloorsAscendedGoal": 10,
                "moderateIntensityMinutes": 20,
                "vigorousIntensityMinutes": 10,
                "userIntensityMinutesGoal": 150,
                "averageSpo2Value": 96.0,
                "lowestSpo2Value": 90,
                "durationInMilliseconds": 86400000,
                "wellnessStartTimeGmt": "2024-05-10T05:00:00.0",
                "wellnessStartTimeLocal": "2024-05-10T00:00:00.0",
                "allDayStress": {
                    "aggregatorList": [
                        {
                            "type": "TOTAL",
                            "averageStressLevel": 33,
                            "restDuration": 40000,
                            "highDuration": 8000,
                            "totalDuration": 80000,
                        }
                    ]
                },
                "bodyBattery": {
                    "chargedValue": 60,
                    "drainedValue": 55,
                    "bodyBatteryStatList": [
                        {"bodyBatteryStatType": "HIGHEST", "statsValue": 82},
                        {"bodyBatteryStatType": "LOWEST", "statsValue": 21},
                        {"bodyBatteryStatType": "MOSTRECENT", "statsValue": 30},
                    ],
                },
            },
            {
                "calendarDate": "2026-12-25",
                "totalSteps": 1111,
                "activeKilocalories": 111.0,
                "floorsAscendedInMeters": 15.24,
                "wellnessStartTimeGmt": "2026-12-25T05:00:00.0",
                "wellnessStartTimeLocal": "2026-12-25T00:00:00.0",
            },
        ],
    )

    # Sleep data: GMT + (-300 min offset from UDS) -> local wall-clock epoch ms
    _write_json(
        di / "DI-Connect-Wellness" / "2024-05-01_2024-05-31_0_sleepData.json",
        [
            {
                "calendarDate": "2024-05-10",
                "deepSleepSeconds": 3600,
                "lightSleepSeconds": 18000,
                "remSleepSeconds": 5400,
                "awakeSleepSeconds": 600,
                "awakeCount": 1,
                "avgSleepStress": 18.4,
                "averageRespiration": 14.6,
                "sleepStartTimestampGMT": "2024-05-10T05:30:00.0",
                "sleepEndTimestampGMT": "2024-05-10T13:10:00.0",
                "sleepScores": {"overallScore": 82},
                "sleepNeedDTO": {"actual": 480},
                "spo2SleepSummary": {"averageSPO2": 97.0, "lowestSPO2": 91},
                "napList": [{"napTimeSec": 1200}],
            }
        ],
    )

    # Weight in grams -> kg
    _write_json(
        di / "DI-Connect-Wellness" / "0_userBioMetrics.json",
        [
            {
                "metaData": {"calendarDate": "2024-05-10T00:00:00.0"},
                "weight": {"weight": 82450.0, "timestampGMT": "2024-05-10T00:00:00.0"},
            }
        ],
    )

    # Fitness age + VO2 max
    _write_json(
        di / "DI-Connect-Wellness" / "0_fitnessAgeData.json",
        [
            {
                "asOfDateGmt": "2024-05-10T00:00:00.0",
                "currentBioAge": 36.5,
                "healthyAllBioAge": 32.0,
                "biometricVo2Max": 44.0,
            }
        ],
    )
    _write_json(
        di / "DI-Connect-Metrics" / "MetricsMaxMetData_20240501_20240531_0.json",
        [
            {"calendarDate": "2024-05-10", "sport": "RUNNING", "vo2MaxValue": 46.0},
            {"calendarDate": "2026-12-25", "sport": "RUNNING", "vo2MaxValue": 99.0},
        ],
    )
    _write_json(
        di / "DI-Connect-Metrics" / "TrainingReadinessDTO_20240501_20240531_0.json",
        [{"calendarDate": "2024-05-10", "hrvWeeklyAverage": 45.0}],
    )

    # Activities: 1 historical + 1 overlapping existing API activity
    start_gmt = int(dt.datetime(2024, 5, 10, 12, 0, 0, tzinfo=dt.UTC).timestamp() * 1000)
    start_loc = int(dt.datetime(2024, 5, 10, 7, 0, 0, tzinfo=dt.UTC).timestamp() * 1000)
    _write_json(
        di / "DI-Connect-Fitness" / "user_0_summarizedActivities.json",
        [
            {
                "summarizedActivitiesExport": [
                    {
                        "activityId": 9001,
                        "activityType": "running",
                        "startTimeGmt": start_gmt,
                        "startTimeLocal": start_loc,
                        "duration": 1800000.0,
                        "elapsedDuration": 1820000.0,
                        "movingDuration": 1790000.0,
                        "distance": 500000.0,
                        "elevationGain": 4200.0,
                        "elevationLoss": 4000.0,
                        "calories": 1255.2,
                        "bmrCalories": 167.36,
                        "avgHr": 145.0,
                        "maxHr": 165.0,
                        "avgSpeed": 0.2778,
                        "vO2MaxValue": 46.0,
                        "activityTrainingLoad": 62.5,
                        "aerobicTrainingEffect": 3.1,
                        "anaerobicTrainingEffect": 0.4,
                        "differenceBodyBattery": -7,
                        "hrTimeInZone_1": 120000,
                        "hrTimeInZone_2": 900000,
                        "startLatitude": 37.1234,
                        "startLongitude": -122.5678,
                    },
                    {
                        "activityId": 2001,
                        "activityType": "walking",
                        "startTimeGmt": start_gmt,
                        "startTimeLocal": start_loc,
                        "duration": 600000.0,
                        "distance": 100000.0,
                        "calories": 418.4,
                    },
                ]
            }
        ],
    )


class TestImportExport(unittest.TestCase):
    def test_unit_conversions_existing_wins_idempotency_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            export_root = tmp / "export"
            _build_synthetic_export(export_root)

            conn = connect_db(tmp / "garmin.sqlite")
            try:
                init_db(conn)
                # Pre-seed existing Personal API records that must NOT be overwritten.
                upsert_daily_metric(
                    conn,
                    "2026-12-25",
                    {"steps": 5224, "active_kcal": 548.0},
                    "2026-12-25T10:00:00Z",
                )
                upsert_vo2_max(
                    conn,
                    "2026-12-25",
                    {"vo2_max_running": 43.0},
                    "daily_vo2_max",
                    "2026-12-25T10:00:00Z",
                )
                upsert_activity(
                    conn,
                    {
                        "activity_id": "2001",
                        "start_time_utc": "2026-12-25 10:00:00",
                        "start_time_local": "2026-12-25 05:00:00",
                        "date_iso": "2026-12-25",
                        "activity_type": "running",
                        "name": "API Original",
                        "duration_s": 1200.0,
                        "distance_m": 3000.0,
                        "raw_json": '{"source":"api"}',
                    },
                    "2026-12-25T10:00:00Z",
                )
                conn.commit()

                # Dry run leaves DB untouched.
                dry = import_garmin_export(conn, export_root, dry_run=True)
                self.assertTrue(dry["dry_run"])
                self.assertEqual(dry["activities_inserted"], 1)
                self.assertEqual(dry["activities_skipped_existing"], 1)
                self.assertIsNone(
                    conn.execute("SELECT 1 FROM daily_metrics WHERE date_iso = '2024-05-10'").fetchone()
                )

                # Real run populates historical rows and fills NULL column on existing date.
                res = import_garmin_export(conn, export_root)
                self.assertEqual(res["daily_dates_processed"], 2)
                self.assertEqual(res["sleep_nights_processed"], 1)
                self.assertEqual(res["weight_dates_processed"], 1)
                self.assertEqual(res["hrv_weekly_dates_processed"], 1)
                self.assertEqual(res["vo2_dates_processed"], 2)
                self.assertEqual(res["activities_inserted"], 1)
                self.assertEqual(res["activities_skipped_existing"], 1)

                dm = dict(conn.execute("SELECT * FROM daily_metrics WHERE date_iso = '2024-05-10'").fetchone())
                self.assertEqual(dm["steps"], 9100)
                self.assertAlmostEqual(dm["floors_ascended"], 10.0, places=2)
                self.assertAlmostEqual(dm["floors_descended"], 5.0, places=2)
                self.assertEqual(dm["stress_avg"], 33)
                self.assertAlmostEqual(dm["stress_rest_pct"], 50.0, places=1)
                self.assertAlmostEqual(dm["stress_high_pct"], 10.0, places=1)
                self.assertEqual(dm["body_battery_high"], 82)
                self.assertEqual(dm["body_battery_low"], 21)
                self.assertEqual(dm["body_battery_latest"], 30)
                self.assertEqual(dm["sleep_seconds"], 27000)
                self.assertEqual(dm["sleep_score"], 82)
                self.assertEqual(dm["sleep_nap_seconds"], 1200)
                self.assertAlmostEqual(dm["weight_kg"], 82.45, places=2)
                self.assertAlmostEqual(dm["hrv_weekly_avg"], 45.0, places=1)
                self.assertEqual(dm["wear_hours"], 24.0)
                # Sleep GMT 05:30 + (-300m) offset = local wall-clock 00:30
                bed_dt = dt.datetime.fromtimestamp(dm["sleep_start_ts"] / 1000.0, tz=dt.UTC)
                self.assertEqual(bed_dt.strftime("%Y-%m-%d %H:%M"), "2024-05-10 00:30")

                # Existing API row kept its non-null values, while NULL floors_ascended was filled.
                existing_dm = dict(conn.execute("SELECT * FROM daily_metrics WHERE date_iso = '2026-12-25'").fetchone())
                self.assertEqual(existing_dm["steps"], 5224)
                self.assertAlmostEqual(existing_dm["active_kcal"], 548.0, places=1)
                self.assertAlmostEqual(existing_dm["floors_ascended"], 5.0, places=2)

                # Existing VO2 max preserved; historical VO2 + fitness age inserted.
                v_old = dict(conn.execute("SELECT * FROM vo2_max_records WHERE date_iso = '2024-05-10'").fetchone())
                self.assertAlmostEqual(v_old["vo2_max_running"], 46.0, places=1)
                self.assertAlmostEqual(v_old["vo2_max_generic"], 44.0, places=1)
                self.assertAlmostEqual(v_old["fitness_age"], 36.5, places=1)
                v_cur = dict(conn.execute("SELECT * FROM vo2_max_records WHERE date_iso = '2026-12-25'").fetchone())
                self.assertAlmostEqual(v_cur["vo2_max_running"], 43.0, places=1)

                # Activity unit conversions & zero GPS leakage.
                act = dict(conn.execute("SELECT * FROM activities WHERE activity_id = '9001'").fetchone())
                self.assertEqual(act["date_iso"], "2024-05-10")
                self.assertEqual(act["start_time_local"], "2024-05-10 07:00:00")
                self.assertAlmostEqual(act["duration_s"], 1800.0, places=2)
                self.assertAlmostEqual(act["distance_m"], 5000.0, places=2)
                self.assertAlmostEqual(act["elevation_gain_m"], 42.0, places=2)
                self.assertAlmostEqual(act["calories"], 300.0, places=1)
                self.assertNotIn("startLatitude", act["raw_json"])
                raw = json.loads(act["raw_json"])
                self.assertAlmostEqual(raw["averageSpeed"], 2.778, places=3)
                self.assertAlmostEqual(raw["hrTimeInZone_1"], 120.0, places=1)
                self.assertAlmostEqual(raw["hrTimeInZone_2"], 900.0, places=1)

                # Existing activity untouched.
                api_act = dict(conn.execute("SELECT * FROM activities WHERE activity_id = '2001'").fetchone())
                self.assertEqual(api_act["name"], "API Original")
                self.assertEqual(api_act["raw_json"], '{"source":"api"}')

                # Second run is fully idempotent.
                res2 = import_garmin_export(conn, export_root)
                self.assertEqual(res2["activities_inserted"], 0)
                self.assertEqual(res2["activities_skipped_existing"], 2)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
