"""CLI entrypoint for garmin-hub."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from garmin_hub.collector import backfill, sync_recent
from garmin_hub.config import Settings, load_settings, require_garmin_api_key
from garmin_hub.db import backup_db, connect_db, init_db
from garmin_hub.garmin_client import GarminClientWrapper
from garmin_hub.probe import list_sdk_capabilities, run_live_probe
from garmin_hub.snapshot import build_snapshot, write_snapshot_atomic


def _db_path(settings: Settings) -> Path:
    return settings.data_dir / "garmin.sqlite"


def _snapshot_path(settings: Settings) -> Path:
    return settings.data_dir / "garmin.json"


def _token_cache_path(settings: Settings) -> Path:
    return settings.data_dir / "garmin_bearer_token.json"


def _rebuild_snapshot(conn: Any, settings: Settings) -> Path:
    snapshot = build_snapshot(conn, api_key_expires_at=settings.garmin_api_key_expires_at)
    return write_snapshot_atomic(snapshot, _snapshot_path(settings))


def _run_sync_cycle(settings: Settings, api_key: str, days: int) -> dict[str, Any]:
    conn = connect_db(_db_path(settings))
    try:
        init_db(conn)
        with GarminClientWrapper(api_key, token_cache_file=_token_cache_path(settings)) as client:
            stats = sync_recent(conn, client, days=days)
        snap_path = _rebuild_snapshot(conn, settings)
    finally:
        conn.close()
    return {
        "start_date": stats.start_date,
        "end_date": stats.end_date,
        "daily_rows": stats.daily_rows,
        "vo2_rows": stats.vo2_rows,
        "activity_rows": stats.activity_rows,
        "raw_rows": stats.raw_rows,
        "warnings": stats.warnings,
        "snapshot_path": str(snap_path),
    }


def _run_worker(settings: Settings, *, interval_minutes: int, days: int, once: bool) -> int:
    if interval_minutes <= 0:
        raise ValueError(f"interval_minutes must be > 0, got {interval_minutes}")
    api_key = require_garmin_api_key(settings)
    stop_event = threading.Event()

    def _handle_stop(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    while not stop_event.is_set():
        try:
            summary = _run_sync_cycle(settings, api_key, days=days)
            print(json.dumps(summary), flush=True)
        except Exception as exc:  # noqa: BLE001 — keep worker alive on transient failures
            print(f"worker sync error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            if once:
                return 1
        if once:
            return 0
        stop_event.wait(timeout=interval_minutes * 60)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="garmin-hub",
        description="Self-hosted Garmin Connect Personal API hub",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    probe_parser = subparsers.add_parser(
        "probe",
        help="Inspect installed SDK capabilities or run a PII-free live API structure probe",
    )
    probe_parser.add_argument(
        "--list-methods",
        action="store_true",
        help="List installed garmin-connect-personal-api-python and mcp APIs offline",
    )
    probe_parser.add_argument(
        "--days",
        type=int,
        default=2,
        help="Number of recent days to probe in live mode (default: 2)",
    )

    sync_parser = subparsers.add_parser(
        "sync",
        help="Sync rolling recent days into SQLite and rebuild atomic garmin.json",
    )
    sync_parser.add_argument(
        "--days",
        type=int,
        default=4,
        help="Number of recent days including today (default: 4)",
    )

    backfill_parser = subparsers.add_parser(
        "backfill",
        help="Backfill history in <= 28-day chunks and rebuild atomic garmin.json",
    )
    backfill_parser.add_argument(
        "--days",
        type=int,
        required=True,
        help="Total historical days to backfill",
    )

    subparsers.add_parser(
        "snapshot",
        help="Rebuild atomic garmin.json offline from existing SQLite archive",
    )

    backup_parser = subparsers.add_parser(
        "backup",
        help="Create a consistent atomic SQLite backup",
    )
    backup_parser.add_argument(
        "--dest",
        type=Path,
        required=True,
        help="Destination backup file path",
    )

    serve_parser = subparsers.add_parser(
        "serve",
        help="Run FastAPI server with /health, /garmin.json, /api/trends, and Bearer-protected /mcp",
    )
    serve_parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    serve_parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")

    worker_parser = subparsers.add_parser(
        "worker",
        help="Run periodic sync + atomic snapshot loop with clean SIGTERM/SIGINT exit",
    )
    worker_parser.add_argument(
        "--interval-minutes",
        type=int,
        default=None,
        help="Sync interval in minutes (defaults to SYNC_INTERVAL_MINUTES from env)",
    )
    worker_parser.add_argument(
        "--days",
        type=int,
        default=4,
        help="Rolling window days per sync cycle (default: 4)",
    )
    worker_parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single sync cycle and exit",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "probe":
            if args.list_methods:
                print(json.dumps(list_sdk_capabilities(), indent=2, sort_keys=True))
                return 0
            settings = load_settings()
            api_key = require_garmin_api_key(settings)
            report = run_live_probe(api_key=api_key, days=args.days)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0

        settings = load_settings()

        if args.command == "sync":
            api_key = require_garmin_api_key(settings)
            print(json.dumps(_run_sync_cycle(settings, api_key, days=args.days), indent=2))
            return 0

        if args.command == "backfill":
            api_key = require_garmin_api_key(settings)
            conn = connect_db(_db_path(settings))
            try:
                init_db(conn)
                with GarminClientWrapper(api_key, token_cache_file=_token_cache_path(settings)) as client:
                    chunks = backfill(conn, client, days=args.days)
                snap_path = _rebuild_snapshot(conn, settings)
            finally:
                conn.close()
            print(
                json.dumps(
                    {
                        "chunks": len(chunks),
                        "daily_rows": sum(c.daily_rows for c in chunks),
                        "vo2_rows": sum(c.vo2_rows for c in chunks),
                        "activity_rows": sum(c.activity_rows for c in chunks),
                        "warnings": [w for c in chunks for w in c.warnings],
                        "snapshot_path": str(snap_path),
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "snapshot":
            conn = connect_db(_db_path(settings))
            try:
                init_db(conn)
                snap_path = _rebuild_snapshot(conn, settings)
            finally:
                conn.close()
            print(json.dumps({"snapshot_path": str(snap_path)}, indent=2))
            return 0

        if args.command == "backup":
            out_path = backup_db(_db_path(settings), args.dest)
            print(json.dumps({"backup_path": str(out_path)}, indent=2))
            return 0

        if args.command == "serve":
            import uvicorn

            from garmin_hub.web import create_app

            uvicorn.run(create_app(settings), host=args.host, port=args.port)
            return 0

        if args.command == "worker":
            interval = (
                args.interval_minutes if args.interval_minutes is not None else settings.sync_interval_minutes
            )
            return _run_worker(settings, interval_minutes=interval, days=args.days, once=args.once)
    except Exception as exc:  # noqa: BLE001 — fail fast with actionable CLI message
        print(f"error: {exc}", file=sys.stderr)
        return 1

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
