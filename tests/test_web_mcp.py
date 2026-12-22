"""Offline integration tests for FastAPI routes, Bearer auth, and Streamable HTTP /mcp."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from garmin_hub.config import Settings
from garmin_hub.db import (
    connect_db,
    init_db,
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
    "garmin_get_trends",
    "garmin_get_llm_briefs",
}


def _make_settings(data_dir: Path, mcp_api_key: str) -> Settings:
    return Settings(
        garmin_api_key="unused-offline-key",
        garmin_api_key_expires_at="2027-12-01",
        mcp_api_key=mcp_api_key,
        data_dir=data_dir,
        sync_interval_minutes=60,
        llm_provider="none",
        llm_model="",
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
                "raw_json": "{}",
            },
            now_iso,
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
                self.assertTrue(hdata["db_exists"])
                self.assertTrue(hdata["snapshot_exists"])
                self.assertFalse(hdata["stale"])
                self.assertFalse(hdata["mcp_configured"])

                snap = client.get("/garmin.json")
                self.assertEqual(snap.status_code, 200)
                self.assertEqual(snap.headers.get("cache-control"), "no-store")
                self.assertEqual(snap.json()["schema_version"], 1)

                trends = client.get("/api/trends?days=30")
                self.assertEqual(trends.status_code, 200)
                tdata = trends.json()
                self.assertEqual(tdata["days"], 30)
                self.assertEqual(len(tdata["daily"]), 1)
                self.assertEqual(len(tdata["vo2_max"]), 1)
                self.assertIn("readiness", tdata)
                self.assertIn("acwr", tdata)
                self.assertIn("weight", tdata)

                acts_resp = client.get("/api/activities?days=30")
                self.assertEqual(acts_resp.status_code, 200)
                self.assertEqual(acts_resp.json()["count"], 1)

                briefs_resp = client.get("/api/briefs?limit=5")
                self.assertEqual(briefs_resp.status_code, 200)
                self.assertEqual(briefs_resp.json()["count"], 0)

                index_resp = client.get("/")
                self.assertEqual(index_resp.status_code, 200)
                self.assertIn("garminHub()", index_resp.text)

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


if __name__ == "__main__":
    unittest.main()
