"""FastAPI wrapper serving the vendored web dashboard, REST APIs, and Bearer-protected /mcp."""

from __future__ import annotations

import datetime as dt
import hmac
import json
import os
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from garmin_hub import __version__
from garmin_hub.analytics import (
    _normalize_pr_sport,
    compute_active_minutes,
    compute_activity_detail_deltas,
    compute_activity_hrr,
    compute_activity_prs,
    compute_acwr,
    compute_baselines,
    compute_daily_acwr_series,
    compute_daily_load_target,
    compute_daily_pmc_series,
    compute_daily_readiness_series,
    compute_daily_weight_ema_series,
    compute_hrr_trends,
    compute_pmc,
    compute_readiness,
    compute_sport_context,
    compute_sport_hrr_summary,
    compute_weight_analytics,
    enrich_activity,
    is_training_activity,
    parse_activity_detail,
)
from garmin_hub.config import Settings
from garmin_hub.db import (
    connect_db,
    count_year_data,
    get_activity_detail,
    get_sync_state,
    get_year_review,
    init_db,
    list_available_years,
    load_activity_details_map,
    load_hr_meta_and_resting,
    load_hr_values_for_dates,
    next_date_iso,
    upsert_activity_detail,
    upsert_activity_fit,
    upsert_year_review_stats,
    user_today,
)
from garmin_hub.fit_parser import FIT_PARSER_VERSION, parse_fit_activity
from garmin_hub.year_review import (
    YEAR_REVIEW_STATS_VERSION,
    compute_year_review_stats,
    run_year_review_ai,
)
from garmin_hub.mcp_server import create_mcp_http_app, create_mcp_server
from garmin_hub.snapshot import (
    ACTIVITY_SNAPSHOT_FIELDS,
    DAILY_SERIES_FIELDS,
    build_insights_bundle,
    build_snapshot,
    build_system_status,
    load_hr_zone_bounds,
    refresh_snapshot_meta,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
INITIAL_BACKFILL_DAYS = 30
BACKGROUND_SYNC_DAYS = 4
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#161822"/>'
    '<polyline points="26 16 22 16 19 25 13 7 10 16 6 16" fill="none" '
    'stroke="#38bdf8" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>'
    "</svg>"
)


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


def _load_workout_reviews_by_activity(conn: Any, *, limit: int = 200) -> dict[str, dict[str, Any]]:
    """Index the latest saved workout_review per activity_id from successful llm_runs."""
    rows = conn.execute(
        """
        SELECT created_at, summary_json
        FROM llm_runs
        WHERE status = 'ok' AND summary_json IS NOT NULL
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    reviews: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            summary = json.loads(row["summary_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(summary, dict):
            continue
        wr = summary.get("workout_review")
        if not isinstance(wr, dict):
            continue
        act_id = str(wr.get("activity_id") or "").strip()
        if not act_id or act_id in reviews:
            continue
        reviews[act_id] = {**wr, "created_at": row["created_at"]}
    return reviews


def _format_brief_error_detail(exc: Exception) -> str:
    """Turn raw LLM provider errors into clear, actionable user-facing messages."""
    raw = f"{type(exc).__name__}: {exc}"[:360]
    low = raw.lower()
    if any(tok in low for tok in ("429", "rate limit", "quota", "credit", "insufficient", "limit exceeded")):
        return f"Provider rate limit or quota exceeded: {raw}"
    if any(tok in low for tok in ("401", "403", "api key", "unauthorized", "invalid key")):
        return f"Provider auth error (check API key in .env): {raw}"
    if any(tok in low for tok in ("timeout", "timed out", "connect")):
        return f"AI provider unreachable or timed out: {raw}"
    return f"AI provider error: {raw}"


def _resolve_build_sha() -> str | None:
    """Resolve short build SHA from GARMIN_HUB_BUILD_SHA, local git HEAD, or Docker .build_time."""
    env_sha = os.environ.get("GARMIN_HUB_BUILD_SHA", "").strip()
    if env_sha:
        return env_sha[:12]
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        sha = res.stdout.strip()
        if res.returncode == 0 and sha:
            return sha[:12]
    except Exception:
        pass
    for stamp_path in (Path("/app/.build_time"), Path.cwd() / ".build_time"):
        try:
            if stamp_path.is_file():
                stamp = stamp_path.read_text(encoding="utf-8").strip()
                if stamp:
                    return stamp[:16]
        except Exception:
            pass
    return None


def create_app(
    settings: Settings,
    *,
    sync_runner: Callable[[Settings, str, int], dict[str, Any]] | None = None,
    sync_cooldown_s: float = 60.0,
    brief_runner: Callable[..., dict[str, Any]] | None = None,
    brief_cooldown_s: float = 10.0,
    fit_runner: Callable[[Settings, str, str | None], dict[str, Any]] | None = None,
    fit_cooldown_s: float = 5.0,
    year_ai_runner: Callable[..., dict[str, Any]] | None = None,
    background_sync: bool = False,
    backfill_runner: Callable[[Settings, str, int], dict[str, Any]] | None = None,
) -> FastAPI:
    """Create the FastAPI application serving static UI, REST endpoints, and Streamable HTTP /mcp.

    background_sync=True (used by `garmin-hub serve`) runs the periodic sync loop in a daemon thread:
    first run on an empty DB backfills INITIAL_BACKFILL_DAYS, then syncs every SYNC_INTERVAL_MINUTES.
    """
    db_path = settings.data_dir / "garmin.sqlite"
    snapshot_path = settings.data_dir / "garmin.json"
    build_sha = _resolve_build_sha()
    _sync_lock = threading.Lock()
    _last_sync_at: float | None = None
    _last_brief_at: float | None = None
    _fit_lock_guard = threading.Lock()
    _fit_locks: dict[str, threading.Lock] = {}
    _last_fit_at: float | None = None
    _stop_sync = threading.Event()
    _hrr_cache: dict[tuple[str, str, str, float | None], dict[str, Any] | None] = {}
    _hrr_cache_max = 500

    def _attach_hrr_cached(conn: Any, rows: list[Any]) -> dict[str, dict[str, Any] | None]:
        """Load intraday HR only for uncached activity dates and return {activity_id: hrr}."""
        if not rows:
            return {}
        row_dates = [str(r["date_iso"]) for r in rows if r["date_iso"]]
        hr_meta, resting_map = load_hr_meta_and_resting(conn, row_dates)

        missing_hr_dates: set[str] = set()
        row_cache_keys: list[tuple[str, str, str, float | None]] = []
        for r in rows:
            d_iso = str(r["date_iso"] or "")
            d_next = next_date_iso(d_iso) or ""
            key = (
                str(r["activity_id"]),
                hr_meta.get(d_iso, ""),
                hr_meta.get(d_next, "") if d_next else "",
                resting_map.get(d_iso),
            )
            row_cache_keys.append(key)
            if key not in _hrr_cache:
                if d_iso and d_iso in hr_meta:
                    missing_hr_dates.add(d_iso)
                if d_next and d_next in hr_meta:
                    missing_hr_dates.add(d_next)

        hr_values_map = load_hr_values_for_dates(conn, sorted(missing_hr_dates)) if missing_hr_dates else {}
        hrr_by_activity_id: dict[str, dict[str, Any] | None] = {}
        for r, key in zip(rows, row_cache_keys):
            r_dict = dict(r)
            if key in _hrr_cache:
                hrr = _hrr_cache[key]
            else:
                d_iso = str(r_dict.get("date_iso") or "")
                d_next = next_date_iso(d_iso) or ""
                merged_vals = list(hr_values_map.get(d_iso, ()))
                if d_next and d_next in hr_values_map:
                    merged_vals.extend(hr_values_map[d_next])
                hrr = compute_activity_hrr(r_dict, merged_vals or None, resting_hr=resting_map.get(d_iso))
                if len(_hrr_cache) >= _hrr_cache_max:
                    _hrr_cache.pop(next(iter(_hrr_cache)))
                _hrr_cache[key] = hrr
            hrr_by_activity_id[str(r_dict["activity_id"])] = hrr
        return hrr_by_activity_id

    def _sync_loop(api_key: str) -> None:
        from garmin_hub.cli import _run_backfill, _run_sync_cycle

        sync = sync_runner or _run_sync_cycle
        fill = backfill_runner or _run_backfill
        conn = connect_db(db_path)
        try:
            db_empty = conn.execute("SELECT 1 FROM daily_metrics LIMIT 1").fetchone() is None
        finally:
            conn.close()
        if db_empty:
            print(f"First run: backfilling {INITIAL_BACKFILL_DAYS} days from Garmin...", flush=True)
            try:
                with _sync_lock:
                    print(json.dumps(fill(settings, api_key, INITIAL_BACKFILL_DAYS)), flush=True)
            except Exception as exc:  # noqa: BLE001 — keep server alive; periodic sync still runs
                print(f"Initial backfill failed: {type(exc).__name__}: {exc}"[:500], flush=True)
        while not _stop_sync.is_set():
            try:
                with _sync_lock:
                    summary = sync(settings, api_key, BACKGROUND_SYNC_DAYS)
                summary = dict(summary)
                summary.pop("snapshot_path", None)
                print(json.dumps(summary), flush=True)
            except Exception as exc:  # noqa: BLE001 — keep loop alive on transient failures
                print(f"Background sync failed: {type(exc).__name__}: {exc}"[:500], flush=True)
            _stop_sync.wait(timeout=settings.sync_interval_minutes * 60)

    mcp_server = create_mcp_server(
        db_path,
        api_key_expires_at=settings.garmin_api_key_expires_at,
        user_height_cm=settings.user_height_cm,
        user_birth_year=settings.user_birth_year,
        user_gender=settings.user_gender,
    )
    mcp_app = create_mcp_http_app(mcp_server)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        conn = connect_db(db_path)
        try:
            init_db(conn)
        finally:
            conn.close()
        api_key = settings.garmin_api_key.strip()
        if background_sync:
            if api_key:
                threading.Thread(target=_sync_loop, args=(api_key,), name="garmin-sync", daemon=True).start()
            else:
                print("GARMIN_API_KEY is not set: background sync disabled (dashboard shows existing data only).", flush=True)
        async with mcp_server.session_manager.run():
            yield
        _stop_sync.set()

    app = FastAPI(title="garmin-hub", version=__version__, lifespan=lifespan)
    app.add_middleware(BearerAuthMiddleware, mcp_api_key=settings.mcp_api_key)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/health")
    def health() -> dict[str, Any]:
        db_exists = db_path.exists()
        stale = True
        last_sync_ok_at: str | None = None
        overall_status = "warning"
        api_key_warning = False
        has_error = False
        if db_exists:
            conn = connect_db(db_path)
            try:
                init_db(conn)
                sys_status = build_system_status(
                    conn,
                    api_key_expires_at=settings.garmin_api_key_expires_at,
                    event_limit=1,
                )
                stale = bool(sys_status["sync"]["stale"])
                last_sync_ok_at = sys_status["sync"]["last_sync_ok_at"]
                overall_status = str(sys_status["overall_status"])
                api_key_warning = bool(sys_status["api_key"]["warning"])
                has_error = overall_status == "error"
            finally:
                conn.close()
        return {
            "status": "ok",
            "version": __version__,
            "build_sha": build_sha,
            "overall_status": overall_status,
            "has_error": has_error,
            "api_key_warning": api_key_warning,
            "db_exists": db_exists,
            "snapshot_exists": snapshot_path.exists(),
            "stale": stale,
            "last_sync_ok_at": last_sync_ok_at,
            "mcp_configured": bool(settings.mcp_api_key),
        }

    @app.get("/garmin.json")
    def get_snapshot() -> JSONResponse:
        if snapshot_path.exists():
            cached = json.loads(snapshot_path.read_text(encoding="utf-8"))
            if db_path.exists():
                conn = connect_db(db_path)
                try:
                    init_db(conn)
                    state = get_sync_state(conn)
                finally:
                    conn.close()
                meta = dict(cached.get("meta") or {})
                meta["last_error"] = state.get("last_error") or None
                meta["last_attempt_at"] = state.get("last_attempt_at") or meta.get("last_attempt_at")
                cached = {**cached, "meta": meta}
            payload = refresh_snapshot_meta(
                cached,
                api_key_expires_at=settings.garmin_api_key_expires_at,
            )
        else:
            conn = connect_db(db_path)
            try:
                init_db(conn)
                payload = build_snapshot(
                    conn,
                    api_key_expires_at=settings.garmin_api_key_expires_at,
                    user_height_cm=settings.user_height_cm,
                    user_birth_year=settings.user_birth_year,
                    user_gender=settings.user_gender,
                )
            finally:
                conn.close()
        return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})

    @app.get("/api/trends")
    def get_trends(days: int = Query(default=30, ge=1, le=365)) -> dict[str, Any]:
        conn = connect_db(db_path)
        try:
            init_db(conn)
            today = user_today(conn)
            start_iso = (today - dt.timedelta(days=days - 1)).isoformat()
            baseline_start = (today - dt.timedelta(days=max(days, 90) - 1)).isoformat()
            acwr_load_start = (today - dt.timedelta(days=max(days, 90) + 60)).isoformat()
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
                f"""
                SELECT {", ".join(DAILY_SERIES_FIELDS)}
                FROM daily_metrics
                WHERE date_iso BETWEEN ? AND ?
                ORDER BY date_iso ASC
                """,
                (baseline_start, today.isoformat()),
            ).fetchall()
            load_rows = conn.execute(
                """
                SELECT date_iso, activity_type, duration_s, distance_m, avg_hr, training_load, raw_json
                FROM activities
                WHERE date_iso BETWEEN ? AND ?
                """,
                (acwr_load_start, today.isoformat()),
            ).fetchall()
            hrr_start = (today - dt.timedelta(days=max(days, 180) - 1)).isoformat()
            hrr_candidate_rows = conn.execute(
                """
                SELECT activity_id, date_iso, start_time_utc, start_time_local, activity_type,
                       duration_s, elevation_gain_m, avg_hr, max_hr, training_load, raw_json
                FROM activities
                WHERE date_iso BETWEEN ? AND ?
                """,
                (hrr_start, today.isoformat()),
            ).fetchall()
            cardio_rows = [
                r
                for r in hrr_candidate_rows
                if is_training_activity(dict(r))
                and _normalize_pr_sport(r["activity_type"]) != "strength_training"
            ]
            cardio_hrr_map = _attach_hrr_cached(conn, cardio_rows)
            daily_dicts = [dict(row) for row in daily_rows]
            baseline_dicts = [dict(row) for row in baseline_rows]
            load_dicts = [dict(row) for row in load_rows]
            insights, weight_goal_kg, _hr_bounds = build_insights_bundle(
                conn,
                baseline_dicts,
                load_dicts,
                today=today,
                vo2_rows=[dict(row) for row in vo2_rows],
                user_height_cm=settings.user_height_cm,
                user_birth_year=settings.user_birth_year,
                user_gender=settings.user_gender,
            )
        finally:
            conn.close()

        baselines = compute_baselines(baseline_dicts, today=today)
        date_keys = [str(r["date_iso"]) for r in daily_dicts]
        readiness_series = compute_daily_readiness_series(daily_dicts, load_dicts, baselines)
        acwr_series = compute_daily_acwr_series(load_dicts, date_keys)
        pmc_series = compute_daily_pmc_series(load_dicts, date_keys)
        weight_ema_series = compute_daily_weight_ema_series(baseline_dicts)
        enriched_daily = [
            {
                **row,
                "active_minutes": compute_active_minutes(row),
                "readiness_est": readiness_series.get(str(row["date_iso"])),
                "acwr": acwr_series.get(str(row["date_iso"])),
                "ctl": pmc_series.get(str(row["date_iso"]), {}).get("ctl"),
                "atl": pmc_series.get(str(row["date_iso"]), {}).get("atl"),
                "tsb": pmc_series.get(str(row["date_iso"]), {}).get("tsb"),
                "weight_ema": weight_ema_series.get(str(row["date_iso"])),
            }
            for row in daily_dicts
        ]

        cardio_enriched = [
            {**dict(r), "hrr": cardio_hrr_map.get(str(r["activity_id"]))}
            for r in cardio_rows
        ]
        readiness_latest = compute_readiness(baseline_dicts, load_dicts, today=today, baselines=baselines)
        pmc_latest = compute_pmc(load_dicts, today=today)
        return {
            "days": days,
            "daily": enriched_daily,
            "vo2_max": [dict(row) for row in vo2_rows],
            "baselines": baselines,
            "readiness": readiness_latest,
            "acwr": compute_acwr(load_dicts, today=today),
            "pmc": pmc_latest,
            "load_target": compute_daily_load_target(
                baseline_dicts,
                load_dicts,
                readiness_latest,
                pmc_latest,
                today=today,
            ),
            "weight": compute_weight_analytics(
                baseline_dicts,
                today=today,
                goal_kg=weight_goal_kg,
                user_profile=insights.get("user_profile"),
            ),
            "insights": insights,
            "hrr_trends": compute_hrr_trends(cardio_enriched, today=today),
        }

    @app.get("/api/activities")
    def get_activities(
        days: int = Query(default=90, ge=1, le=365),
        year: int | None = Query(default=None, ge=2000, le=2100),
        activity_type: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=400),
    ) -> dict[str, Any]:
        conn = connect_db(db_path)
        try:
            init_db(conn)
            today = user_today(conn)
            params: list[Any] = []
            if year is not None:
                since = f"{year}-01-01"
                until = f"{year}-12-31"
                date_clause = "date_iso >= ? AND date_iso <= ?"
                params.extend([since, until])
            else:
                since = (today - dt.timedelta(days=days - 1)).isoformat()
                date_clause = "date_iso >= ?"
                params.append(since)
            type_clause = ""
            if activity_type and activity_type.strip():
                type_clause = "AND LOWER(activity_type) = LOWER(?)"
                params.append(activity_type.strip())
            params.append(limit)
            rows = conn.execute(
                f"""
                SELECT {", ".join(ACTIVITY_SNAPSHOT_FIELDS)}, start_time_utc, raw_json
                FROM activities
                WHERE {date_clause} {type_clause}
                ORDER BY COALESCE(start_time_utc, start_time_local, date_iso) DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            all_pr_rows = conn.execute(
                """
                SELECT activity_id, date_iso, start_time_utc, start_time_local, activity_type,
                       duration_s, distance_m, elevation_gain_m, avg_hr, max_hr, training_load,
                       aerobic_te, anaerobic_te, diff_body_battery, raw_json
                FROM activities
                """
            ).fetchall()
            hr_bounds = load_hr_zone_bounds(conn)
            workout_reviews = _load_workout_reviews_by_activity(conn)
            details_map = load_activity_details_map(conn, [str(r["activity_id"]) for r in rows])
            hrr_by_activity_id = _attach_hrr_cached(conn, list(rows))
        finally:
            conn.close()

        enriched_rows = [
            enrich_activity(
                dict(r),
                hr_zone_bounds=hr_bounds,
                hrr=hrr_by_activity_id.get(str(r["activity_id"])),
                detail_row=details_map.get(str(r["activity_id"])),
            )
            for r in rows
        ]

        enriched_all_for_prs = [
            enrich_activity(
                dict(row),
                hr_zone_bounds=hr_bounds,
                hrr=hrr_by_activity_id.get(str(row["activity_id"])),
            )
            for row in all_pr_rows
        ]
        hrr_by_sport = compute_sport_hrr_summary(enriched_rows)
        latest_training_context = compute_sport_context(
            enriched_all_for_prs,
            today=today,
            max_age_days=14,
        )
        training_sports = sorted(
            {
                _normalize_pr_sport(a.get("activity_type"))
                for a in enriched_rows
                if is_training_activity(a)
            }
        )
        training_context_by_sport: dict[str, dict[str, Any]] = {}
        for sp in training_sports:
            ctx = compute_sport_context(
                enriched_all_for_prs,
                today=today,
                sport_filter=sp,
                max_age_days=90,
            )
            if ctx is not None:
                training_context_by_sport[sp] = ctx

        available_years = sorted(
            {
                int(str(r["date_iso"])[:4])
                for r in all_pr_rows
                if r["date_iso"] and str(r["date_iso"])[:4].isdigit()
            },
            reverse=True,
        )
        return {
            "since": since,
            "year": year,
            "available_years": available_years,
            "count": len(enriched_rows),
            "activities": enriched_rows,
            "prs": compute_activity_prs(enriched_all_for_prs),
            "hrr_by_sport": hrr_by_sport,
            "latest_training_context": latest_training_context,
            "training_context_by_sport": training_context_by_sport,
            "workout_reviews": workout_reviews,
        }

    def _build_activity_details_payload(conn: Any, activity_id: str) -> dict[str, Any] | None:
        act_row = conn.execute(
            "SELECT activity_id, activity_type, date_iso, start_time_utc, start_time_local FROM activities WHERE activity_id = ?",
            (str(activity_id),),
        ).fetchone()
        if act_row is None:
            return None
        detail_row = get_activity_detail(conn, str(activity_id))
        target_sport = _normalize_pr_sport(act_row["activity_type"])
        target_date = str(act_row["date_iso"] or "")
        target_ts = str(act_row["start_time_utc"] or act_row["start_time_local"] or target_date)
        prior_rows = conn.execute(
            """
            SELECT a.activity_id, a.activity_type, a.date_iso, a.start_time_utc, a.start_time_local, d.detail_json
            FROM activities a
            JOIN activity_details d ON d.activity_id = a.activity_id
            WHERE a.activity_id != ? AND d.detail_json IS NOT NULL AND a.date_iso <= ?
            ORDER BY COALESCE(a.start_time_utc, a.start_time_local, a.date_iso) DESC
            LIMIT 40
            """,
            (str(activity_id), target_date),
        ).fetchall()

        detail = (
            parse_activity_detail(detail_row["detail_json"], include_splits=True)
            if (detail_row and detail_row.get("detail_json"))
            else None
        )
        fit_payload: dict[str, Any] | None = None
        if detail_row and detail_row.get("fit_summary_json"):
            try:
                parsed_fit = json.loads(detail_row["fit_summary_json"])
                if isinstance(parsed_fit, dict):
                    fit_payload = parsed_fit
            except (TypeError, json.JSONDecodeError):
                fit_payload = None

        prior_summaries: list[dict[str, Any]] = []
        for prow in prior_rows:
            if _normalize_pr_sport(prow["activity_type"]) != target_sport:
                continue
            p_ts = str(prow["start_time_utc"] or prow["start_time_local"] or prow["date_iso"] or "")
            if str(prow["date_iso"] or "") == target_date and p_ts >= target_ts:
                continue
            parsed = parse_activity_detail(prow["detail_json"], include_splits=False)
            if parsed is not None:
                prior_summaries.append(parsed)
            if len(prior_summaries) >= 10:
                break

        deltas = compute_activity_detail_deltas(detail, prior_summaries)
        return {
            "activity_id": str(activity_id),
            "has_detail": bool(detail),
            "has_fit": fit_payload is not None,
            "fit_status": detail_row.get("fit_status") if detail_row else None,
            "detail_fetched_at": detail_row.get("detail_fetched_at") if detail_row else None,
            "fit_fetched_at": detail_row.get("fit_fetched_at") if detail_row else None,
            "detail": detail,
            "deltas": deltas,
            "fit": fit_payload,
        }

    @app.get("/api/activities/{activity_id}/details")
    def get_activity_details(activity_id: str) -> Response:
        conn = connect_db(db_path)
        try:
            init_db(conn)
            payload = _build_activity_details_payload(conn, activity_id)
        finally:
            conn.close()
        if payload is None:
            return JSONResponse(status_code=404, content={"detail": "Activity not found"})
        return JSONResponse(status_code=200, content=payload)

    @app.post("/api/activities/{activity_id}/fetch-fit")
    def fetch_activity_fit(activity_id: str) -> Response:
        nonlocal _last_fit_at
        aid = str(activity_id).strip()
        conn = connect_db(db_path)
        try:
            init_db(conn)
            act_row = conn.execute(
                "SELECT activity_id, activity_type FROM activities WHERE activity_id = ?",
                (aid,),
            ).fetchone()
            if act_row is None:
                return JSONResponse(status_code=404, content={"detail": "Activity not found"})
            act_type = act_row["activity_type"]
            existing_detail = get_activity_detail(conn, aid)
        finally:
            conn.close()

        api_key = settings.garmin_api_key.strip()
        if fit_runner is None and not api_key:
            return JSONResponse(
                status_code=503,
                content={"detail": "GARMIN_API_KEY is not configured"},
            )

        with _fit_lock_guard:
            act_lock = _fit_locks.setdefault(aid, threading.Lock())
        if not act_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409,
                content={"detail": "FIT download already in progress for this activity"},
            )
        try:
            now_mono = time.monotonic()
            if _last_fit_at is not None and fit_cooldown_s > 0:
                elapsed = now_mono - _last_fit_at
                if elapsed < fit_cooldown_s:
                    remaining = max(1, int(round(fit_cooldown_s - elapsed)))
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": f"Please wait {remaining}s before downloading another FIT file",
                            "retry_after_s": remaining,
                        },
                    )
            fetched_at = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            try:
                if fit_runner is not None:
                    result = fit_runner(settings, aid, act_type)
                    if isinstance(result, dict):
                        conn = connect_db(db_path)
                        try:
                            init_db(conn)
                            if isinstance(result.get("detail_raw"), dict):
                                upsert_activity_detail(conn, aid, result["detail_raw"], fetched_at)
                            fit_sum = result.get("fit_summary")
                            fit_st = str(result.get("fit_status") or ("ok" if fit_sum else "unavailable"))
                            upsert_activity_fit(
                                conn,
                                aid,
                                fit_summary=fit_sum if isinstance(fit_sum, dict) else None,
                                fit_status=fit_st,
                                parser_version=FIT_PARSER_VERSION,
                                fetched_at=fetched_at,
                            )
                            conn.commit()
                            payload = _build_activity_details_payload(conn, aid)
                        finally:
                            conn.close()
                    else:
                        return JSONResponse(status_code=502, content={"detail": "FIT runner returned invalid payload"})
                else:
                    from garmin_hub.garmin_client import GarminClientWrapper
                    from garmin_personal_api.errors import HttpError

                    token_cache = settings.data_dir / "garmin_bearer_token.json"
                    with GarminClientWrapper(api_key, token_cache_file=token_cache) as gw:
                        detail_raw: dict[str, Any] | None = None
                        if not (existing_detail and existing_detail.get("detail_json")):
                            try:
                                maybe_det = gw.get_activity(aid)
                                if isinstance(maybe_det, dict):
                                    detail_raw = maybe_det
                            except Exception:
                                detail_raw = None
                        fit_summary: dict[str, Any] | None = None
                        fit_status = "unavailable"
                        try:
                            blob = gw.download_activity(aid)
                            parsed = parse_fit_activity(blob, activity_type=act_type)
                            if parsed is not None:
                                fit_summary = parsed
                                fit_status = "ok"
                        except HttpError as exc:
                            if exc.status_code == 404:
                                fit_status = "unavailable"
                            else:
                                raise
                    conn = connect_db(db_path)
                    try:
                        init_db(conn)
                        if detail_raw is not None:
                            upsert_activity_detail(conn, aid, detail_raw, fetched_at)
                        upsert_activity_fit(
                            conn,
                            aid,
                            fit_summary=fit_summary,
                            fit_status=fit_status,
                            parser_version=FIT_PARSER_VERSION,
                            fetched_at=fetched_at,
                        )
                        conn.commit()
                        payload = _build_activity_details_payload(conn, aid)
                    finally:
                        conn.close()
            except Exception as exc:
                return JSONResponse(
                    status_code=502,
                    content={"detail": f"FIT fetch failed: {type(exc).__name__}: {exc}"[:300]},
                )
            _last_fit_at = time.monotonic()
            return JSONResponse(status_code=200, content=payload or {"activity_id": aid})
        finally:
            act_lock.release()

    @app.get("/api/briefs")
    def get_briefs(limit: int = Query(default=14, ge=1, le=50)) -> dict[str, Any]:
        conn = connect_db(db_path)
        try:
            init_db(conn)
            rows = conn.execute(
                """
                SELECT id, created_at, window_days, provider, model, input_tokens, output_tokens, cost_usd, latency_ms, summary_json
                FROM llm_runs
                WHERE status = 'ok' AND summary_json IS NOT NULL
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            conn.close()

        briefs: list[dict[str, Any]] = []
        for row in rows:
            try:
                summary = json.loads(row["summary_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            briefs.append(
                {
                    "id": row["id"],
                    "created_at": row["created_at"],
                    "window_days": row["window_days"],
                    "provider": row["provider"],
                    "model": row["model"],
                    "input_tokens": row["input_tokens"],
                    "output_tokens": row["output_tokens"],
                    "cost_usd": row["cost_usd"],
                    "latency_ms": row["latency_ms"],
                    "summary": summary,
                }
            )
        return {"count": len(briefs), "briefs": briefs}

    @app.post("/api/sync")
    def post_sync() -> JSONResponse:
        nonlocal _last_sync_at
        api_key = settings.garmin_api_key.strip()
        if not api_key:
            return JSONResponse(status_code=503, content={"detail": "GARMIN_API_KEY is not configured"})
        if not _sync_lock.acquire(blocking=False):
            return JSONResponse(status_code=409, content={"detail": "Sync already in progress"})
        try:
            now_mono = time.monotonic()
            if _last_sync_at is not None and sync_cooldown_s > 0:
                elapsed = now_mono - _last_sync_at
                if elapsed < sync_cooldown_s:
                    remaining = max(1, int(round(sync_cooldown_s - elapsed)))
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": f"Synced recently — try again in {remaining}s",
                            "retry_after_s": remaining,
                        },
                    )
            runner = sync_runner
            if runner is None:
                from garmin_hub.cli import _run_sync_cycle

                runner = _run_sync_cycle
            try:
                result = runner(settings, api_key, 2)
            except Exception as exc:
                return JSONResponse(
                    status_code=502,
                    content={"detail": f"Sync failed: {type(exc).__name__}: {exc}"[:400]},
                )
            _last_sync_at = time.monotonic()
            payload = dict(result) if isinstance(result, dict) else {}
            payload.pop("snapshot_path", None)
            payload["status"] = "ok"
            return JSONResponse(status_code=200, content=payload)
        finally:
            _sync_lock.release()

    @app.post("/api/brief")
    def post_brief(activity_id: str | None = Query(default=None)) -> JSONResponse:
        nonlocal _last_brief_at
        provider = settings.llm_provider.strip().lower()
        if provider == "none" or not settings.llm_model.strip():
            return JSONResponse(
                status_code=503,
                content={"detail": "LLM is not configured — set LLM_PROVIDER and LLM_MODEL in .env"},
            )
        if not _sync_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409,
                content={"detail": "Sync or another AI review is already running — try again in a moment"},
            )
        try:
            now_mono = time.monotonic()
            if _last_brief_at is not None and brief_cooldown_s > 0:
                elapsed = now_mono - _last_brief_at
                if elapsed < brief_cooldown_s:
                    remaining = max(1, int(round(brief_cooldown_s - elapsed)))
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": f"Please wait {remaining}s before generating another review",
                            "retry_after_s": remaining,
                        },
                    )
            target_id = activity_id.strip() if (activity_id and activity_id.strip()) else None
            runner = brief_runner
            if runner is None:
                from garmin_hub.cli import run_manual_brief_cycle

                runner = run_manual_brief_cycle
            try:
                if target_id is not None:
                    result = runner(settings, target_activity_id=target_id)
                else:
                    result = runner(settings)
            except LookupError:
                return JSONResponse(status_code=404, content={"detail": "Activity not found"})
            except Exception as exc:
                return JSONResponse(
                    status_code=502,
                    content={"detail": _format_brief_error_detail(exc)},
                )
            _last_brief_at = time.monotonic()
            payload = dict(result) if isinstance(result, dict) else {}
            payload["status"] = "ok"
            return JSONResponse(status_code=200, content=payload)
        finally:
            _sync_lock.release()

    def _format_year_review_response(
        saved: dict[str, Any],
        *,
        db_days: int,
        db_acts: int,
        llm_configured: bool,
    ) -> dict[str, Any]:
        ai_meta: dict[str, Any] | None = None
        if saved.get("ai_review") is not None:
            ai_meta = {
                "generated_at": saved.get("ai_generated_at"),
                "provider": saved.get("ai_provider"),
                "model": saved.get("ai_model"),
                "language": saved.get("ai_language"),
                "coverage_days": saved.get("ai_coverage_days"),
                "cost_usd": saved.get("ai_cost_usd"),
                "input_tokens": saved.get("ai_input_tokens"),
                "output_tokens": saved.get("ai_output_tokens"),
                "latency_ms": saved.get("ai_latency_ms"),
            }
        stale_stats = (db_days != saved["coverage_days"]) or (db_acts != saved["activity_count"])
        computed_at = saved.get("computed_at") or ""
        ai_generated_at = saved.get("ai_generated_at") or ""
        stale_ai = bool(
            saved.get("ai_review") is not None
            and (
                saved.get("ai_coverage_days") != saved["coverage_days"]
                or stale_stats
                or (computed_at > ai_generated_at)
            )
        )
        return {
            "year": saved["year"],
            "computed_at": saved["computed_at"],
            "stats": saved["stats"],
            "ai_review": saved["ai_review"],
            "ai_meta": ai_meta,
            "stale_stats": stale_stats,
            "stale_ai": stale_ai,
            "current_db_days": db_days,
            "current_activity_count": db_acts,
            "llm_configured": llm_configured,
        }

    def _is_llm_configured() -> bool:
        return settings.llm_provider.strip().lower() != "none" and bool(settings.llm_model.strip())

    @app.get("/api/year-reviews")
    def get_year_reviews() -> dict[str, Any]:
        conn = connect_db(db_path)
        try:
            init_db(conn)
            today = user_today(conn)
            years = list_available_years(conn, today=today)
            summaries: dict[str, dict[str, Any]] = {}
            for yr in years:
                db_days, db_acts = count_year_data(conn, yr)
                saved = get_year_review(conn, yr)
                if saved is None:
                    summaries[str(yr)] = {
                        "saved": False,
                        "has_ai": False,
                        "coverage_days": 0,
                        "current_db_days": db_days,
                        "current_activity_count": db_acts,
                        "needs_recalc": db_days > 0 or db_acts > 0,
                    }
                else:
                    summaries[str(yr)] = {
                        "saved": True,
                        "has_ai": saved["ai_review"] is not None,
                        "coverage_days": saved["coverage_days"],
                        "current_db_days": db_days,
                        "current_activity_count": db_acts,
                        "needs_recalc": (db_days != saved["coverage_days"]) or (db_acts != saved["activity_count"]),
                    }
        finally:
            conn.close()
        return {
            "years": years,
            "default_year": years[0] if years else None,
            "summaries": summaries,
            "llm_configured": _is_llm_configured(),
        }

    @app.get("/api/year-review")
    def get_year_review_endpoint(year: int = Query(..., ge=2000, le=2100)) -> dict[str, Any]:
        conn = connect_db(db_path)
        try:
            init_db(conn)
            today = user_today(conn)
            db_days, db_acts = count_year_data(conn, year)
            saved = get_year_review(conn, year)
            saved_version = (
                ((saved.get("stats") or {}).get("meta") or {}).get("stats_version")
                if saved is not None
                else None
            )
            needs_recompute = (
                saved is None
                or db_days != saved["coverage_days"]
                or db_acts != saved["activity_count"]
                or saved_version != YEAR_REVIEW_STATS_VERSION
            )
            if needs_recompute:
                stats = compute_year_review_stats(conn, year, today=today, hrr_loader=_attach_hrr_cached)
                now_iso = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
                cov = stats.get("coverage") or {}
                upsert_year_review_stats(
                    conn,
                    year=year,
                    coverage_days=int(cov.get("days_with_data") or 0),
                    activity_count=int(cov.get("activity_count") or 0),
                    computed_at=now_iso,
                    stats=stats,
                )
                conn.commit()
                saved = get_year_review(conn, year)
        finally:
            conn.close()
        assert saved is not None
        return _format_year_review_response(
            saved,
            db_days=db_days,
            db_acts=db_acts,
            llm_configured=_is_llm_configured(),
        )

    @app.post("/api/year-review/recalculate")
    def post_year_review_recalculate(year: int = Query(..., ge=2000, le=2100)) -> dict[str, Any]:
        conn = connect_db(db_path)
        try:
            init_db(conn)
            today = user_today(conn)
            stats = compute_year_review_stats(conn, year, today=today, hrr_loader=_attach_hrr_cached)
            now_iso = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            cov = stats.get("coverage") or {}
            upsert_year_review_stats(
                conn,
                year=year,
                coverage_days=int(cov.get("days_with_data") or 0),
                activity_count=int(cov.get("activity_count") or 0),
                computed_at=now_iso,
                stats=stats,
            )
            conn.commit()
            saved = get_year_review(conn, year)
            db_days, db_acts = count_year_data(conn, year)
        finally:
            conn.close()
        assert saved is not None
        return _format_year_review_response(
            saved,
            db_days=db_days,
            db_acts=db_acts,
            llm_configured=_is_llm_configured(),
        )

    @app.post("/api/year-review/ai")
    def post_year_review_ai(year: int = Query(..., ge=2000, le=2100)) -> JSONResponse:
        nonlocal _last_brief_at
        if not _is_llm_configured():
            return JSONResponse(
                status_code=503,
                content={"detail": "LLM is not configured — set LLM_PROVIDER and LLM_MODEL in .env"},
            )
        if not _sync_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409,
                content={"detail": "Sync or another AI review is already running — try again in a moment"},
            )
        try:
            now_mono = time.monotonic()
            if _last_brief_at is not None and brief_cooldown_s > 0:
                elapsed = now_mono - _last_brief_at
                if elapsed < brief_cooldown_s:
                    remaining = max(1, int(round(brief_cooldown_s - elapsed)))
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": f"Please wait {remaining}s before generating another review",
                            "retry_after_s": remaining,
                        },
                    )
            conn = connect_db(db_path)
            try:
                init_db(conn)
                today = user_today(conn)
                stats = compute_year_review_stats(conn, year, today=today, hrr_loader=_attach_hrr_cached)
                now_iso = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
                cov = stats.get("coverage") or {}
                upsert_year_review_stats(
                    conn,
                    year=year,
                    coverage_days=int(cov.get("days_with_data") or 0),
                    activity_count=int(cov.get("activity_count") or 0),
                    computed_at=now_iso,
                    stats=stats,
                )
                conn.commit()
                if year_ai_runner is not None:
                    year_ai_runner(conn, settings, year, stats=stats, today=today)
                else:
                    run_year_review_ai(conn, settings, year, stats=stats, today=today)
                saved = get_year_review(conn, year)
                db_days, db_acts = count_year_data(conn, year)
            except Exception as exc:
                return JSONResponse(
                    status_code=502,
                    content={"detail": _format_brief_error_detail(exc)},
                )
            finally:
                conn.close()
            _last_brief_at = time.monotonic()
            assert saved is not None
            return JSONResponse(
                status_code=200,
                content=_format_year_review_response(
                    saved,
                    db_days=db_days,
                    db_acts=db_acts,
                    llm_configured=True,
                ),
            )
        finally:
            _sync_lock.release()

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(
            content=FAVICON_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    # Mount MCP Streamable HTTP app last so explicit FastAPI routes win and POST /mcp has no 307 redirect.
    app.mount("/", mcp_app)
    return app
