"""FastAPI wrapper serving /health, /garmin.json, /api/trends, and Bearer-protected /mcp."""

from __future__ import annotations

import datetime as dt
import hmac
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from garmin_hub import __version__
from garmin_hub.analytics import compute_baselines
from garmin_hub.config import Settings
from garmin_hub.db import connect_db, init_db
from garmin_hub.mcp_server import create_mcp_http_app, create_mcp_server
from garmin_hub.snapshot import DAILY_SERIES_FIELDS, build_snapshot


async def _send_json_error(
    send: Send,
    status_code: int,
    detail: str,
    *,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class BearerAuthMiddleware:
    """Pure ASGI Bearer token guard for /mcp routes (fails closed when key is empty)."""

    def __init__(self, app: ASGIApp, *, mcp_api_key: str) -> None:
        self._app = app
        self._mcp_api_key = mcp_api_key.strip()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        path = scope.get("path", "")
        if not (path == "/mcp" or path.startswith("/mcp/")):
            await self._app(scope, receive, send)
            return

        if not self._mcp_api_key:
            await _send_json_error(send, 503, "MCP_API_KEY is not configured")
            return

        auth_header = ""
        for key, value in scope.get("headers", []):
            if key.lower() == b"authorization":
                auth_header = value.decode("latin-1")
                break

        scheme, sep, token = auth_header.partition(" ")
        if not sep or scheme.lower() != "bearer" or not hmac.compare_digest(
            token.strip().encode("utf-8"),
            self._mcp_api_key.encode("utf-8"),
        ):
            await _send_json_error(
                send,
                401,
                "Unauthorized",
                extra_headers=[(b"www-authenticate", b"Bearer")],
            )
            return

        await self._app(scope, receive, send)


def create_app(settings: Settings) -> FastAPI:
    """Create the FastAPI application serving REST endpoints and stateless Streamable HTTP /mcp."""
    db_path = settings.data_dir / "garmin.sqlite"
    snapshot_path = settings.data_dir / "garmin.json"

    mcp_server = create_mcp_server(db_path, api_key_expires_at=settings.garmin_api_key_expires_at)
    mcp_app = create_mcp_http_app(mcp_server)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        conn = connect_db(db_path)
        try:
            init_db(conn)
        finally:
            conn.close()
        async with mcp_server.session_manager.run():
            yield

    app = FastAPI(title="garmin-hub", version=__version__, lifespan=lifespan)
    app.add_middleware(BearerAuthMiddleware, mcp_api_key=settings.mcp_api_key)

    @app.get("/health")
    def health() -> dict[str, Any]:
        db_exists = db_path.exists()
        stale = True
        last_sync_ok_at: str | None = None
        if db_exists:
            conn = connect_db(db_path)
            try:
                init_db(conn)
                snap = build_snapshot(conn, api_key_expires_at=settings.garmin_api_key_expires_at)
                stale = bool(snap["meta"]["stale"])
                last_sync_ok_at = snap["meta"]["last_sync_ok_at"]
            finally:
                conn.close()
        return {
            "status": "ok",
            "version": __version__,
            "db_exists": db_exists,
            "snapshot_exists": snapshot_path.exists(),
            "stale": stale,
            "last_sync_ok_at": last_sync_ok_at,
            "mcp_configured": bool(settings.mcp_api_key),
        }

    @app.get("/garmin.json")
    def get_snapshot() -> JSONResponse:
        if snapshot_path.exists():
            payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
        else:
            conn = connect_db(db_path)
            try:
                init_db(conn)
                payload = build_snapshot(conn, api_key_expires_at=settings.garmin_api_key_expires_at)
            finally:
                conn.close()
        return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})

    @app.get("/api/trends")
    def get_trends(days: int = Query(default=30, ge=1, le=365)) -> dict[str, Any]:
        today = dt.date.today()
        start_iso = (today - dt.timedelta(days=days - 1)).isoformat()
        baseline_start = (today - dt.timedelta(days=max(days, 90) - 1)).isoformat()

        conn = connect_db(db_path)
        try:
            init_db(conn)
            daily_rows = conn.execute(
                f"""
                SELECT {", ".join(DAILY_SERIES_FIELDS)}
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                ORDER BY date_iso ASC
                """,
                (start_iso, today.isoformat()),
            ).fetchall()
            vo2_rows = conn.execute(
                """
                SELECT date_iso, vo2_max_running, vo2_max_cycling, vo2_max_generic,
                       fitness_age, achievable_fitness_age, source_endpoint
                FROM vo2_max_records
                WHERE date_iso BETWEEN ? AND ?
                ORDER BY date_iso ASC
                """,
                (start_iso, today.isoformat()),
            ).fetchall()
            baseline_rows = conn.execute(
                """
                SELECT date_iso, resting_hr, hrv_last_night, sleep_seconds, steps,
                       body_battery_high, sleep_start_ts
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                ORDER BY date_iso ASC
                """,
                (baseline_start, today.isoformat()),
            ).fetchall()
        finally:
            conn.close()

        return {
            "days": days,
            "daily": [dict(row) for row in daily_rows],
            "vo2_max": [dict(row) for row in vo2_rows],
            "baselines": compute_baselines([dict(row) for row in baseline_rows], today=today),
        }

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(
            content=(
                "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>garmin-hub</title></head>"
                "<body><h1>garmin-hub</h1>"
                "<p>Phase 2 API &amp; read-only MCP active (interactive UI arrives in Phase 3).</p>"
                "<ul>"
                "<li><a href='/health'>/health</a></li>"
                "<li><a href='/garmin.json'>/garmin.json</a></li>"
                "<li><a href='/api/trends?days=30'>/api/trends?days=30</a></li>"
                "<li><code>POST /mcp</code> (Bearer auth required)</li>"
                "</ul></body></html>"
            )
        )

    # Mount MCP Streamable HTTP app last so explicit FastAPI routes win and POST /mcp has no 307 redirect.
    app.mount("/", mcp_app)
    return app
