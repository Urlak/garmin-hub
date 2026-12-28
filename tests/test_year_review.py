"""Offline tests for Year in Review analytics, persistence, zero-PII LLM context, and AI runner."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from garmin_hub.config import Settings
from garmin_hub.db import (
    connect_db,
    count_year_data,
    get_year_review,
    init_db,
    list_available_years,
    upsert_activity,
    upsert_daily_metric,
    upsert_raw_snapshot,
    upsert_vo2_max,
    upsert_year_review_stats,
)
from garmin_hub.year_review import (
    YEAR_REVIEW_STATS_VERSION,
    build_year_review_llm_context,
    build_year_review_prompts,
    compute_year_review_stats,
    parse_year_review_json,
    run_year_review_ai,
)


def _make_llm_settings(data_dir: Path) -> Settings:
    return Settings(
        garmin_api_key="unused",
        garmin_api_key_expires_at="2027-12-01",
        data_dir=data_dir,
        sync_interval_minutes=60,
        mcp_api_key="mcp-test-key",
        llm_provider="openrouter",
        llm_model="deepseek/deepseek-test",
        llm_api_key="sk-test-offline",
        llm_base_url="",
        llm_language="en",
    )


def _seed_year_db(conn, year: int = 2026) -> None:
    now_iso = f"{year}-12-27T12:00:00Z"
    # Seed 10 months (Jan..Oct), 20 days each = 200 days (full enough for is_partial=False).
    for month in range(1, 11):
        for day_num in range(1, 21):
            d = dt.date(year, month, day_num)
            d_iso = d.isoformat()
            is_we = d.weekday() >= 5
            # RHR improves from 56 -> 49, HRV rises from 48 -> 62, sleep improves 6.8h -> 7.6h
            rhr = 56 - int((month - 1) * 0.8)
            hrv = 48.0 + (month - 1) * 1.6
            sleep_s = int((6.8 + (month - 1) * 0.09 + (0.4 if is_we else 0.0)) * 3600)
            steps = 7500 if not is_we else 10200
            upsert_daily_metric(
                conn,
                d_iso,
                {
                    "steps": steps,
                    "step_goal": 9000,
                    "resting_hr": rhr,
                    "hrv_last_night": hrv,
                    "sleep_seconds": sleep_s,
                    "sleep_start_ts": int(
                        dt.datetime(year, month, day_num, 23, 30 if is_we else 0, tzinfo=dt.UTC).timestamp()
                    ),
                    "body_battery_high": 72 + (month % 3) * 6,
                    "stress_avg": 30 - month,
                    "weight_kg": 82.0 - month * 0.3,
                },
                now_iso,
            )
        upsert_vo2_max(
            conn,
            f"{year}-{month:02d}-15",
            {"vo2_max_generic": 44.0 + month * 0.3},
            "daily_vo2_max",
            now_iso,
        )
        # 2 floor_climbing sessions per month (20 total) with improving HRR
        for idx, day_num in enumerate((4, 14)):
            d_iso = f"{year}-{month:02d}-{day_num:02d}"
            drop = 18 + month
            end_dt = dt.datetime(year, month, day_num, 8, 30, 0, tzinfo=dt.UTC)
            end_ms = end_dt.timestamp() * 1000.0
            hr_vals = [
                [end_ms - 60_000, 150],
                [end_ms + 60_000, 150 - drop * 0.6],
                [end_ms + 120_000, 150 - drop],
                [end_ms + 240_000, 150 - drop - 6],
            ]
            upsert_raw_snapshot(conn, "daily_heart_rate", d_iso, {"heartRateValues": hr_vals}, now_iso)
            upsert_activity(
                conn,
                {
                    "activity_id": f"fc-{month}-{idx}",
                    "start_time_utc": f"{d_iso} 08:00:00",
                    "start_time_local": f"{d_iso} 08:00:00",
                    "date_iso": d_iso,
                    "activity_type": "floor_climbing",
                    "name": f"SECRET STAIRS {month}-{idx}",
                    "duration_s": 1800.0,
                    "elevation_gain_m": 120.0 + month * 5,
                    "avg_hr": 140.0,
                    "max_hr": 162.0,
                    "training_load": 58.0,
                    "raw_json": json.dumps({"endTimeGMT": f"{d_iso} 08:30:00"}),
                },
                now_iso,
            )
    # Add a casual walk and motorized ride to confirm they stay out of training sports
    upsert_activity(
        conn,
        {
            "activity_id": "walk-1",
            "date_iso": f"{year}-06-10",
            "activity_type": "walking",
            "name": "PRIVATE WALK",
            "duration_s": 2400.0,
            "distance_m": 3200.0,
            "raw_json": "{}",
        },
        now_iso,
    )
    upsert_activity(
        conn,
        {
            "activity_id": "moto-1",
            "date_iso": f"{year}-07-10",
            "activity_type": "motorcycling_v2",
            "name": "PRIVATE RIDE",
            "duration_s": 3600.0,
            "distance_m": 45000.0,
            "raw_json": "{}",
        },
        now_iso,
    )
    upsert_activity(
        conn,
        {
            "activity_id": "kayak-1",
            "date_iso": f"{year}-08-10",
            "activity_type": "kayaking_v2",
            "name": "PRIVATE KAYAK",
            "duration_s": 3600.0,
            "distance_m": 6000.0,
            "raw_json": "{}",
        },
        now_iso,
    )
    conn.commit()


class TestYearReview(unittest.TestCase):
    def test_full_year_stats_shifts_heatmap_patterns_and_zero_pii(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                _seed_year_db(conn, 2026)
                years = list_available_years(conn, today=dt.date(2026, 12, 27))
                self.assertEqual(years, [2026])
                days_cnt, act_cnt = count_year_data(conn, 2026)
                self.assertEqual(days_cnt, 200)
                self.assertEqual(act_cnt, 23)

                stats = compute_year_review_stats(conn, 2026, today=dt.date(2026, 12, 27))
                self.assertFalse(stats["coverage"]["is_partial"])
                self.assertTrue(stats["coverage"]["is_ytd"])
                self.assertEqual(stats["coverage"]["active_months"], 10)
                self.assertEqual(stats["coverage"]["training_count"], 21)
                self.assertEqual(len(stats["heatmap"]), 365)

                # Completed past year has is_ytd=False
                past_stats = compute_year_review_stats(conn, 2026, today=dt.date(2027, 1, 5))
                self.assertFalse(past_stats["coverage"]["is_ytd"])
                self.assertEqual(stats["meta"]["stats_version"], YEAR_REVIEW_STATS_VERSION)

                # Near-complete coverage (362/365) must never round up to 100.0
                for d_idx in range(362):
                    d_iso = (dt.date(2025, 1, 1) + dt.timedelta(days=d_idx)).isoformat()
                    upsert_daily_metric(conn, d_iso, {"steps": 5000}, "2026-01-01T00:00:00Z")
                conn.commit()
                near_full = compute_year_review_stats(conn, 2025, today=dt.date(2026, 1, 5))
                self.assertEqual(near_full["coverage"]["days_with_data"], 362)
                self.assertEqual(near_full["coverage"]["calendar_days_elapsed"], 365)
                self.assertEqual(near_full["coverage"]["coverage_pct"], 99.2)

                # Outlier-resistant sleep median: one 1.0h night among 8.0h nights stays at 8.0h.
                for d_idx in range(1, 10):
                    d_iso = dt.date(2024, 5, d_idx).isoformat()
                    sl_s = 3600 if d_idx == 1 else 8 * 3600
                    upsert_daily_metric(conn, d_iso, {"steps": 5000, "sleep_seconds": sl_s}, "2025-01-01T00:00:00Z")
                conn.commit()
                med_stats = compute_year_review_stats(conn, 2024, today=dt.date(2025, 1, 5))
                may = next(m for m in med_stats["trajectory"]["monthly"] if m["month"] == 5)
                self.assertEqual(may["sleep_hours_median"], 8.0)
                self.assertEqual(med_stats["patterns"]["weekday_vs_weekend"]["weekday"]["sleep_hours_median"], 8.0)
                self.assertEqual(med_stats["patterns"]["weekday_vs_weekend"]["weekend"]["sleep_hours_median"], 8.0)

                shifts = {s["metric"]: s for s in stats["trajectory"]["shifts"]}
                for sh in shifts.values():
                    decimals = 1 if sh["metric"] in {"sleep", "weight", "vo2_max"} else 0
                    self.assertEqual(sh["delta"], round(sh["end"] - sh["start"], decimals))
                self.assertEqual(shifts["rhr"]["direction"], "improving")
                self.assertEqual(shifts["hrv"]["direction"], "improving")
                self.assertEqual(shifts["vo2_max"]["direction"], "improving")
                self.assertEqual(shifts["hrr"]["direction"], "improving")
                self.assertEqual(shifts["weight"]["direction"], "neutral")

                self.assertIsNotNone(stats["seasons"]["best_month"])
                self.assertIsNotNone(stats["seasons"]["most_active_month"])
                self.assertGreater(stats["seasons"]["longest_workout_week_streak"], 0)

                patterns = stats["patterns"]
                self.assertGreater(
                    patterns["weekday_vs_weekend"]["weekend"]["steps_avg"],
                    patterns["weekday_vs_weekend"]["weekday"]["steps_avg"],
                )
                self.assertIn("workout_day_pct", patterns["weekday_vs_weekend"]["weekday"])
                self.assertIn("workout_share_pct", patterns["weekday_vs_weekend"]["weekend"])
                self.assertIsNotNone(patterns["post_hard_workout"])
                self.assertGreaterEqual(patterns["post_hard_workout"]["hard_days"], 5)
                habits = patterns["consistency"]["habits"]
                self.assertTrue(habits)
                for hb in habits:
                    self.assertIn("hits", hb)
                    self.assertIn("total", hb)
                    self.assertIn(hb["unit"], {"days", "weeks"})

                sports = stats["sports"]["by_sport"]
                sport_keys = [s["sport"] for s in sports]
                self.assertNotIn("motorcycling_v2", sport_keys)
                self.assertEqual(sports[0]["sport"], "floor_climbing")
                self.assertEqual(sports[0]["sessions"], 20)
                kayak = next(s for s in sports if s["sport"] == "kayaking_v2")
                self.assertEqual(kayak["label"], "Kayaking")

                serialized_stats = json.dumps(stats)
                self.assertNotIn("SECRET STAIRS", serialized_stats)
                self.assertNotIn("PRIVATE WALK", serialized_stats)
                self.assertNotIn("PRIVATE RIDE", serialized_stats)
                self.assertNotIn("PRIVATE KAYAK", serialized_stats)

                digest = build_year_review_llm_context(stats)
                self.assertNotIn("heatmap", digest)
                self.assertNotIn("SECRET STAIRS", json.dumps(digest))
                self.assertLess(len(json.dumps(digest, separators=(",", ":"))), 6000)
            finally:
                conn.close()

    def test_partial_year_daytime_only_gates_correlations_and_domains(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                for day_num in range(1, 21):
                    d_iso = f"2026-12-{day_num:02d}"
                    upsert_daily_metric(
                        conn,
                        d_iso,
                        {"steps": 8000, "step_goal": 10000, "resting_hr": 54, "stress_avg": 26},
                        "2026-12-20T12:00:00Z",
                    )
                conn.commit()
                stats = compute_year_review_stats(conn, 2026, today=dt.date(2026, 12, 27))
                self.assertTrue(stats["coverage"]["is_partial"])
                self.assertEqual(stats["coverage"]["backfill_hint_days"], 365)
                self.assertIn("sleep", stats["coverage"]["unavailable_domains"])
                self.assertIn("hrv", stats["coverage"]["unavailable_domains"])
                self.assertIsNone(stats["patterns"]["post_hard_workout"])
                habit_keys = [h["key"] for h in stats["patterns"]["consistency"]["habits"]]
                self.assertNotIn("sleep_7h_pct", habit_keys)
            finally:
                conn.close()

    def test_run_year_review_ai_and_recalc_preserves_ai(self) -> None:
        canned = {
            "headline": "A steady year of stronger recovery and consistent climbing",
            "archetype": "Steady Rebuilder",
            "overview": "Across 200 tracked days your resting HR dropped and HRV climbed steadily.",
            "chapters": [
                {"title": "Base Building", "period": "Jan–Apr", "insight": "Consistent aerobic stairs set the baseline."}
            ],
            "what_worked": ["Consistent weekly training", "Solid weekend sleep buffer"],
            "blind_spot": "Late-week stress occasionally dipped next-day readiness.",
            "next_year_focus": ["Keep easy/hard balance", "Backfill winter months"],
        }

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(canned)}}],
                    "usage": {"prompt_tokens": 420, "completion_tokens": 180, "cost": 0.0004},
                },
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                _seed_year_db(conn, 2026)
                settings = _make_llm_settings(data_dir)
                out = run_year_review_ai(
                    conn,
                    settings,
                    2026,
                    today=dt.date(2026, 12, 27),
                    transport=httpx.MockTransport(_handler),
                )
                self.assertEqual(out["ai_review"]["archetype"], "Steady Rebuilder")

                # Re-running stats upsert after new day preserves AI review and exposes coverage diff
                upsert_year_review_stats(
                    conn,
                    year=2026,
                    coverage_days=201,
                    activity_count=21,
                    computed_at="2026-12-28T00:00:00Z",
                    stats={"coverage": {"days_with_data": 201}},
                )
                conn.commit()
                saved = get_year_review(conn, 2026)
                assert saved is not None
                self.assertIsNotNone(saved["ai_review"])
                self.assertEqual(saved["ai_coverage_days"], 200)
                self.assertEqual(saved["coverage_days"], 201)

                llm_row = conn.execute("SELECT window_days, status FROM llm_runs LIMIT 1").fetchone()
                self.assertEqual(llm_row["window_days"], 365)
                self.assertEqual(llm_row["status"], "ok")
            finally:
                conn.close()

    def test_parse_year_review_json_handles_fences_and_rejects_empty(self) -> None:
        raw = '```json\n{"headline":"Hi","archetype":"Builder","overview":"Solid year.","chapters":[],"what_worked":["A"],"blind_spot":"B","next_year_focus":["C"]}\n```'
        parsed = parse_year_review_json(raw)
        self.assertEqual(parsed["headline"], "Hi")
        self.assertEqual(parsed["archetype"], "Builder")
        # Legacy string blind_spot wraps into a list
        self.assertEqual(parsed["blind_spot"], ["B"])
        raw_list = '{"headline":"Hi","archetype":"Builder","overview":"Solid.","chapters":[],"what_worked":["A"],"blind_spot":["Risk 1","Risk 2"],"next_year_focus":["C"]}'
        self.assertEqual(parse_year_review_json(raw_list)["blind_spot"], ["Risk 1", "Risk 2"])
        sys_prompt, _ = build_year_review_prompts({"coverage": {"is_partial": False}})
        self.assertIn("CORRELATION VS CAUSATION", sys_prompt)
        with self.assertRaises(ValueError):
            parse_year_review_json('{"archetype": "Empty"}')

    def test_sleep_shift_threshold_and_weekday_skew_caption(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                now_iso = "2026-12-27T12:00:00Z"
                # Jan avg sleep 7.2h, Feb avg sleep 7.0h -> delta -0.2h must be declining
                for m, sl_h in ((1, 7.2), (2, 7.0)):
                    for d in range(1, 22):
                        d_obj = dt.date(2026, m, d)
                        upsert_daily_metric(
                            conn,
                            d_obj.isoformat(),
                            {"steps": 8000, "sleep_seconds": int(sl_h * 3600), "stress_avg": 30},
                            now_iso,
                        )
                        # Place all workouts on weekdays to trigger weekday skew caption
                        if d_obj.weekday() < 5 and d % 2 == 1:
                            upsert_activity(
                                conn,
                                {
                                    "activity_id": f"wk-{m}-{d}",
                                    "date_iso": d_obj.isoformat(),
                                    "activity_type": "running",
                                    "name": "PRIVATE",
                                    "duration_s": 1800.0,
                                    "raw_json": "{}",
                                },
                                now_iso,
                            )
                conn.commit()
                stats = compute_year_review_stats(conn, 2026, today=dt.date(2026, 12, 27))
                sleep_sh = next(s for s in stats["trajectory"]["shifts"] if s["metric"] == "sleep")
                self.assertEqual(sleep_sh["delta"], -0.2)
                self.assertEqual(sleep_sh["direction"], "declining")
                we = stats["patterns"]["weekday_vs_weekend"]
                self.assertGreater(we["weekday"]["workout_day_pct"], we["weekend"]["workout_day_pct"])
                self.assertIn("weekdays", we["summary"].lower())
            finally:
                conn.close()

    def test_trimp_fallback_when_native_training_load_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                now_iso = "2026-12-27T12:00:00Z"
                for day_num in range(1, 21):
                    d_iso = f"2026-09-{day_num:02d}"
                    upsert_daily_metric(
                        conn,
                        d_iso,
                        {
                            "steps": 7000,
                            "resting_hr": 58,
                            "hrv_last_night": 42.0,
                            "sleep_seconds": 25200,
                            "body_battery_high": 75,
                            "stress_avg": 28,
                        },
                        now_iso,
                    )
                    if day_num % 3 == 0:
                        # training_load is None (e.g. Venu/Vivoactive); raw_json carries HR zone durations
                        upsert_activity(
                            conn,
                            {
                                "activity_id": f"venu-{day_num}",
                                "date_iso": d_iso,
                                "activity_type": "indoor_cardio",
                                "name": "PRIVATE CARDIO",
                                "duration_s": 3600.0,
                                "avg_hr": 142.0,
                                "training_load": None,
                                "raw_json": json.dumps(
                                    {
                                        "hrTimeInZone_2": 1800,
                                        "hrTimeInZone_3": 1200,
                                        "hrTimeInZone_4": 600,
                                    }
                                ),
                            },
                            now_iso,
                        )
                # Another month with more steps but zero workouts should NOT beat Sep
                for day_num in range(1, 21):
                    upsert_daily_metric(
                        conn,
                        f"2026-11-{day_num:02d}",
                        {"steps": 12000, "resting_hr": 60, "body_battery_high": 70},
                        now_iso,
                    )
                conn.commit()
                stats = compute_year_review_stats(conn, 2026, today=dt.date(2026, 12, 27))
                sep = next(m for m in stats["trajectory"]["monthly"] if m["month"] == 9)
                self.assertGreater(sep["training_load_total"], 0.0)
                self.assertEqual(stats["seasons"]["most_active_month"]["label"], "Sep")
                self.assertGreater(stats["seasons"]["most_active_month"]["load"], 0.0)
                self.assertIsNotNone(stats["patterns"]["post_hard_workout"])
                self.assertGreaterEqual(stats["patterns"]["post_hard_workout"]["hard_days"], 5)
                self.assertTrue(any(c["load_lvl"] > 0 for c in stats["heatmap"]))
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
