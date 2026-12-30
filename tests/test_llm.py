"""Offline tests for provider-agnostic LLM daily briefs, compare-llm, CLI dry-run, and post-sync brief trigger."""

from __future__ import annotations

import datetime as dt
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import httpx

from garmin_hub.cli import _maybe_run_daily_brief, main as cli_main
from garmin_hub.config import Settings
from garmin_hub.db import (
    USER_TZ_OFFSET_KEY,
    connect_db,
    get_sync_state,
    init_db,
    insert_llm_run,
    set_sync_state,
    upsert_activity,
    upsert_daily_metric,
    upsert_vo2_max,
    user_now,
)
from garmin_hub.llm import (
    build_analysis_context,
    build_prompts,
    compare_models,
    estimate_cost_usd,
    format_comparison_table,
    parse_brief_json,
    parse_model_spec,
    resolve_api_key,
    run_daily_brief,
)
from garmin_hub.snapshot import build_snapshot


def _seed_sample_db(conn) -> dt.date:
    today = dt.date(2026, 12, 22)
    now_iso = "2026-12-22T12:00:00Z"
    upsert_daily_metric(
        conn,
        today.isoformat(),
        {
            "steps": 9200,
            "step_goal": 10000,
            "resting_hr": 50,
            "hrv_last_night": 58.0,
            "hrv_status": "BALANCED",
            "sleep_seconds": 26400,
            "sleep_score": 82,
            "body_battery_high": 89,
            "body_battery_low": 35,
            "body_battery_latest": 60,
            "stress_avg": 23,
            "active_kcal": 430.0,
            "intensity_moderate_min": 30,
            "intensity_vigorous_min": 10,
            "floors_ascended": 8.0,
        },
        now_iso,
    )
    upsert_vo2_max(
        conn,
        today.isoformat(),
        {"vo2_max_generic": 47.5, "fitness_age": 35.0},
        "daily_vo2_max",
        now_iso,
    )
    upsert_activity(
        conn,
        {
            "activity_id": "act-99",
            "start_time_utc": "2026-12-22 07:00:00",
            "start_time_local": "2026-12-22 07:00:00",
            "date_iso": today.isoformat(),
            "activity_type": "running",
            "name": "SECRET HOME NEIGHBORHOOD RUN",
            "duration_s": 1800.0,
            "distance_m": 5000.0,
            "avg_hr": 144.0,
            "max_hr": 162.0,
            "calories": 360.0,
            "elevation_gain_m": 20.0,
            "vo2_max": 47.5,
            "training_load": 62.0,
            "aerobic_te": 3.0,
            "anaerobic_te": 0.2,
            "diff_body_battery": -9.0,
            "raw_json": json.dumps(
                {
                    "startLatitude": 40.7128,
                    "startLongitude": -74.0060,
                    "trainingEffectLabel": "AEROBIC_BASE",
                }
            ),
        },
        now_iso,
    )
    conn.commit()
    return today


def _valid_brief_json(**overrides) -> str:
    payload = {
        "headline": "Steady recovery — good day for moderate effort",
        "status_badge": "green",
        "deviations": ["Sleep 7h 20m", "RHR 50 bpm"],
        "recommendation": "Keep today aerobic and maintain hydration.",
        "watch_outs": ["Monitor evening stress"],
    }
    payload.update(overrides)
    return json.dumps(payload)


class TestLlmBriefAndBenchmark(unittest.TestCase):
    def test_context_excludes_activity_names_and_gps(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                ctx = build_analysis_context(conn, window_days=14, today=today)
            finally:
                conn.close()

        serialized = json.dumps(ctx)
        self.assertNotIn("SECRET HOME NEIGHBORHOOD RUN", serialized)
        self.assertNotIn("40.7128", serialized)
        self.assertNotIn("-74.006", serialized)
        self.assertEqual(len(ctx["recent_activities"]), 1)
        self.assertEqual(ctx["recent_activities"][0]["activity_type"], "running")
        self.assertEqual(ctx["recent_activities"][0]["effort_tag"], "Aerobic base")
        self.assertIn("insights", ctx)
        self.assertIn("health_signals", ctx["insights"])
        self.assertIn("sleep", ctx["insights"])
        self.assertIn("streaks", ctx["insights"])
        self.assertEqual(ctx["today"]["sleep_duration"], "7h 20m")
        for excluded_key in ("steps", "step_goal", "active_kcal", "active_minutes", "floors_ascended"):
            self.assertNotIn(excluded_key, ctx["today"])
        self.assertNotIn("sleep_seconds", serialized)
        self.assertNotIn("sleep_debt_7d_min", serialized)
        self.assertNotIn("next_sleep_need_min", serialized)

    def test_parse_brief_json_strips_fences_and_validates(self) -> None:
        fenced = (
            "```json\n"
            + _valid_brief_json(
                status_badge="RED",
                whats_off="Short sleep with 696 min debt and 530 minutes needed tonight.",
                likely_causes=["Accumulated sleep deficit", "Late stress", "Mild dehydration", "Extra trimmed"],
                deviations=["a", "b", "c", "d", "e"],
                watch_outs=["Goal 150 min/week stays intact; debt 600 min -> human"],
            )
            + "\n```"
        )
        parsed = parse_brief_json(fenced)
        self.assertEqual(parsed["status_badge"], "red")
        self.assertEqual(len(parsed["deviations"]), 4)
        self.assertEqual(len(parsed["likely_causes"]), 3)
        self.assertIn("11h 36m", parsed["whats_off"])
        self.assertIn("8h 50m", parsed["whats_off"])
        self.assertNotIn("696 min", parsed["whats_off"])
        self.assertIn("150 min/week", parsed["watch_outs"][0])
        self.assertIn("10h", parsed["watch_outs"][0])

        # Legacy brief JSON without new fields remains valid.
        legacy = parse_brief_json(_valid_brief_json())
        self.assertEqual(legacy["whats_off"], "")
        self.assertEqual(legacy["likely_causes"], [])
        self.assertEqual(legacy["watch_outs"], ["Monitor evening stress"])

        # New bulleted array format works and humanizes large minute totals.
        bulleted = parse_brief_json(
            json.dumps(
                {
                    "headline": "Take it easy — protect sleep",
                    "status_badge": "yellow",
                    "whats_off": ["Sleep debt 696 min (~1.5 nights)", "SpO2 dipped < 90%", "BB low 5", "Trimmed 4th"],
                    "recommendation": ["Load: Easy walk only", "Tonight: Aim for 510 min", "Watch: Re-check SpO2", "Extra"],
                    "deviations": [],
                    "watch_outs": [],
                }
            )
        )
        self.assertIsInstance(bulleted["whats_off"], list)
        self.assertEqual(len(bulleted["whats_off"]), 3)
        self.assertIn("11h 36m", bulleted["whats_off"][0])
        self.assertIsInstance(bulleted["recommendation"], list)
        self.assertEqual(len(bulleted["recommendation"]), 3)
        self.assertIn("8h 30m", bulleted["recommendation"][1])

        with self.assertRaises(ValueError):
            parse_brief_json("not json")
        with self.assertRaises(ValueError):
            parse_brief_json(json.dumps({"headline": "Only headline"}))

    def test_resolve_api_key_and_model_spec_and_pricing(self) -> None:
        self.assertEqual(resolve_api_key("ollama", "", env={}), "")
        self.assertEqual(resolve_api_key("openai_compatible", "", base_url="http://127.0.0.1:8000/v1", env={}), "")
        self.assertEqual(
            resolve_api_key("openrouter", "", env={"OPENROUTER_API_KEY": "or-key", "LLM_API_KEY": "fallback"}),
            "or-key",
        )
        with self.assertRaises(ValueError):
            resolve_api_key("deepseek", "", env={})

        self.assertEqual(parse_model_spec("openrouter:deepseek/deepseek-chat:free"), ("openrouter", "deepseek/deepseek-chat:free"))
        self.assertEqual(parse_model_spec("ollama:llama3.1:8b"), ("ollama", "llama3.1:8b"))
        self.assertEqual(parse_model_spec("deepseek/deepseek-chat", default_provider="openrouter"), ("openrouter", "deepseek/deepseek-chat"))

        self.assertEqual(estimate_cost_usd("openrouter/model", 1000, 500, provider_cost=0.00123), 0.00123)
        self.assertAlmostEqual(estimate_cost_usd("deepseek/deepseek-chat", 1000, 1000) or 0.0, 0.00137, places=6)

    def test_openrouter_deepseek_gemini_and_snapshot_integration(self) -> None:
        seen_requests: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append((str(request.url), request.headers.get("authorization", "") or request.headers.get("x-goog-api-key", "")))
            if "openrouter.ai" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": _valid_brief_json()}}],
                        "usage": {"prompt_tokens": 420, "completion_tokens": 110, "cost": 0.00042},
                    },
                )
            if "api.deepseek.com" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": _valid_brief_json(headline="DeepSeek ok")}}],
                        "usage": {"prompt_tokens": 400, "completion_tokens": 90},
                    },
                )
            if "generativelanguage.googleapis.com" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "candidates": [{"content": {"parts": [{"text": _valid_brief_json(headline="Gemini ok")}]}}],
                        "usageMetadata": {"promptTokenCount": 410, "candidatesTokenCount": 100},
                    },
                )
            return httpx.Response(500, text="unexpected url")

        client = httpx.Client(transport=httpx.MockTransport(handler))
        env = {"OPENROUTER_API_KEY": "or-test", "DEEPSEEK_API_KEY": "ds-test", "GEMINI_API_KEY": "gem-test"}
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)

                _, or_res = run_daily_brief(conn, provider="openrouter", model="deepseek/deepseek-chat", today=today, env=env, client=client)
                self.assertEqual(or_res.status, "ok")
                self.assertEqual(or_res.cost_usd, 0.00042)
                self.assertEqual(or_res.input_tokens, 420)

                _, ds_res = run_daily_brief(conn, provider="deepseek", model="deepseek-chat", today=today, env=env, client=client)
                self.assertEqual(ds_res.status, "ok")
                self.assertEqual(ds_res.summary["headline"], "DeepSeek ok")
                self.assertIsNotNone(ds_res.cost_usd)

                _, gm_res = run_daily_brief(conn, provider="gemini", model="gemini-2.5-flash", today=today, env=env, client=client)
                self.assertEqual(gm_res.status, "ok")
                self.assertEqual(gm_res.summary["headline"], "Gemini ok")
                self.assertEqual(gm_res.output_tokens, 100)

                snap = build_snapshot(conn, today=today)
                self.assertIsNotNone(snap["llm_brief"])
                self.assertEqual(snap["llm_brief"]["headline"], "Gemini ok")
                self.assertEqual(snap["llm_brief"]["model"], "gemini-2.5-flash")
            finally:
                conn.close()
                client.close()

        self.assertEqual(len(seen_requests), 3)
        self.assertEqual(seen_requests[0][1], "Bearer or-test")
        self.assertEqual(seen_requests[1][1], "Bearer ds-test")
        self.assertEqual(seen_requests[2][1], "gem-test")

    def test_error_logged_and_compare_models_isolates_failures(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if "bad-model" in request.content.decode("utf-8"):
                return httpx.Response(500, text="upstream boom")
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": _valid_brief_json(headline="Good model")}}],
                    "usage": {"prompt_tokens": 300, "completion_tokens": 80, "cost": 0.0002},
                },
            )

        client = httpx.Client(transport=httpx.MockTransport(handler))
        env = {"OPENROUTER_API_KEY": "or-test"}
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)

                results = compare_models(
                    conn,
                    specs=["openrouter:bad-model", "openrouter:good-model"],
                    save=False,
                    today=today,
                    env=env,
                    client=client,
                )
                self.assertEqual([r.status for r in results], ["error", "ok"])
                self.assertIn("HTTP 500", results[0].error_text or "")
                table = format_comparison_table(results)
                self.assertIn("bad-model", table)
                self.assertIn("Good model", table)
                # save=False must not write to llm_runs
                count = conn.execute("SELECT COUNT(*) FROM llm_runs").fetchone()[0]
                self.assertEqual(count, 0)

                _, err_res = run_daily_brief(
                    conn,
                    provider="openrouter",
                    model="bad-model",
                    today=today,
                    env=env,
                    client=client,
                )
                self.assertEqual(err_res.status, "error")
                row = conn.execute("SELECT status, error_text FROM llm_runs").fetchone()
                self.assertEqual(row["status"], "error")
                self.assertIn("HTTP 500", row["error_text"])
            finally:
                conn.close()
                client.close()

    def test_cli_analyze_dry_run_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                _seed_sample_db(conn)
            finally:
                conn.close()

            buf = io.StringIO()
            with mock.patch.dict("os.environ", {"DATA_DIR": str(data_dir), "LLM_PROVIDER": "none"}, clear=True):
                with redirect_stdout(buf):
                    rc = cli_main(["analyze", "--dry-run", "--window-days", "14"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertGreater(payload["estimated_prompt_tokens"], 0)
            self.assertNotIn("SECRET HOME NEIGHBORHOOD RUN", buf.getvalue())

    def _brief_settings(self, data_dir: Path) -> Settings:
        return Settings(
            garmin_api_key="unused",
            garmin_api_key_expires_at="",
            mcp_api_key="",
            data_dir=data_dir,
            sync_interval_minutes=60,
            llm_provider="openrouter",
            llm_model="deepseek/deepseek-chat",
            llm_api_key="or-test",
            llm_base_url="",
            llm_language="en",
        )

    def test_brief_on_sleep_arrival_then_once_more_after_new_workout(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)  # has today's sleep + a run that ended 07:30Z
                settings = self._brief_settings(data_dir)
                fake_result = mock.Mock(status="ok", provider="openrouter", model="deepseek/deepseek-chat", error_text=None)
                with mock.patch("garmin_hub.cli.run_daily_brief", return_value=(1, fake_result)) as patched:
                    # Sleep is in -> brief #1 immediately, no hour gate
                    self.assertIs(_maybe_run_daily_brief(conn, settings, now=dt.datetime.combine(today, dt.time(5, 40))), fake_result)
                    set_sync_state(conn, "last_llm_brief_at", "2026-12-22T10:00:00Z", "2026-12-22T10:00:00Z")
                    # Record saved workout_review for seeded morning run (act-99) so 09:00 check skips cleanly
                    insert_llm_run(
                        conn,
                        created_at="2026-12-22T08:00:00Z",
                        window_days=14,
                        provider="openrouter",
                        model="deepseek/deepseek-chat",
                        prompt_hash="seed",
                        input_tokens=100,
                        output_tokens=50,
                        cost_usd=0.0002,
                        latency_ms=400,
                        summary_json=json.dumps({"workout_review": {"activity_id": "act-99", "headline": "Seeded review"}}),
                        status="ok",
                        error_text=None,
                    )
                    conn.commit()

                    # No new workout since brief #1 -> skipped
                    self.assertIsNone(_maybe_run_daily_brief(conn, settings, now=dt.datetime.combine(today, dt.time(9, 0))))

                    # Workout finished after brief #1 -> deferred until end + 12m (17:52Z)
                    upsert_activity(
                        conn,
                        {"activity_id": "act-100", "start_time_utc": "2026-12-22 17:00:00", "date_iso": today.isoformat(),
                         "duration_s": 2400.0, "raw_json": "{}"},
                        "2026-12-22T18:00:00Z",
                    )
                    conn.commit()
                    # 17:45Z is only +5m after 17:40Z end -> deferred
                    self.assertIsNone(_maybe_run_daily_brief(conn, settings, now=dt.datetime(2026, 12, 22, 17, 45, tzinfo=dt.UTC)))
                    # 17:55Z is +15m after end -> runs brief #2
                    self.assertIs(_maybe_run_daily_brief(conn, settings, now=dt.datetime(2026, 12, 22, 17, 55, tzinfo=dt.UTC)), fake_result)

                    # Second workout after brief #2 triggers brief #3
                    set_sync_state(conn, "last_llm_brief_at", "2026-12-22T18:00:00Z", "2026-12-22T18:00:00Z")
                    upsert_activity(
                        conn,
                        {"activity_id": "act-101", "start_time_utc": "2026-12-22 18:10:00", "date_iso": today.isoformat(),
                         "duration_s": 600.0, "raw_json": "{}"},
                        "2026-12-22T18:25:00Z",
                    )
                    conn.commit()
                    self.assertIs(_maybe_run_daily_brief(conn, settings, now=dt.datetime(2026, 12, 22, 18, 35, tzinfo=dt.UTC)), fake_result)
                    self.assertEqual(patched.call_count, 3)
                    self.assertEqual(get_sync_state(conn)["llm_briefs_today"], "3")

                    # No hard daily cap: even after 15 briefs today, a new finished workout still triggers
                    set_sync_state(conn, "llm_briefs_today", "15", "2026-12-22T19:00:00Z")
                    set_sync_state(conn, "last_llm_brief_at", "2026-12-22T19:00:00Z", "2026-12-22T19:00:00Z")
                    upsert_activity(
                        conn,
                        {"activity_id": "act-102", "start_time_utc": "2026-12-22 19:10:00", "date_iso": today.isoformat(),
                         "duration_s": 600.0, "raw_json": "{}"},
                        "2026-12-22T19:25:00Z",
                    )
                    conn.commit()
                    self.assertIs(_maybe_run_daily_brief(conn, settings, now=dt.datetime(2026, 12, 22, 19, 35, tzinfo=dt.UTC)), fake_result)
                    self.assertEqual(patched.call_count, 4)
                    self.assertEqual(get_sync_state(conn)["llm_briefs_today"], "16")

                    # Training activity missing workout_review triggers even when last_llm_brief_at is later
                    set_sync_state(conn, "last_llm_brief_at", "2026-12-22T23:00:00Z", "2026-12-22T23:00:00Z")
                    upsert_activity(
                        conn,
                        {"activity_id": "run-missing", "activity_type": "running", "start_time_utc": "2026-12-22 14:00:00",
                         "date_iso": today.isoformat(), "duration_s": 1200.0, "raw_json": "{}"},
                        "2026-12-22T14:30:00Z",
                    )
                    conn.commit()
                    self.assertIs(_maybe_run_daily_brief(conn, settings, now=dt.datetime(2026, 12, 22, 23, 5, tzinfo=dt.UTC)), fake_result)
                    self.assertEqual(patched.call_count, 5)

                    # Once workout_review is saved for that activity_id, repeat sync does NOT re-trigger
                    insert_llm_run(
                        conn,
                        created_at="2026-12-22T23:06:00Z",
                        window_days=14,
                        provider="openrouter",
                        model="deepseek/deepseek-chat",
                        prompt_hash="abc",
                        input_tokens=100,
                        output_tokens=50,
                        cost_usd=0.0002,
                        latency_ms=500,
                        summary_json=json.dumps({"workout_review": {"activity_id": "run-missing", "headline": "Good start"}}),
                        status="ok",
                        error_text=None,
                    )
                    conn.commit()
                    self.assertIsNone(_maybe_run_daily_brief(conn, settings, now=dt.datetime(2026, 12, 22, 23, 10, tzinfo=dt.UTC)))
                    # force=True always runs regardless of gates
                    self.assertIs(_maybe_run_daily_brief(conn, settings, now=dt.datetime(2026, 12, 22, 23, 10, tzinfo=dt.UTC), force=True), fake_result)
                    self.assertEqual(patched.call_count, 6)
            finally:
                conn.close()

    def test_brief_without_sleep_falls_back_at_noon(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                today = dt.date(2026, 12, 22)
                settings = self._brief_settings(data_dir)
                fake_result = mock.Mock(status="ok", provider="openrouter", model="deepseek/deepseek-chat", error_text=None)
                with mock.patch("garmin_hub.cli.run_daily_brief", return_value=(1, fake_result)) as patched:
                    self.assertIsNone(_maybe_run_daily_brief(conn, settings, now=dt.datetime.combine(today, dt.time(11, 50))))
                    self.assertIs(_maybe_run_daily_brief(conn, settings, now=dt.datetime.combine(today, dt.time(12, 15))), fake_result)
                    self.assertEqual(patched.call_count, 1)
                    self.assertEqual(get_sync_state(conn)["last_llm_brief_date"], today.isoformat())
            finally:
                conn.close()

    def test_user_now_and_context_respect_user_tz_offset_across_utc_midnight(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                set_sync_state(conn, USER_TZ_OFFSET_KEY, "-300", "2026-12-23T01:00:00Z")
                upsert_daily_metric(conn, "2026-12-22", {"steps": 6400, "sleep_seconds": 25200}, "2026-12-23T01:00:00Z")
                conn.commit()

                now_utc = dt.datetime(2026, 12, 23, 2, 0, tzinfo=dt.UTC)
                local_dt = user_now(conn, now=now_utc)
                self.assertEqual(local_dt.date(), dt.date(2026, 12, 22))
                self.assertEqual(local_dt.hour, 21)

                ctx = build_analysis_context(conn, window_days=7, today=local_dt.date())
                self.assertEqual(ctx["as_of_date"], "2026-12-22")
            finally:
                conn.close()

    def test_daytime_only_context_and_prompt_include_data_coverage_rule(self) -> None:
        today = dt.date(2026, 12, 23)
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                for off in range(10):
                    day = (today - dt.timedelta(days=off)).isoformat()
                    upsert_daily_metric(
                        conn,
                        day,
                        {"steps": 8000, "resting_hr": 56, "body_battery_high": 80, "stress_avg": 25},
                        "2026-12-23T12:00:00Z",
                    )
                conn.commit()
                ctx = build_analysis_context(conn, window_days=7, today=today)
            finally:
                conn.close()

        dc = ctx["insights"]["data_coverage"]
        self.assertEqual(dc["wear_pattern"], "daytime_only")
        self.assertIn("sleep", dc["unavailable_domains"])
        self.assertIn("hrv", dc["unavailable_domains"])
        self.assertNotIn("sleep", ctx["insights"])
        self.assertNotIn("hrv_corridor", ctx["insights"])
        self.assertEqual(ctx["insights"]["health_signals"]["available_count"], 1)
        self.assertEqual(ctx["today"]["readiness"]["confidence"], "low")

        sys_prompt, _user_prompt = build_prompts(ctx, language="en")
        self.assertIn("DATA COVERAGE RULE", sys_prompt)
        self.assertIn("unavailable_domains", sys_prompt)

    def test_context_includes_phase5_analytics_and_excludes_watch_strength_summary(self) -> None:
        today = dt.date(2026, 12, 23)
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                for off in range(15, -1, -1):
                    day = (today - dt.timedelta(days=off)).isoformat()
                    upsert_daily_metric(
                        conn,
                        day,
                        {
                            "steps": 8000,
                            "resting_hr": 52,
                            "weight_kg": 80.0 - (15 - off) * 0.05 if off % 3 == 0 else None,
                            "total_kcal": 2400.0,
                            "wear_hours": 22.0,
                            "sleep_seconds": None if off == 0 else 25200,
                            "sleep_need_min": None if off == 0 else 480,
                            "sleep_need_factors_json": None
                            if off == 0
                            else json.dumps({"hrv_adjustment": "INCREASING", "sleep_history_adjustment": "INCREASING_LOW_QUALITY"}),
                            "sleep_score_qualifiers_json": None if off == 0 else json.dumps({"rem": "POOR"}),
                            "hr_dip_pct": None if off == 0 else 17.5,
                            "hr_nadir_offset_pct": None if off == 0 else 0.55,
                            "bb_events_json": json.dumps([{"type": "SLEEP", "impact": 45, "duration_min": 420}]),
                        },
                        "2026-12-23T12:00:00Z",
                    )
                    if off in (14, 10, 6, 2):
                        upsert_activity(
                            conn,
                            {
                                "activity_id": f"st-{off}",
                                "start_time_utc": f"{day} 10:00:00",
                                "start_time_local": f"{day} 10:00:00",
                                "date_iso": day,
                                "activity_type": "strength_training",
                                "name": "Secret Gym Session",
                                "duration_s": 2400.0,
                                "distance_m": 0.0,
                                "avg_hr": 115.0,
                                "max_hr": 145.0,
                                "calories": 280.0,
                                "elevation_gain_m": 0.0,
                                "vo2_max": None,
                                "training_load": 45.0,
                                "aerobic_te": 1.8,
                                "anaerobic_te": 0.8,
                                "diff_body_battery": -6.0,
                                "raw_json": json.dumps(
                                    {
                                        "totalSets": 16,
                                        "activeSets": 14,
                                        "totalReps": 140,
                                        "deviceId": 999888777,
                                        "summarizedExerciseSets": [{"category": "BENCH_PRESS", "sets": 4}],
                                    }
                                ),
                            },
                            "2026-12-23T12:00:00Z",
                        )
                set_sync_state(conn, "weight_goal_kg", "75.0", "2026-12-23T12:00:00Z")
                conn.commit()
                ctx = build_analysis_context(conn, window_days=14, today=today)
            finally:
                conn.close()

        raw = json.dumps(ctx)
        self.assertIn("pmc", ctx["today"])
        self.assertIsNotNone(ctx["today"]["pmc"]["atl"])
        self.assertEqual(ctx["today"]["weight"]["tdee_7d_median"], 2400)
        self.assertEqual(ctx["today"]["weight"]["eta_status"], "on_track")
        self.assertEqual(ctx["insights"]["sleep"]["sleep_need_drivers"], ["hrv_dip", "sleep_low_quality"])
        self.assertEqual(ctx["insights"]["sleep"]["weak_components"], ["rem"])
        self.assertTrue(ctx["insights"]["sleep"]["is_stale_sleep"])
        self.assertEqual(ctx["insights"]["sleep"]["hr_nadir_offset_pct"], 0.55)
        self.assertEqual(ctx["insights"]["hr_dip_pct"], 17.5)
        self.assertIn("bb_drivers_7d", ctx["insights"])

        # Strict exclusion of noisy watch strength categories and PII
        self.assertNotIn("watch_strength_summary", raw)
        self.assertNotIn("BENCH_PRESS", raw)
        self.assertNotIn("Secret Gym Session", raw)
        self.assertNotIn("999888777", raw)

    def test_context_includes_profile_and_vo2_category_without_pii(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                ctx = build_analysis_context(
                    conn,
                    window_days=14,
                    today=today,
                    user_gender="male",
                    user_birth_year=1991,
                    user_height_cm=180.0,
                )
            finally:
                conn.close()

        self.assertEqual(ctx["profile"], {"gender": "male", "age_years": 35})
        self.assertEqual(ctx["today"]["vo2_max"]["category"], "Good")
        self.assertNotIn("birthDate", json.dumps(ctx))
        self.assertNotIn("SECRET HOME NEIGHBORHOOD RUN", json.dumps(ctx))

    def test_context_includes_today_load_target_when_history_sufficient(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                for idx, offset in enumerate((2, 4, 6)):
                    d_iso = (today - dt.timedelta(days=offset)).isoformat()
                    conn.execute(
                        """
                        INSERT INTO activities (
                            activity_id, date_iso, activity_type, name, duration_s,
                            distance_m, training_load, raw_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (f"lt-{idx}", d_iso, "walking", "PRIVATE ROUTE NAME", 2400.0, 4000.0, 40.0, "{}", "2026-12-22T00:00:00Z"),
                    )
                conn.commit()
                ctx = build_analysis_context(conn, window_days=14, today=today)
            finally:
                conn.close()

        self.assertIn("today_load_target", ctx["today"])
        self.assertIn("min_load", ctx["today"]["today_load_target"])
        self.assertIn("max_load", ctx["today"]["today_load_target"])
        self.assertNotIn("PRIVATE ROUTE NAME", json.dumps(ctx))

    def test_time_of_day_remaining_budget_and_prompt_status_invariant(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                set_sync_state(conn, USER_TZ_OFFSET_KEY, "-300", "2026-12-22T12:00:00Z")
                # Remove today's activity so actual_load = 0, keep prior days so load_target exists
                conn.execute("DELETE FROM activities WHERE date_iso = ?", (today.isoformat(),))
                for idx, offset in enumerate((1, 3, 5)):
                    d_iso = (today - dt.timedelta(days=offset)).isoformat()
                    conn.execute(
                        """
                        INSERT INTO activities (
                            activity_id, date_iso, activity_type, name, duration_s,
                            distance_m, training_load, raw_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (f"tod-{idx}", d_iso, "walking", "PRIVATE WALK", 2400.0, 4000.0, 40.0, "{}", "2026-12-22T00:00:00Z"),
                    )
                conn.commit()
                # 11:00 local (-05:00) = 16:00 UTC -> before evening
                morning_ctx = build_analysis_context(
                    conn,
                    window_days=14,
                    today=today,
                    now=dt.datetime(2026, 12, 22, 16, 0, tzinfo=dt.UTC),
                )
                # 19:30 local (-05:00) = 00:30 UTC next day -> evening
                evening_ctx = build_analysis_context(
                    conn,
                    window_days=14,
                    today=today,
                    now=dt.datetime(2026, 12, 23, 0, 30, tzinfo=dt.UTC),
                )
            finally:
                conn.close()

        self.assertTrue(morning_ctx["time_of_day"]["is_before_evening"])
        self.assertEqual(morning_ctx["time_of_day"]["period"], "morning")
        self.assertEqual(morning_ctx["today"]["today_load_target"]["status"], "remaining_budget")
        self.assertIn("remaining_min", morning_ctx["today"]["today_load_target"])
        self.assertIn("daily_status", morning_ctx["today"])

        self.assertFalse(evening_ctx["time_of_day"]["is_before_evening"])
        self.assertEqual(evening_ctx["time_of_day"]["period"], "evening")
        self.assertEqual(evening_ctx["today"]["today_load_target"]["status"], "under")

        sys_prompt, _ = build_prompts(morning_ctx, language="en")
        locked = morning_ctx["today"]["daily_status"]["status"]
        self.assertIn(f'"{locked}"', sys_prompt)
        self.assertIn("remaining_budget", sys_prompt)
        self.assertIn("insights_drivers", sys_prompt)

    def test_parse_brief_json_v2_locks_status_trims_and_caps(self) -> None:
        raw_v2 = json.dumps(
            {
                "status": "Push",  # conflicts with expected_status="Take it easy"
                "headline": "Take a calm recovery walk today and protect tonight's sleep window carefully",
                "rationale": "Sleep debt outweighs low recent training load, so easy movement beats pushing.",
                "actions": [
                    "Walk 30-40 min easy to cover both steps and movement goal",
                    "Wind down 30 min earlier tonight for extra sleep",
                    "Extra third action must be dropped",
                ],
                "insights_drivers": [
                    {"metric": "sleep_debt", "title": "Accumulated debt", "cause": "Short nights stacked up.", "detail": "696 min short"},
                    {"metric": "acwr", "title": "Low load", "cause": "Lighter week than baseline.", "detail": ""},
                    {"metric": "stress", "title": "Mild stress", "cause": "Afternoon spikes.", "detail": ""},
                    {"metric": "extra", "title": "Dropped", "cause": "Should be capped.", "detail": ""},
                ],
            }
        )
        parsed = parse_brief_json(raw_v2, expected_status="Take it easy")
        self.assertEqual(parsed["schema_version"], 2)
        self.assertEqual(parsed["status"], "Take it easy")
        self.assertEqual(parsed["status_badge"], "yellow")
        self.assertLessEqual(len(parsed["headline"]), 70)
        self.assertEqual(len(parsed["actions"]), 2)
        self.assertEqual(parsed["recommendation"], parsed["actions"])
        self.assertEqual(len(parsed["insights_drivers"]), 3)
        self.assertIn("11h 36m", parsed["insights_drivers"][0]["detail"])

    def test_latest_training_context_and_workout_review_locking(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                # Also add a later walking activity on the same day; walking must NOT shadow running!
                upsert_activity(
                    conn,
                    {
                        "activity_id": "walk-later",
                        "start_time_utc": "2026-12-22 16:00:00",
                        "start_time_local": "2026-12-22 16:00:00",
                        "date_iso": today.isoformat(),
                        "activity_type": "walking",
                        "name": "PRIVATE WALK",
                        "duration_s": 1800.0,
                        "distance_m": 2000.0,
                        "avg_hr": 88.0,
                        "raw_json": "{}",
                    },
                    "2026-12-22T16:30:00Z",
                )
                conn.commit()
                ctx = build_analysis_context(conn, window_days=14, today=today)
            finally:
                conn.close()

        self.assertIn("latest_training", ctx)
        self.assertEqual(ctx["latest_training"]["activity_id"], "act-99")
        self.assertEqual(ctx["latest_training"]["sport"], "running")
        self.assertEqual(ctx["latest_training"]["experience_stage"], "first_in_archive")
        serialized = json.dumps(ctx)
        self.assertNotIn("SECRET HOME NEIGHBORHOOD RUN", serialized)
        self.assertNotIn("PRIVATE WALK", serialized)
        self.assertNotIn("sleep_debt_7d_min", serialized)

        sys_prompt, _ = build_prompts(ctx, language="en")
        self.assertIn("SPORT COACHING RULE", sys_prompt)
        self.assertIn("workout_review", sys_prompt)
        self.assertIn("first_in_archive", sys_prompt)

        raw_with_wr = json.dumps(
            {
                "status": "Moderate",
                "headline": "Steady day",
                "rationale": "Easy aerobic base suits your current recovery.",
                "actions": ["Keep movement light", "Protect sleep tonight"],
                "insights_drivers": [],
                "workout_review": {
                    "activity_id": "wrong-id",
                    "date_iso": "2026-12-22",
                    "sport": "running",
                    "headline": "Good first run back with controlled effort overall",
                    "takeaway": "Keep pacing relaxed while rebuilding base.",
                    "next_step": "Repeat an easy 25m jog after a rest day.",
                },
            }
        )
        parsed = parse_brief_json(raw_with_wr, expected_status="Moderate", expected_workout_id="act-99")
        self.assertEqual(parsed["workout_review"]["activity_id"], "act-99")
        self.assertLessEqual(len(parsed["workout_review"]["headline"]), 65)

    def test_llm_context_omits_cardio_hrr_for_strength_and_cooldown(self) -> None:
        from garmin_hub.db import upsert_raw_snapshot

        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                # Replace latest workout with a cooldown cycling ride (end HR << avg HR)
                end_dt = dt.datetime(2026, 12, 22, 10, 0, 0, tzinfo=dt.UTC)
                end_ms = int(end_dt.timestamp() * 1000)
                upsert_activity(
                    conn,
                    {
                        "activity_id": "bike-cd",
                        "start_time_utc": "2026-12-22 09:00:00",
                        "start_time_local": "2026-12-22 09:00:00",
                        "date_iso": today.isoformat(),
                        "activity_type": "road_biking",
                        "name": "PRIVATE RIDE",
                        "duration_s": 3600.0,
                        "distance_m": 18000.0,
                        "avg_hr": 145.0,
                        "max_hr": 172.0,
                        "training_load": 70.0,
                        "raw_json": json.dumps(
                            {
                                "endTimeGMT": "2026-12-22 10:00:00",
                                "hrTimeInZone_1": 600.0,
                                "hrTimeInZone_2": 1200.0,
                                "hrTimeInZone_3": 600.0,
                            }
                        ),
                    },
                    "2026-12-22T10:15:00Z",
                )
                upsert_raw_snapshot(
                    conn,
                    "daily_heart_rate",
                    today.isoformat(),
                    {
                        "heartRateValues": [
                            [end_ms - 60_000, 117],
                            [end_ms + 60_000, 117],
                            [end_ms + 180_000, 116],
                            [end_ms + 300_000, 112],
                        ]
                    },
                    "2026-12-22T10:20:00Z",
                )
                conn.commit()
                ctx_cd = build_analysis_context(conn, window_days=14, today=today, target_activity_id="bike-cd")

                upsert_activity(
                    conn,
                    {
                        "activity_id": "str-99",
                        "start_time_utc": "2026-12-22 12:00:00",
                        "start_time_local": "2026-12-22 12:00:00",
                        "date_iso": today.isoformat(),
                        "activity_type": "strength_training",
                        "name": "PRIVATE GYM",
                        "duration_s": 2400.0,
                        "avg_hr": 125.0,
                        "max_hr": 160.0,
                        "training_load": 50.0,
                        "raw_json": json.dumps(
                            {
                                "endTimeGMT": "2026-12-22 12:40:00",
                                "hrTimeInZone_1": 600.0,
                                "hrTimeInZone_2": 1200.0,
                                "hrTimeInZone_3": 600.0,
                            }
                        ),
                    },
                    "2026-12-22T12:45:00Z",
                )
                conn.commit()
                ctx_str = build_analysis_context(conn, window_days=14, today=today, target_activity_id="str-99")
            finally:
                conn.close()

        lt_cd = ctx_cd["latest_training"]
        self.assertTrue(lt_cd.get("cooldown_detected"))
        self.assertNotIn("hrr_2m_bpm", lt_cd)
        self.assertNotIn("hrr_rating", lt_cd)
        self.assertNotIn("calm_status", lt_cd)
        sys_cd, _ = build_prompts(ctx_cd, language="en")
        self.assertIn("NEVER suggest adding a cooldown", sys_cd)

        lt_str = ctx_str["latest_training"]
        self.assertEqual(lt_str["sport"], "strength_training")
        self.assertNotIn("easy_pct", lt_str)
        self.assertNotIn("hard_pct", lt_str)
        self.assertNotIn("hrr_2m_bpm", lt_str)
        sys_str, _ = build_prompts(ctx_str, language="en")
        self.assertIn("STRENGTH WORKOUT RULE", sys_str)

    def test_llm_context_includes_activity_detail_metrics_and_suppresses_watch_hrr(self) -> None:
        from garmin_hub.db import upsert_activity_detail, upsert_activity_fit

        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                upsert_activity_detail(
                    conn,
                    "act-99",
                    {
                        "summaryDTO": {
                            "recoveryHeartRate": 32,
                            "groundContactTime": 247.0,
                            "verticalRatio": 8.0,
                            "verticalOscillation": 83.0,
                            "averagePower": 268,
                            "beginPotentialStamina": 100,
                            "endPotentialStamina": 74,
                            "directWorkoutRpe": 60,
                            "directWorkoutFeel": 75,
                        }
                    },
                    "2026-12-22T09:00:00Z",
                )
                upsert_activity_fit(
                    conn,
                    "act-99",
                    fit_summary={
                        "parser_version": 2,
                        "insights": {
                            "hr_drift_bpm": 14,
                            "pace_split": "positive",
                            "cadence_drift_spm": -5,
                            "stride_drift_cm": -3.2,
                            "gct_drift_ms": 12.0,
                            "power_drift_w": -8,
                        },
                        "laps": [
                            {"idx": 1, "distance_m": 1000.0, "avg_speed_kmh": 9.2, "avg_hr": 140, "avg_power_w": 302},
                            {"idx": 2, "distance_m": 1000.0, "avg_speed_kmh": 8.8, "avg_hr": 157, "avg_power_w": 315},
                            {"idx": 3, "distance_m": 90.0, "avg_speed_kmh": 7.6, "avg_hr": 158, "avg_power_w": 220},
                        ],
                    },
                    fit_status="ok",
                    parser_version=2,
                    fetched_at="2026-12-22T09:05:00Z",
                )
                conn.commit()
                ctx = build_analysis_context(conn, window_days=14, today=today, target_activity_id="act-99")
            finally:
                conn.close()

        lt = ctx["latest_training"]
        self.assertEqual(lt["watch_hrr_2m_bpm"], 32)
        self.assertEqual(lt["gct_ms"], 247.0)
        self.assertEqual(lt["vertical_osc_cm"], 8.3)
        self.assertEqual(lt["avg_power_w"], 268)
        self.assertEqual(lt["stamina_drop_pct"], 26)
        self.assertEqual(lt["workout_rpe"], 6)
        self.assertEqual(lt["workout_feel"], "Strong")
        self.assertEqual(lt["hr_drift_bpm"], 14)
        self.assertEqual(lt["pace_split"], "positive")
        self.assertEqual(lt["cadence_drift_spm"], -5)
        self.assertEqual(lt["stride_drift_cm"], -3.2)
        self.assertEqual(lt["gct_drift_ms"], 12.0)
        self.assertEqual(lt["power_drift_w"], -8)
        self.assertEqual(len(lt["fit_laps"]), 2)  # drops 0.09 km tail lap


    def test_build_analysis_context_targets_old_activity_and_errors_on_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                old_day = (today - dt.timedelta(days=120)).isoformat()
                upsert_activity(
                    conn,
                    {
                        "activity_id": "old-run-1",
                        "start_time_utc": f"{old_day} 07:00:00",
                        "start_time_local": f"{old_day} 07:00:00",
                        "date_iso": old_day,
                        "activity_type": "running",
                        "name": "PRIVATE OLD RUN",
                        "duration_s": 1800.0,
                        "distance_m": 4000.0,
                        "avg_hr": 145.0,
                        "training_load": 48.0,
                        "raw_json": "{}",
                    },
                    f"{old_day}T08:00:00Z",
                )
                conn.commit()
                ctx = build_analysis_context(conn, window_days=14, today=today, target_activity_id="old-run-1")
                self.assertEqual(ctx["latest_training"]["activity_id"], "old-run-1")
                self.assertNotIn("PRIVATE OLD RUN", json.dumps(ctx))
                with self.assertRaises(LookupError):
                    build_analysis_context(conn, window_days=14, today=today, target_activity_id="does-not-exist")
            finally:
                conn.close()

    def test_build_analysis_context_includes_hrr_trends_when_enough_sessions(self) -> None:
        from garmin_hub.db import upsert_raw_snapshot

        with tempfile.TemporaryDirectory() as tmpdir:
            conn = connect_db(Path(tmpdir) / "garmin.sqlite")
            try:
                init_db(conn)
                today = _seed_sample_db(conn)
                drops = [(21, 18), (14, 20), (7, 26), (1, 28)]
                for idx, (offset, drop) in enumerate(drops):
                    day = today - dt.timedelta(days=offset)
                    d_iso = day.isoformat()
                    end_dt = dt.datetime(day.year, day.month, day.day, 8, 30, 0, tzinfo=dt.UTC)
                    end_ms = end_dt.timestamp() * 1000.0
                    hr_vals = [
                        [end_ms - 60_000, 150],
                        [end_ms + 60_000, 150 - drop * 0.6],
                        [end_ms + 120_000, 150 - drop],
                        [end_ms + 240_000, 150 - drop - 6],
                        [end_ms + 360_000, 150 - drop - 10],
                    ]
                    upsert_raw_snapshot(
                        conn,
                        "daily_heart_rate",
                        d_iso,
                        {"heartRateValues": hr_vals},
                        f"{d_iso}T09:00:00Z",
                    )
                    upsert_activity(
                        conn,
                        {
                            "activity_id": f"fc-{idx}",
                            "start_time_utc": f"{d_iso} 08:00:00",
                            "start_time_local": f"{d_iso} 08:00:00",
                            "date_iso": d_iso,
                            "activity_type": "floor_climbing",
                            "name": f"PRIVATE STAIRS {idx}",
                            "duration_s": 1800.0,
                            "avg_hr": 142.0,
                            "max_hr": 162.0,
                            "training_load": 40.0,
                            "raw_json": json.dumps({"endTimeGMT": f"{d_iso} 08:30:00"}),
                        },
                        f"{d_iso}T09:00:00Z",
                    )
                conn.commit()
                ctx = build_analysis_context(conn, window_days=14, today=today)
                serialized = json.dumps(ctx)
                self.assertNotIn("PRIVATE STAIRS", serialized)
                hrr_trends = ctx["insights"].get("hrr_trends")
                self.assertIsNotNone(hrr_trends)
                self.assertEqual(hrr_trends["floor_climbing"]["count"], 4)
                self.assertEqual(hrr_trends["floor_climbing"]["trend"], "improving")
                self.assertGreater(hrr_trends["floor_climbing"]["delta_bpm"], 0)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
