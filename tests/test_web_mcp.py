"""Offline integration tests for FastAPI routes, Bearer auth, and Streamable HTTP /mcp."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from garmin_hub.config import Settings
from garmin_hub.db import (
    connect_db,
    init_db,
    insert_llm_run,
    set_sync_state,
    upsert_activity,
    upsert_daily_metric,
    upsert_vo2_max,
)
from garmin_hub.snapshot import build_snapshot, write_snapshot_atomic
from garmin_hub.web import create_app

EXPECTED_MCP_TOOLS = {
    "garmin_get_overview",
    "garmin_get_daily_metrics",
    "garmin_get_sleep",
    "garmin_get_recovery",
    "garmin_get_vo2_max",
    "garmin_list_activities",
    "garmin_get_activity_details",
    "garmin_get_trends",
    "garmin_get_llm_briefs",
    "garmin_get_system_status",
    "garmin_get_year_review",
}


def _make_settings(
    data_dir: Path,
    mcp_api_key: str = "",
    *,
    llm_provider: str = "none",
    llm_model: str = "",
) -> Settings:
    return Settings(
        garmin_api_key="unused-offline-key",
        garmin_api_key_expires_at="2027-12-01",
        mcp_api_key=mcp_api_key,
        data_dir=data_dir,
        sync_interval_minutes=60,
        llm_provider=llm_provider,
        llm_model=llm_model,
        llm_api_key="",
        llm_base_url="",
    )


def _seed_db(data_dir: Path) -> None:
    today = dt.date.today()
    today_iso = today.isoformat()
    now_iso = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    conn = connect_db(data_dir / "garmin.sqlite")
    try:
        init_db(conn)
        upsert_daily_metric(
            conn,
            today_iso,
            {
                "steps": 8123,
                "step_goal": 10000,
                "resting_hr": 51,
                "hrv_last_night": 63.0,
                "hrv_status": "BALANCED",
                "sleep_seconds": 27600,
                "sleep_score": 84,
                "body_battery_high": 88,
                "body_battery_low": 34,
                "body_battery_latest": 61,
                "stress_avg": 22,
                "active_kcal": 410.0,
                "weight_kg": 77.5,
            },
            now_iso,
        )
        upsert_vo2_max(
            conn,
            today_iso,
            {"vo2_max_generic": 49.0, "fitness_age": 31.0, "achievable_fitness_age": 28.5},
            "daily_vo2_max",
            now_iso,
        )
        upsert_activity(
            conn,
            {
                "activity_id": "1001",
                "start_time_utc": f"{today_iso} 07:00:00",
                "start_time_local": f"{today_iso} 09:00:00",
                "date_iso": today_iso,
                "activity_type": "running",
                "name": "Synthetic Easy Run",
                "duration_s": 1800.0,
                "distance_m": 5000.0,
                "avg_hr": 142.0,
                "max_hr": 160.0,
                "calories": 350.0,
                "elevation_gain_m": 25.0,
                "vo2_max": 49.0,
                "training_load": 60.0,
                "aerobic_te": 2.9,
                "anaerobic_te": 0.2,
                "diff_body_battery": -8.0,
                "raw_json": json.dumps(
                    {
                        "movingDuration": 1780.0,
                        "elapsedDuration": 1800.0,
                        "averageSpeed": 2.8,
                        "hrTimeInZone_1": 300.0,
                        "hrTimeInZone_2": 1200.0,
                        "trainingEffectLabel": "AEROBIC_BASE",
                    }
                ),
            },
            now_iso,
        )
        insert_llm_run(
            conn,
            created_at=now_iso,
            window_days=14,
            provider="openrouter",
            model="deepseek/deepseek-chat",
            prompt_hash="abc123",
            input_tokens=320,
            output_tokens=90,
            cost_usd=0.0002,
            latency_ms=850,
            summary_json=json.dumps(
                {
                    "headline": "Steady recovery",
                    "status_badge": "green",
                    "deviations": ["RHR steady"],
                    "recommendation": "Moderate session today.",
                    "watch_outs": ["Hydrate well"],
                }
            ),
            status="ok",
            error_text=None,
        )
        set_sync_state(conn, "last_sync_ok_at", now_iso, now_iso)
        set_sync_state(conn, "last_error", "", now_iso)
        conn.commit()
        write_snapshot_atomic(
            build_snapshot(conn, api_key_expires_at="2027-12-01"),
            data_dir / "garmin.json",
        )
    finally:
        conn.close()


def _parse_tool_payload(rpc_response: dict[str, Any]) -> dict[str, Any]:
    result = rpc_response["result"]
    if "structuredContent" in result and isinstance(result["structuredContent"], dict):
        return result["structuredContent"]
    text = result["content"][0]["text"]
    return json.loads(text)


class TestWebAndMcp(unittest.TestCase):
    def test_rest_endpoints_and_mcp_fail_closed_when_key_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            _seed_db(data_dir)
            app = create_app(_make_settings(data_dir, mcp_api_key=""))

            with TestClient(app) as client:
                health = client.get("/health")
                self.assertEqual(health.status_code, 200)
                hdata = health.json()
                self.assertEqual(hdata["status"], "ok")
                self.assertIn("build_sha", hdata)
                self.assertEqual(hdata["overall_status"], "ok")
                self.assertFalse(hdata["has_error"])
                self.assertFalse(hdata["api_key_warning"])
                self.assertTrue(hdata["db_exists"])
                self.assertTrue(hdata["snapshot_exists"])
                self.assertFalse(hdata["stale"])
                self.assertFalse(hdata["mcp_configured"])

                snap = client.get("/garmin.json")
                self.assertEqual(snap.status_code, 200)
                self.assertEqual(snap.headers.get("cache-control"), "no-store")
                self.assertEqual(snap.json()["schema_version"], 1)
                self.assertIn("pmc", snap.json()["today"])
                self.assertIn("insights", snap.json())
                self.assertIn("pmc", snap.json()["insights"])
                self.assertIn("hr_profile", snap.json()["insights"])
                self.assertIn("health_signals", snap.json()["insights"])
                self.assertIn("data_coverage", snap.json()["insights"])

                trends = client.get("/api/trends?days=30")
                self.assertEqual(trends.status_code, 200)
                tdata = trends.json()
                self.assertEqual(tdata["days"], 30)
                self.assertEqual(len(tdata["daily"]), 1)
                self.assertEqual(len(tdata["vo2_max"]), 1)
                self.assertIn("readiness", tdata)
                self.assertIn("acwr", tdata)
                self.assertIn("pmc", tdata)
                self.assertIn("weight", tdata)
                self.assertIn("insights", tdata)
                self.assertIn("pmc", tdata["insights"])
                self.assertIn("hr_profile", tdata["insights"])
                self.assertIn("data_coverage", tdata["insights"])
                self.assertEqual(tdata["daily"][0]["weight_ema"], 77.5)
                self.assertIn("ctl", tdata["daily"][0])
                self.assertIn("atl", tdata["daily"][0])
                self.assertIn("tsb", tdata["daily"][0])

                acts_resp = client.get("/api/activities?days=30")
                self.assertEqual(acts_resp.status_code, 200)
                acts_year = client.get("/api/activities?year=2026&limit=400")
                self.assertEqual(acts_year.status_code, 200)
                acts_year_json = acts_year.json()
                self.assertEqual(acts_year_json["year"], 2026)
                self.assertIn("available_years", acts_year_json)
                act_payload = acts_resp.json()
                self.assertEqual(act_payload["count"], 1)
                first_act = act_payload["activities"][0]
                self.assertEqual(first_act["effort_tag"], "Aerobic base")
                self.assertAlmostEqual(first_act["avg_speed_kmh"], 10.1, places=1)
                self.assertEqual(len(first_act["hr_zones"]), 2)
                self.assertNotIn("raw_json", first_act)

                briefs_resp = client.get("/api/briefs?limit=5")
                self.assertEqual(briefs_resp.status_code, 200)
                briefs_data = briefs_resp.json()
                self.assertEqual(briefs_data["count"], 1)
                self.assertEqual(briefs_data["briefs"][0]["input_tokens"], 320)
                self.assertEqual(briefs_data["briefs"][0]["output_tokens"], 90)
                self.assertEqual(briefs_data["briefs"][0]["summary"]["watch_outs"], ["Hydrate well"])

                favicon_resp = client.get("/favicon.ico")
                self.assertEqual(favicon_resp.status_code, 200)
                self.assertIn("image/svg+xml", favicon_resp.headers.get("content-type", ""))

                index_resp = client.get("/")
                self.assertEqual(index_resp.status_code, 200)
                self.assertIn("<title>Garmin Hub</title>", index_resp.text)
                self.assertIn("/favicon.ico", index_resp.text)
                self.assertIn('role="tablist"', index_resp.text)
                self.assertIn('role="tab"', index_resp.text)
                self.assertIn('<h1 class="brand-title">', index_resp.text)
                self.assertIn("activitiesSubtitle()", index_resp.text)
                self.assertIn("setActivityRange", index_resp.text)
                self.assertIn("Vitals", index_resp.text)
                self.assertIn("Sleep Intelligence", index_resp.text)
                self.assertIn("Brief history", index_resp.text)
                self.assertIn("dailyBriefHistory", index_resp.text)
                self.assertIn("fitnessAgeScale", index_resp.text)
                self.assertIn("fitnessAgeCards", index_resp.text)
                self.assertIn("insightSection", index_resp.text)
                self.assertIn("Insights", index_resp.text)
                self.assertIn("app.js?v=53", index_resp.text)
                self.assertIn("app-footer", index_resp.text)
                self.assertIn("buildLabel", index_resp.text)
                self.assertIn("hiddenVitalsSummary", index_resp.text)
                self.assertIn("signalStaleDateLabel", index_resp.text)
                self.assertIn("app.css?v=46", index_resp.text)
                self.assertIn("range-select", index_resp.text)
                self.assertIn("activityMoreOptions", index_resp.text)
                self.assertIn("source-tag", index_resp.text)
                self.assertIn("driverMetricLabel", index_resp.text)
                self.assertIn("yearStoryHighlights", index_resp.text)
                self.assertIn("yearKpiItems", index_resp.text)
                self.assertIn("yearHeatmapDescription", index_resp.text)
                self.assertIn("year-sport-row", index_resp.text)
                self.assertIn("section-jump-nav", index_resp.text)
                self.assertIn("scrollToSection", index_resp.text)
                self.assertIn("row-chevron", index_resp.text)
                self.assertIn("diag-details", index_resp.text)
                self.assertIn("triggerSync()", index_resp.text)
                self.assertIn("Sleep Efficiency", index_resp.text)
                self.assertIn("hr-curve-stage", index_resp.text)
                self.assertIn("bmi-range-track", index_resp.text)
                self.assertIn("signalBaselinePrefix", index_resp.text)
                self.assertIn("vigorous ×2", index_resp.text)
                self.assertIn("activityHeaderChips", index_resp.text)
                self.assertIn("activitySummaryMetrics", index_resp.text)
                self.assertIn("activityDetailMetrics", index_resp.text)
                self.assertIn("activityZoneBar", index_resp.text)
                self.assertIn("todayBriefView", index_resp.text)
                self.assertIn("insights-drivers", index_resp.text)
                self.assertIn("formatBriefTime", index_resp.text)
                self.assertIn("Today's Activity", index_resp.text)
                self.assertIn("bodyBatteryColor", index_resp.text)
                self.assertIn("loadRatioMeter", index_resp.text)
                self.assertIn("Fitness &amp; Fatigue", index_resp.text)
                self.assertIn("Load ratio", index_resp.text)
                self.assertIn("overnightHrCurve", index_resp.text)
                self.assertIn("Target 80/20", index_resp.text)
                self.assertIn("Pace-HR efficiency", index_resp.text)
                self.assertNotIn("fmtEffortMeter", index_resp.text)
                self.assertNotIn("hrr-curve-svg", index_resp.text)
                self.assertIn("activity-hero-grid", index_resp.text)
                self.assertIn("fmtHrrCompactParts", index_resp.text)
                self.assertIn("setLoadChartMode", index_resp.text)
                self.assertNotIn("Show all ", index_resp.text)
                self.assertNotIn("briefFactPills", index_resp.text)
                self.assertIn("Watch estimate (approximate on gym machines)", index_resp.text)
                self.assertIn("garminHub()", index_resp.text)
                self.assertIn("is-hidden", index_resp.text)
                self.assertNotIn('x-show="spotlight.hasData"', index_resp.text)

                for asset in ("/static/app.css", "/static/app.js", "/static/vendor/chart.umd.min.js", "/static/vendor/alpine.min.js"):
                    asset_resp = client.get(asset)
                    self.assertEqual(asset_resp.status_code, 200, asset)
                    self.assertGreater(len(asset_resp.content), 1000, asset)

                mcp_resp = client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers={"Accept": "application/json, text/event-stream"},
                )
                self.assertEqual(mcp_resp.status_code, 503)

    def test_mcp_auth_and_read_only_tool_calls(self) -> None:
        secret = "test-mcp-secret-token"
        headers = {
            "Authorization": f"Bearer {secret}",
            "Accept": "application/json, text/event-stream",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            _seed_db(data_dir)
            app = create_app(_make_settings(data_dir, mcp_api_key=secret))

            with TestClient(app) as client:
                unauth = client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers={"Accept": "application/json, text/event-stream"},
                )
                self.assertEqual(unauth.status_code, 401)
                self.assertEqual(unauth.headers.get("www-authenticate"), "Bearer")

                wrong = client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers={
                        "Authorization": "Bearer wrong-token",
                        "Accept": "application/json, text/event-stream",
                    },
                )
                self.assertEqual(wrong.status_code, 401)

                init_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "offline-test", "version": "1.0"},
                        },
                    },
                    headers=headers,
                )
                self.assertEqual(init_resp.status_code, 200)
                self.assertIn("result", init_resp.json())

                list_resp = client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    headers=headers,
                )
                self.assertEqual(list_resp.status_code, 200)
                tool_names = {t["name"] for t in list_resp.json()["result"]["tools"]}
                self.assertEqual(tool_names, EXPECTED_MCP_TOOLS)

                overview_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_overview", "arguments": {}},
                    },
                    headers=headers,
                )
                self.assertEqual(overview_resp.status_code, 200)
                overview = _parse_tool_payload(overview_resp.json())
                self.assertEqual(overview["today"]["steps"], 8123)
                self.assertEqual(overview["today"]["stress_avg"], 22)
                self.assertIn("insights", overview)
                self.assertIn("pmc", overview["today"])
                self.assertIn("pmc", overview["insights"])
                self.assertIn("data_coverage", overview["insights"])

                sleep_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_sleep", "arguments": {"days": 7}},
                    },
                    headers=headers,
                )
                self.assertEqual(sleep_resp.status_code, 200)
                sleep_data = _parse_tool_payload(sleep_resp.json())
                self.assertIn("sleep_intelligence", sleep_data)

                rec_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 8,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_recovery", "arguments": {"days": 7}},
                    },
                    headers=headers,
                )
                self.assertEqual(rec_resp.status_code, 200)
                rec_data = _parse_tool_payload(rec_resp.json())
                self.assertIn("health_signals", rec_data)

                vo2_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_vo2_max", "arguments": {"limit": 10}},
                    },
                    headers=headers,
                )
                self.assertEqual(vo2_resp.status_code, 200)
                vo2 = _parse_tool_payload(vo2_resp.json())
                self.assertEqual(vo2["latest"]["value"], 49.0)
                self.assertEqual(vo2["count"], 1)

                act_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "garmin_list_activities",
                            "arguments": {"days": 7, "activity_type": "running", "limit": 10},
                        },
                    },
                    headers=headers,
                )
                self.assertEqual(act_resp.status_code, 200)
                acts = _parse_tool_payload(act_resp.json())
                self.assertEqual(acts["count"], 1)
                self.assertEqual(acts["activities"][0]["name"], "Synthetic Easy Run")
                self.assertEqual(acts["activities"][0]["effort_tag"], "Aerobic base")
                self.assertNotIn("raw_json", acts["activities"][0])

                trends_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": {
                            "name": "garmin_get_trends",
                            "arguments": {"window_days": 14, "baseline_days": 60},
                        },
                    },
                    headers=headers,
                )
                self.assertEqual(trends_resp.status_code, 200)
                tr = _parse_tool_payload(trends_resp.json())
                self.assertEqual(tr["comparison"]["window_days"], 14)
                self.assertEqual(tr["comparison"]["baseline_days"], 60)
                self.assertEqual(tr["comparison"]["window_count"], 1)
                self.assertIn("hrr_trends", tr)
                self.assertIsInstance(tr["hrr_trends"], dict)

                status_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {
                            "name": "garmin_get_system_status",
                            "arguments": {"limit": 10},
                        },
                    },
                    headers=headers,
                )
                self.assertEqual(status_resp.status_code, 200)
                st = _parse_tool_payload(status_resp.json())
                self.assertEqual(st["overall_status"], "ok")
                self.assertEqual(st["issues"], [])
                self.assertIn("api_key", st)
                self.assertIn("recent_events", st)

    def test_snapshot_route_recomputes_stale_and_trends_uses_acwr_lookback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            _seed_db(data_dir)
            # Freeze garmin.json with an old last_sync_ok_at but stale=False.
            old_ts = "2020-01-01T00:00:00Z"
            snap_path = data_dir / "garmin.json"
            frozen = json.loads(snap_path.read_text(encoding="utf-8"))
            frozen["meta"]["last_sync_ok_at"] = old_ts
            frozen["meta"]["stale"] = False
            snap_path.write_text(json.dumps(frozen), encoding="utf-8")

            # Seed activity load 105 days ago (17d before day_90: inside 28d chronic lookback and >= 14d history).
            today = dt.date.today()
            day_90 = today - dt.timedelta(days=89)
            day_100 = (today - dt.timedelta(days=105)).isoformat()
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                upsert_daily_metric(conn, day_90.isoformat(), {"steps": 5000}, old_ts)
                upsert_activity(
                    conn,
                    {
                        "activity_id": "pre-window-1",
                        "start_time_utc": f"{day_100} 08:00:00",
                        "start_time_local": f"{day_100} 08:00:00",
                        "date_iso": day_100,
                        "activity_type": "running",
                        "name": "Pre-window Load",
                        "duration_s": 1800.0,
                        "distance_m": 5000.0,
                        "avg_hr": 140.0,
                        "max_hr": 160.0,
                        "calories": 300.0,
                        "elevation_gain_m": 10.0,
                        "vo2_max": None,
                        "training_load": 100.0,
                        "aerobic_te": 2.5,
                        "anaerobic_te": 0.0,
                        "diff_body_battery": -5.0,
                        "raw_json": json.dumps(
                    {
                        "movingDuration": 1780.0,
                        "elapsedDuration": 1800.0,
                        "averageSpeed": 2.8,
                        "hrTimeInZone_1": 300.0,
                        "hrTimeInZone_2": 1200.0,
                        "trainingEffectLabel": "AEROBIC_BASE",
                    }
                ),
                    },
                    old_ts,
                )
                conn.commit()
            finally:
                conn.close()

            app = create_app(_make_settings(data_dir, mcp_api_key="test-key"))
            with TestClient(app) as client:
                snap = client.get("/garmin.json").json()
                self.assertTrue(snap["meta"]["stale"])
                self.assertGreater(snap["meta"]["stale_hours"], 100.0)

                trends = client.get("/api/trends?days=90").json()
                first_day = trends["daily"][0]
                self.assertEqual(first_day["date_iso"], day_90.isoformat())
                # Pre-window load at day-100 contributes to chronic window on day-89 (acute=0 -> ACWR=0.0, not None).
                self.assertEqual(first_day["acwr"], 0.0)

    def test_manual_sync_endpoint_guards_and_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            _seed_db(data_dir)
            empty_key_settings = Settings(
                garmin_api_key="",
                garmin_api_key_expires_at="2027-12-01",
                mcp_api_key="test-key",
                data_dir=data_dir,
                sync_interval_minutes=60,
                llm_provider="none",
                llm_model="",
                llm_api_key="",
                llm_base_url="",
            )
            with TestClient(create_app(empty_key_settings)) as client:
                r503 = client.post("/api/sync")
                self.assertEqual(r503.status_code, 503)

            calls: list[int] = []

            def fake_runner(_settings: Settings, _api_key: str, days: int) -> dict[str, Any]:
                calls.append(days)
                return {"daily_rows": 2, "activity_rows": 1, "warnings": []}

            app = create_app(
                _make_settings(data_dir, mcp_api_key="test-key"),
                sync_runner=fake_runner,
                sync_cooldown_s=60.0,
            )
            with TestClient(app) as client:
                r_ok = client.post("/api/sync")
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok.json()["status"], "ok")
                self.assertEqual(r_ok.json()["daily_rows"], 2)
                self.assertEqual(calls, [2])

                r_cd = client.post("/api/sync")
                self.assertEqual(r_cd.status_code, 429)
                self.assertEqual(calls, [2])

    def test_manual_brief_endpoint_and_workout_reviews_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                today_iso = dt.date.today().isoformat()
                conn.execute(
                    """
                    INSERT INTO activities (
                        activity_id, date_iso, activity_type, name, duration_s,
                        distance_m, training_load, raw_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("run-42", today_iso, "running", "Morning Run", 1800.0, 4000.0, 50.0, "{}", "2026-12-25T10:00:00Z"),
                )
                conn.execute(
                    """
                    INSERT INTO llm_runs (
                        created_at, window_days, provider, model, prompt_hash,
                        input_tokens, output_tokens, cost_usd, latency_ms, summary_json, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "2026-12-25T10:30:00Z",
                        14,
                        "openrouter",
                        "deepseek/deepseek-chat",
                        "h1",
                        100,
                        50,
                        0.0002,
                        400,
                        json.dumps({"workout_review": {"activity_id": "run-42", "headline": "Old review"}}),
                        "ok",
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO llm_runs (
                        created_at, window_days, provider, model, prompt_hash,
                        input_tokens, output_tokens, cost_usd, latency_ms, summary_json, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "2026-12-25T12:00:00Z",
                        14,
                        "openrouter",
                        "deepseek/deepseek-chat",
                        "h2",
                        100,
                        50,
                        0.0002,
                        400,
                        json.dumps({"workout_review": {"activity_id": "run-42", "headline": "Latest review", "takeaway": "Solid effort", "next_step": "Easy jog"}}),
                        "ok",
                    ),
                )
                conn.commit()
            finally:
                conn.close()

            # 503 when LLM is disabled
            app_disabled = create_app(_make_settings(data_dir, llm_provider="none", llm_model=""))
            with TestClient(app_disabled) as client:
                self.assertEqual(client.post("/api/brief").status_code, 503)
                acts = client.get("/api/activities?days=30").json()
                self.assertIn("workout_reviews", acts)
                self.assertEqual(acts["workout_reviews"]["run-42"]["headline"], "Latest review")

            # 200 on valid trigger (with target activity_id), 429 on immediate repeat
            calls: list[str | None] = []

            def fake_brief(_settings: Settings, *, target_activity_id: str | None = None) -> dict[str, Any]:
                calls.append(target_activity_id)
                if target_activity_id == "missing":
                    raise LookupError("not found")
                if target_activity_id == "quota":
                    raise RuntimeError("HTTP 429: rate limit exceeded")
                return {"llm_brief_status": "ok"}

            app_ok = create_app(
                _make_settings(data_dir, llm_provider="openrouter", llm_model="deepseek/deepseek-chat"),
                brief_runner=fake_brief,
                brief_cooldown_s=10.0,
            )
            with TestClient(app_ok) as client:
                r_ok = client.post("/api/brief?activity_id=run-42")
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok.json()["status"], "ok")
                self.assertEqual(calls, ["run-42"])
                self.assertEqual(client.post("/api/brief").status_code, 429)
                self.assertEqual(calls, ["run-42"])

            app_err = create_app(
                _make_settings(data_dir, llm_provider="openrouter", llm_model="deepseek/deepseek-chat"),
                brief_runner=fake_brief,
                brief_cooldown_s=0.0,
            )
            with TestClient(app_err) as client:
                self.assertEqual(client.post("/api/brief?activity_id=missing").status_code, 404)
                r_quota = client.post("/api/brief?activity_id=quota")
                self.assertEqual(r_quota.status_code, 502)
                self.assertIn("rate limit", r_quota.json()["detail"].lower())

    def test_serve_background_sync_backfills_empty_db_then_syncs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            calls: list[tuple[str, int]] = []
            synced = threading.Event()

            def fake_backfill(_settings: Settings, _api_key: str, days: int) -> dict[str, Any]:
                calls.append(("backfill", days))
                return {"chunks": 2}

            def fake_sync(_settings: Settings, _api_key: str, days: int) -> dict[str, Any]:
                calls.append(("sync", days))
                synced.set()
                return {"daily_rows": 4}

            app = create_app(
                _make_settings(data_dir, mcp_api_key="test-key"),
                sync_runner=fake_sync,
                backfill_runner=fake_backfill,
                background_sync=True,
            )
            with TestClient(app):
                self.assertTrue(synced.wait(timeout=5))
            self.assertEqual(calls[:2], [("backfill", 30), ("sync", 4)])

    def test_phase_a_snapshot_and_activities_prs_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                today = dt.date.today()
                for i in range(6, -1, -1):
                    d_iso = (today - dt.timedelta(days=i)).isoformat()
                    d_prev = today - dt.timedelta(days=i + 1)
                    d_curr = today - dt.timedelta(days=i)
                    conn.execute(
                        """
                        INSERT INTO daily_metrics (
                            date_iso, steps, resting_hr, hrv_last_night, sleep_score,
                            sleep_seconds, sleep_start_ts, sleep_end_ts, body_battery_high,
                            body_battery_low, body_battery_latest, stress_avg, bb_events_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            d_iso,
                            8500,
                            50,
                            62.0,
                            82,
                            8 * 3600,
                            int(dt.datetime(d_prev.year, d_prev.month, d_prev.day, 23, 30, tzinfo=dt.UTC).timestamp() * 1000),
                            int(dt.datetime(d_curr.year, d_curr.month, d_curr.day, 7, 30, tzinfo=dt.UTC).timestamp() * 1000),
                            90,
                            35,
                            60,
                            20,
                            json.dumps([{"type": "SLEEP", "duration_min": 480, "impact": 60}]),
                            "2026-12-24T00:00:00Z",
                        ),
                    )
                for idx, (offset, dist) in enumerate([(1, 4500.0), (3, 7200.0), (5, 5100.0)]):
                    d_iso = (today - dt.timedelta(days=offset)).isoformat()
                    conn.execute(
                        """
                        INSERT INTO activities (
                            activity_id, date_iso, activity_type, name, duration_s,
                            distance_m, elevation_gain_m, training_load, raw_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (f"wk-{idx}", d_iso, "walking", "Walk", 3600.0, dist, 30.0 + idx * 10, 35.0, "{}", "2026-12-24T00:00:00Z"),
                    )
                conn.commit()
            finally:
                conn.close()

            app = create_app(_make_settings(data_dir, mcp_api_key="test-key"))
            with TestClient(app) as client:
                snap = client.get("/garmin.json").json()
                self.assertIn("load_target", snap["today"])
                self.assertIn("energy_timeline", snap["today"])
                self.assertIsNotNone(snap["today"]["load_target"])
                self.assertIsNotNone(snap["today"]["energy_timeline"])
                self.assertIsNotNone(snap["insights"]["sleep_intelligence"]["schedule_7d"])

                acts_resp = client.get("/api/activities?days=30").json()
                self.assertIn("prs", acts_resp)
                self.assertIn("hrr_by_sport", acts_resp)
                self.assertIn("latest_training_context", acts_resp)
                self.assertIn("training_context_by_sport", acts_resp)
                self.assertIn("walking", acts_resp["prs"]["by_sport"])
                self.assertIn("wk-1", acts_resp["prs"]["pr_badges_by_activity"])

                trends_resp = client.get("/api/trends?days=7").json()
                self.assertIn("load_target", trends_resp)
                self.assertIsNotNone(trends_resp["load_target"])
                self.assertIn("hrr_trends", trends_resp)
                self.assertIn("default_sport", trends_resp["hrr_trends"])
                self.assertIn("sports", trends_resp["hrr_trends"])

    def test_year_review_endpoints_and_mcp_tool(self) -> None:
        from garmin_hub.db import upsert_year_review_ai

        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                init_db(conn)
                today = dt.date(2026, 12, 27)
                upsert_daily_metric(
                    conn,
                    today.isoformat(),
                    {"steps": 9000, "step_goal": 10000, "resting_hr": 52, "stress_avg": 24},
                    "2026-12-27T12:00:00Z",
                )
                conn.commit()
            finally:
                conn.close()

            def _fake_ai(c, _settings, year: int, **_kwargs):
                upsert_year_review_ai(
                    c,
                    year=year,
                    ai_review={
                        "headline": "Strong finish",
                        "archetype": "Steady Climber",
                        "overview": "Based on 1 tracked day.",
                        "chapters": [],
                        "what_worked": ["Consistency"],
                        "blind_spot": "Short sample",
                        "next_year_focus": ["Backfill history"],
                    },
                    ai_generated_at="2026-12-27T13:00:00Z",
                    provider="openrouter",
                    model="fake-model",
                    language="en",
                    coverage_days=1,
                )
                c.commit()
                return {}

            app_unconf = create_app(_make_settings(data_dir, mcp_api_key="test-key"))
            with TestClient(app_unconf) as client:
                list_resp = client.get("/api/year-reviews").json()
                self.assertEqual(list_resp["years"], [2026])
                self.assertFalse(list_resp["llm_configured"])

                get_resp = client.get("/api/year-review?year=2026")
                self.assertEqual(get_resp.status_code, 200)
                body = get_resp.json()
                self.assertEqual(body["year"], 2026)
                self.assertIn("heatmap", body["stats"])
                self.assertIsNone(body["ai_review"])

                ai_503 = client.post("/api/year-review/ai?year=2026")
                self.assertEqual(ai_503.status_code, 503)

                mcp_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 99,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_year_review", "arguments": {"year": 2026}},
                    },
                    headers={"Authorization": "Bearer test-key"},
                )
                self.assertEqual(mcp_resp.status_code, 200)
                payload = _parse_tool_payload(mcp_resp.json())
                self.assertEqual(payload["year"], 2026)
                self.assertNotIn("heatmap", payload)

            app_llm = create_app(
                _make_settings(
                    data_dir,
                    mcp_api_key="test-key",
                    llm_provider="openrouter",
                    llm_model="fake-model",
                ),
                year_ai_runner=_fake_ai,
                brief_cooldown_s=60.0,
            )
            with TestClient(app_llm) as client:
                ai_ok = client.post("/api/year-review/ai?year=2026")
                self.assertEqual(ai_ok.status_code, 200)
                self.assertEqual(ai_ok.json()["ai_review"]["archetype"], "Steady Climber")

                ai_429 = client.post("/api/year-review/ai?year=2026")
                self.assertEqual(ai_429.status_code, 429)

                recalc = client.post("/api/year-review/recalculate?year=2026")
                self.assertEqual(recalc.status_code, 200)
                self.assertEqual(recalc.json()["ai_review"]["archetype"], "Steady Climber")
                self.assertTrue(recalc.json()["stale_ai"])

                # Simulate an older cached stats_version in DB; GET /api/year-review must auto-recalculate.
                from garmin_hub.db import upsert_year_review_stats
                from garmin_hub.year_review import YEAR_REVIEW_STATS_VERSION

                conn = connect_db(data_dir / "garmin.sqlite")
                try:
                    upsert_year_review_stats(
                        conn,
                        year=2026,
                        coverage_days=1,
                        activity_count=0,
                        computed_at="2026-12-27T12:00:00Z",
                        stats={"meta": {"stats_version": 1}, "coverage": {"days_with_data": 1}},
                    )
                    conn.commit()
                finally:
                    conn.close()

                refreshed = client.get("/api/year-review?year=2026")
                self.assertEqual(refreshed.status_code, 200)
                rbody = refreshed.json()
                self.assertEqual(rbody["stats"]["meta"]["stats_version"], YEAR_REVIEW_STATS_VERSION)
                self.assertIn("heatmap", rbody["stats"])
                self.assertTrue(rbody["stale_ai"])

    def test_activity_details_endpoint_deltas_and_404(self) -> None:
        from garmin_hub.db import upsert_activity, upsert_activity_detail

        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            _seed_db(data_dir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                upsert_activity(
                    conn,
                    {
                        "activity_id": "run-prev",
                        "start_time_utc": "2026-12-10 08:00:00",
                        "start_time_local": "2026-12-10 08:00:00",
                        "date_iso": "2026-12-10",
                        "activity_type": "running",
                        "duration_s": 1200.0,
                        "distance_m": 3000.0,
                        "raw_json": "{}",
                    },
                    "2026-12-10T09:00:00Z",
                )
                upsert_activity(
                    conn,
                    {
                        "activity_id": "run-cur",
                        "start_time_utc": "2026-12-20 08:00:00",
                        "start_time_local": "2026-12-20 08:00:00",
                        "date_iso": "2026-12-20",
                        "activity_type": "running",
                        "duration_s": 1200.0,
                        "distance_m": 3100.0,
                        "raw_json": "{}",
                    },
                    "2026-12-20T09:00:00Z",
                )
                upsert_activity_detail(
                    conn,
                    "run-prev",
                    {"summaryDTO": {"recoveryHeartRate": 25, "groundContactTime": 256.0}},
                    "2026-12-20T10:00:00Z",
                )
                upsert_activity_detail(
                    conn,
                    "run-cur",
                    {
                        "userProfileId": 123456,
                        "locationName": "PRIVATE PLACE",
                        "summaryDTO": {"recoveryHeartRate": 31, "groundContactTime": 248.0, "averagePower": 260},
                        "splitSummaries": [{"splitType": "RWD_RUN", "distance": 3100.0, "averageHR": 152, "averageMovingSpeed": 2.58}],
                    },
                    "2026-12-20T10:00:00Z",
                )
                conn.commit()
            finally:
                conn.close()

            app = create_app(_make_settings(data_dir, mcp_api_key=""))
            with TestClient(app) as client:
                missing = client.get("/api/activities/does-not-exist/details")
                self.assertEqual(missing.status_code, 404)

                acts = client.get("/api/activities?days=30").json()
                cur_in_list = next(a for a in acts["activities"] if a["activity_id"] == "run-cur")
                self.assertTrue(cur_in_list["has_detail"])
                self.assertFalse(cur_in_list["has_fit"])
                self.assertEqual(cur_in_list["detail_summary"]["watch_hrr_2m_bpm"], 31)

                det = client.get("/api/activities/run-cur/details")
                self.assertEqual(det.status_code, 200)
                body = det.json()
                self.assertTrue(body["has_detail"])
                self.assertEqual(body["deltas"]["gct_ms"]["delta"], -8.0)
                self.assertEqual(body["deltas"]["watch_hrr_2m_bpm"]["delta"], 6.0)
                self.assertEqual(len(body["detail"]["splits"]), 1)
                self.assertNotIn("PRIVATE PLACE", det.text)
                self.assertNotIn("123456", det.text)

    def test_fetch_fit_endpoint_guards_and_persistence(self) -> None:
        from garmin_hub.db import upsert_activity

        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            _seed_db(data_dir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                upsert_activity(
                    conn,
                    {
                        "activity_id": "run-fit",
                        "start_time_utc": "2026-12-20 08:00:00",
                        "start_time_local": "2026-12-20 08:00:00",
                        "date_iso": "2026-12-20",
                        "activity_type": "running",
                        "duration_s": 1200.0,
                        "distance_m": 3100.0,
                        "raw_json": "{}",
                    },
                    "2026-12-20T09:00:00Z",
                )
                conn.commit()
            finally:
                conn.close()

            # Without fit_runner and without GARMIN_API_KEY -> 503 (404 for unknown)
            from dataclasses import replace

            app_no_key = create_app(replace(_make_settings(data_dir, mcp_api_key=""), garmin_api_key=""))
            with TestClient(app_no_key) as client:
                self.assertEqual(client.post("/api/activities/unknown/fetch-fit").status_code, 404)
                self.assertEqual(client.post("/api/activities/run-fit/fetch-fit").status_code, 503)

            def _fake_fit_runner(_settings: Settings, aid: str, _atype: str | None) -> dict[str, Any]:
                return {
                    "detail_raw": {"summaryDTO": {"recoveryHeartRate": 29}},
                    "fit_status": "ok",
                    "fit_summary": {
                        "parser_version": 1,
                        "x_axis": "active_min",
                        "series": {"t_min": [0.0, 5.0], "hr": [145, 155]},
                        "insights": {"hr_drift_bpm": 5, "pace_split": "even"},
                        "laps": [],
                        "sets": [],
                        "active_intervals": [],
                    },
                }

            app_ok = create_app(_make_settings(data_dir, mcp_api_key=""), fit_runner=_fake_fit_runner, fit_cooldown_s=0.0)
            with TestClient(app_ok) as client:
                resp = client.post("/api/activities/run-fit/fetch-fit")
                self.assertEqual(resp.status_code, 200)
                body = resp.json()
                self.assertTrue(body["has_fit"])
                self.assertEqual(body["fit_status"], "ok")
                self.assertEqual(body["fit"]["insights"]["hr_drift_bpm"], 5)

                cached = client.get("/api/activities/run-fit/details")
                self.assertEqual(cached.status_code, 200)
                self.assertTrue(cached.json()["has_fit"])

    def test_mcp_activity_details_compaction_gzip_and_archive_cache(self) -> None:
        from garmin_hub.db import upsert_activity, upsert_activity_detail, upsert_activity_fit

        secret = "test-mcp-opt-token"
        headers = {
            "Authorization": f"Bearer {secret}",
            "Accept": "application/json, text/event-stream",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            _seed_db(data_dir)
            today_iso = dt.date.today().isoformat()
            now_iso = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                upsert_daily_metric(
                    conn,
                    today_iso,
                    {
                        "sleep_need_factors_json": '{"baseline_min":470}',
                        "sleep_score_qualifiers_json": '{"duration":"GOOD"}',
                        "bb_events_json": '[{"type":"SLEEP","impact":40}]',
                    },
                    now_iso,
                )
                upsert_activity_detail(
                    conn,
                    "1001",
                    {
                        "summaryDTO": {"recoveryHeartRate": 30, "groundContactTime": 250.0},
                        "splitSummaries": [{"splitType": "RWD_RUN", "distance": 5000.0, "averageHR": 142}],
                    },
                    now_iso,
                )
                upsert_activity_fit(
                    conn,
                    "1001",
                    fit_summary={
                        "parser_version": 1,
                        "x_axis": "active_min",
                        "series": {"t_min": [0.0, 5.0], "hr": [140, 150]},
                        "insights": {"hr_drift_bpm": 4, "pace_split": "even"},
                        "laps": [{"index": 1, "duration_s": 300}],
                    },
                    fit_status="ok",
                    parser_version=1,
                    fetched_at=now_iso,
                )
                insert_llm_run(
                    conn,
                    created_at=now_iso,
                    window_days=14,
                    provider="openrouter",
                    model="deepseek/deepseek-chat",
                    prompt_hash="wr1",
                    input_tokens=100,
                    output_tokens=50,
                    cost_usd=0.0001,
                    latency_ms=400,
                    summary_json=json.dumps(
                        {
                            "headline": "Good run",
                            "workout_review": {
                                "activity_id": "1001",
                                "date_iso": today_iso,
                                "sport": "running",
                                "headline": "Smooth aerobic base",
                            },
                        }
                    ),
                    status="ok",
                    error_text=None,
                )
                conn.commit()
                write_snapshot_atomic(
                    build_snapshot(conn, api_key_expires_at="2027-12-01"),
                    data_dir / "garmin.json",
                )
            finally:
                conn.close()

            app = create_app(_make_settings(data_dir, mcp_api_key=secret))
            with TestClient(app) as client:
                # 1. GZip compresses large REST JSON payloads when requested.
                gz_resp = client.get("/garmin.json", headers={"Accept-Encoding": "gzip"})
                self.assertEqual(gz_resp.status_code, 200)
                self.assertEqual(gz_resp.headers.get("content-encoding"), "gzip")

                # 2. Overview compaction drops raw *_json strings, hr_zones_profile, chart points, and null keys.
                ov_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_overview", "arguments": {}},
                    },
                    headers=headers,
                )
                self.assertEqual(ov_resp.status_code, 200)
                ov = _parse_tool_payload(ov_resp.json())
                self.assertEqual(ov["today"]["steps"], 8123)
                self.assertNotIn("sleep_need_factors_json", ov["today"])
                self.assertNotIn("sleep_score_qualifiers_json", ov["today"])
                self.assertNotIn("bb_events_json", ov["today"])
                self.assertTrue(all(v is not None for v in ov["today"].values()))
                self.assertNotIn("hr_zones_profile", ov["insights"])
                self.assertIn("pmc", ov["insights"])
                self.assertIn("data_coverage", ov["insights"])
                hr_curve = ov["insights"]["sleep_intelligence"].get("hr_curve")
                if isinstance(hr_curve, dict):
                    self.assertNotIn("points", hr_curve)
                sched = ov["insights"]["sleep_intelligence"].get("schedule_7d")
                if isinstance(sched, dict):
                    self.assertNotIn("axis_labels", sched)
                    for night in sched.get("nights", []):
                        self.assertNotIn("left_pct", night)
                        self.assertNotIn("width_pct", night)

                # 3. garmin_get_daily_metrics strips raw *_json and null keys.
                dm_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 11,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_daily_metrics", "arguments": {"days": 7}},
                    },
                    headers=headers,
                )
                self.assertEqual(dm_resp.status_code, 200)
                dm_day = _parse_tool_payload(dm_resp.json())["days"][0]
                self.assertNotIn("sleep_need_factors_json", dm_day)
                self.assertTrue(all(v is not None for v in dm_day.values()))

                # 4. garmin_list_activities exposes detail/FIT/review flags.
                list_act_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 12,
                        "method": "tools/call",
                        "params": {"name": "garmin_list_activities", "arguments": {"days": 7}},
                    },
                    headers=headers,
                )
                self.assertEqual(list_act_resp.status_code, 200)
                act_item = _parse_tool_payload(list_act_resp.json())["activities"][0]
                self.assertTrue(act_item["has_detail"])
                self.assertTrue(act_item["has_fit"])
                self.assertTrue(act_item["has_workout_review"])
                self.assertEqual(act_item["detail_summary"]["watch_hrr_2m_bpm"], 30)

                # 5. garmin_get_activity_details returns details + FIT without series + workout_review.
                det_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 13,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_activity_details", "arguments": {"activity_id": "1001"}},
                    },
                    headers=headers,
                )
                self.assertEqual(det_resp.status_code, 200)
                det = _parse_tool_payload(det_resp.json())
                self.assertTrue(det["found"])
                self.assertTrue(det["has_detail"])
                self.assertTrue(det["has_fit"])
                self.assertNotIn("series", det["fit"])
                self.assertEqual(det["fit"]["insights"]["hr_drift_bpm"], 4)
                self.assertEqual(len(det["fit"]["laps"]), 1)
                self.assertEqual(det["workout_review"]["headline"], "Smooth aerobic base")

                missing_det_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 14,
                        "method": "tools/call",
                        "params": {"name": "garmin_get_activity_details", "arguments": {"activity_id": "missing-999"}},
                    },
                    headers=headers,
                )
                self.assertEqual(missing_det_resp.status_code, 200)
                self.assertFalse(_parse_tool_payload(missing_det_resp.json())["found"])

                # 6. Archive cache invalidates immediately when a new activity is inserted.
                first_years = client.get("/api/activities?days=30").json()["available_years"]
                self.assertNotIn(2024, first_years)
                conn = connect_db(data_dir / "garmin.sqlite")
                try:
                    upsert_activity(
                        conn,
                        {
                            "activity_id": "2024-1",
                            "start_time_utc": "2024-06-15 08:00:00",
                            "start_time_local": "2024-06-15 10:00:00",
                            "date_iso": "2024-06-15",
                            "activity_type": "running",
                            "duration_s": 1800.0,
                            "distance_m": 6000.0,
                            "raw_json": "{}",
                        },
                        "2026-12-30T23:59:59Z",
                    )
                    conn.commit()
                finally:
                    conn.close()
                updated_years = client.get("/api/activities?days=30").json()["available_years"]
                self.assertIn(2024, updated_years)

    def test_date_range_pagination_in_mcp_and_activities_api(self) -> None:
        secret = "test-mcp-range-token"
        headers = {
            "Authorization": f"Bearer {secret}",
            "Accept": "application/json, text/event-stream",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            _seed_db(data_dir)
            conn = connect_db(data_dir / "garmin.sqlite")
            try:
                upsert_daily_metric(
                    conn,
                    "2024-06-15",
                    {
                        "sleep_seconds": 25200,
                        "sleep_score": 78,
                        "resting_hr": 53,
                        "hrv_last_night": 58.0,
                        "body_battery_high": 80,
                    },
                    "2024-06-15T10:00:00Z",
                )
                upsert_activity(
                    conn,
                    {
                        "activity_id": "act-2024",
                        "start_time_utc": "2024-06-15 08:00:00",
                        "start_time_local": "2024-06-15 10:00:00",
                        "date_iso": "2024-06-15",
                        "activity_type": "running",
                        "name": "Archive Run",
                        "duration_s": 1800.0,
                        "distance_m": 5000.0,
                        "raw_json": "{}",
                    },
                    "2024-06-15T10:00:00Z",
                )
                conn.commit()
            finally:
                conn.close()

            app = create_app(_make_settings(data_dir, mcp_api_key=secret))
            with TestClient(app) as client:
                sleep_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "garmin_get_sleep",
                            "arguments": {"start_date": "2024-06-10", "end_date": "2024-06-20"},
                        },
                    },
                    headers=headers,
                )
                self.assertEqual(sleep_resp.status_code, 200)
                sleep_data = _parse_tool_payload(sleep_resp.json())
                self.assertEqual([d["date_iso"] for d in sleep_data["days"]], ["2024-06-15"])

                rec_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "garmin_get_recovery",
                            "arguments": {"start_date": "2024-06-10", "end_date": "2024-06-20"},
                        },
                    },
                    headers=headers,
                )
                self.assertEqual(rec_resp.status_code, 200)
                rec_data = _parse_tool_payload(rec_resp.json())
                self.assertEqual([d["date_iso"] for d in rec_data["days"]], ["2024-06-15"])

                act_resp = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "garmin_list_activities",
                            "arguments": {"start_date": "2024-06-01", "end_date": "2024-06-30", "limit": 100},
                        },
                    },
                    headers=headers,
                )
                self.assertEqual(act_resp.status_code, 200)
                act_data = _parse_tool_payload(act_resp.json())
                self.assertEqual(act_data["since"], "2024-06-01")
                self.assertEqual(act_data["until"], "2024-06-30")
                self.assertEqual([a["activity_id"] for a in act_data["activities"]], ["act-2024"])

                rest_resp = client.get("/api/activities?start_date=2024-06-01&end_date=2024-06-30")
                self.assertEqual(rest_resp.status_code, 200)
                rest_body = rest_resp.json()
                self.assertEqual(rest_body["since"], "2024-06-01")
                self.assertEqual(rest_body["until"], "2024-06-30")
                self.assertEqual([a["activity_id"] for a in rest_body["activities"]], ["act-2024"])

                self.assertEqual(client.get("/api/activities?start_date=bad-date").status_code, 400)
                self.assertEqual(
                    client.get("/api/activities?start_date=2026-12-30&end_date=2026-12-01").status_code,
                    400,
                )


if __name__ == "__main__":
    unittest.main()
