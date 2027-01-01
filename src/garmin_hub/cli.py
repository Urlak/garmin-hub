"""CLI entrypoint for garmin-hub."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from garmin_hub.analytics import is_training_activity
from garmin_hub.collector import backfill, reparse_all_from_raw, sync_recent
from garmin_hub.import_export import import_garmin_export
from garmin_hub.config import Settings, load_settings, require_garmin_api_key
from garmin_hub.db import (
    backup_db,
    connect_db,
    get_sync_state,
    init_db,
    insert_service_event,
    set_sync_state,
    user_now,
)
from garmin_hub.garmin_client import GarminClientWrapper
from garmin_hub.llm import (
    LlmRunResult,
    build_analysis_context,
    build_prompts,
    compare_models,
    compute_prompt_hash,
    estimate_prompt_tokens,
    format_comparison_table,
    run_daily_brief,
)
from garmin_hub.probe import list_sdk_capabilities, run_live_probe
from garmin_hub.snapshot import build_snapshot, write_snapshot_atomic


def _db_path(settings: Settings) -> Path:
    return settings.data_dir / "garmin.sqlite"


def _snapshot_path(settings: Settings) -> Path:
    return settings.data_dir / "garmin.json"


def _token_cache_path(settings: Settings) -> Path:
    return settings.data_dir / "garmin_bearer_token.json"


def _rebuild_snapshot(conn: Any, settings: Settings) -> Path:
    snapshot = build_snapshot(
        conn,
        api_key_expires_at=settings.garmin_api_key_expires_at,
        user_height_cm=settings.user_height_cm,
        user_birth_year=settings.user_birth_year,
        user_gender=settings.user_gender,
    )
    return write_snapshot_atomic(snapshot, _snapshot_path(settings))


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _safe_error_text(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


def _run_sync_cycle(settings: Settings, api_key: str, days: int) -> dict[str, Any]:
    conn = connect_db(_db_path(settings))
    try:
        init_db(conn)
        try:
            with GarminClientWrapper(api_key, token_cache_file=_token_cache_path(settings)) as client:
                stats = sync_recent(conn, client, days=days)
        except Exception as exc:
            err_ts = _utc_now_iso()
            err_text = _safe_error_text(exc)
            set_sync_state(conn, "last_attempt_at", err_ts, err_ts)
            set_sync_state(conn, "last_error", err_text, err_ts)
            status_code = getattr(exc, "status_code", None)
            event_name = (
                "auth_error"
                if status_code in (401, 403) or "token" in err_text.lower() or "auth" in err_text.lower()
                else "sync_error"
            )
            insert_service_event(
                conn,
                ts_utc=err_ts,
                source="sync",
                level="error",
                event=event_name,
                message=err_text,
                details={"days": days},
            )
            conn.commit()
            raise

        ok_ts = _utc_now_iso()
        level = "warning" if stats.warnings else "info"
        event_name = "sync_warning" if stats.warnings else "sync_ok"
        msg = f"Synced {stats.start_date}..{stats.end_date} (daily={stats.daily_rows}, activities={stats.activity_rows})"
        if stats.warnings:
            msg += f"; warnings={len(stats.warnings)}"
        insert_service_event(
            conn,
            ts_utc=ok_ts,
            source="sync",
            level=level,
            event=event_name,
            message=msg,
            details={
                "start_date": stats.start_date,
                "end_date": stats.end_date,
                "daily_rows": stats.daily_rows,
                "activity_rows": stats.activity_rows,
                "warnings": stats.warnings,
            },
        )
        conn.commit()
        snap_path = _rebuild_snapshot(conn, settings)
        llm_brief_status = _brief_after_sync(conn, settings)
    finally:
        conn.close()
    return {
        "llm_brief_status": llm_brief_status,
        "ts_utc": ok_ts,
        "start_date": stats.start_date,
        "end_date": stats.end_date,
        "daily_rows": stats.daily_rows,
        "vo2_rows": stats.vo2_rows,
        "activity_rows": stats.activity_rows,
        "raw_rows": stats.raw_rows,
        "warnings": stats.warnings,
        "snapshot_path": str(snap_path),
    }


BRIEF_NO_SLEEP_FALLBACK_HOUR = 12
BRIEF_POST_WORKOUT_DELAY_MIN = 12


def _reviewed_activity_ids(conn: Any, *, limit: int = 100) -> set[str]:
    """Return activity_ids that already have a saved workout_review in successful llm_runs."""
    rows = conn.execute(
        """
        SELECT summary_json FROM llm_runs
        WHERE status = 'ok' AND summary_json IS NOT NULL
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    reviewed: set[str] = set()
    for row in rows:
        try:
            summary = json.loads(row["summary_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(summary, dict):
            continue
        wr = summary.get("workout_review")
        if isinstance(wr, dict) and wr.get("activity_id"):
            reviewed.add(str(wr["activity_id"]))
    return reviewed


def _maybe_run_daily_brief(
    conn: Any,
    settings: Settings,
    *,
    now: dt.datetime | None = None,
    window_days: int = 14,
    force: bool = False,
    target_activity_id: str | None = None,
) -> LlmRunResult | None:
    """Run after every sync. Brief #1 once last night's sleep lands (noon fallback without it);
    subsequent briefs run whenever a workout finishes >= 12m ago and either ended after the previous
    brief or is a training activity still missing a saved workout_review. No hard daily cap.
    When force=True, bypasses time/dedup gates."""
    provider = settings.llm_provider.strip().lower()
    if provider == "none" or not settings.llm_model.strip():
        return None
    local_now = now if now is not None else user_now(conn)
    now_utc = (
        local_now.astimezone(dt.UTC)
        if local_now.tzinfo is not None
        else local_now.replace(tzinfo=dt.UTC)
    )
    now_utc_iso = now_utc.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    today_iso = local_now.date().isoformat()
    state = get_sync_state(conn)
    briefs_today = int(state.get("llm_briefs_today") or 1) if state.get("last_llm_brief_date") == today_iso else 0
    if not force:
        if briefs_today == 0:
            row = conn.execute(
                "SELECT sleep_seconds FROM daily_metrics WHERE date_iso = ?",
                (today_iso,),
            ).fetchone()
            has_sleep = row is not None and row["sleep_seconds"] is not None and float(row["sleep_seconds"]) > 0
            if not has_sleep and local_now.hour < BRIEF_NO_SLEEP_FALLBACK_HOUR:
                return None
        else:
            last_brief_at = state.get("last_llm_brief_at", "")
            finished_after_last = conn.execute(
                """
                SELECT 1 FROM activities
                WHERE date_iso = ? AND duration_s IS NOT NULL AND start_time_utc IS NOT NULL
                  AND datetime(start_time_utc, '+' || CAST(duration_s AS INTEGER) || ' seconds') > datetime(?)
                  AND datetime(start_time_utc, '+' || CAST(duration_s AS INTEGER) || ' seconds', '+' || ? || ' minutes') <= datetime(?)
                LIMIT 1
                """,
                (today_iso, last_brief_at, BRIEF_POST_WORKOUT_DELAY_MIN, now_utc_iso),
            ).fetchone()
            should_run = finished_after_last is not None
            if not should_run:
                reviewed_ids = _reviewed_activity_ids(conn)
                ready_today = conn.execute(
                    """
                    SELECT activity_id, activity_type, training_load, elevation_gain_m, max_hr
                    FROM activities
                    WHERE date_iso = ? AND duration_s IS NOT NULL AND start_time_utc IS NOT NULL
                      AND datetime(start_time_utc, '+' || CAST(duration_s AS INTEGER) || ' seconds', '+' || ? || ' minutes') <= datetime(?)
                    """,
                    (today_iso, BRIEF_POST_WORKOUT_DELAY_MIN, now_utc_iso),
                ).fetchall()
                should_run = any(
                    is_training_activity(dict(row)) and str(row["activity_id"]) not in reviewed_ids
                    for row in ready_today
                )
            if not should_run:
                return None
    _run_id, result = run_daily_brief(
        conn,
        provider=provider,
        model=settings.llm_model,
        window_days=window_days,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        language=settings.llm_language,
        today=local_now.date(),
        user_gender=settings.user_gender,
        user_birth_year=settings.user_birth_year,
        user_height_cm=settings.user_height_cm,
        target_activity_id=target_activity_id,
    )
    if result.status == "ok":
        updated_at = _utc_now_iso()
        set_sync_state(conn, "last_llm_brief_date", today_iso, updated_at)
        set_sync_state(conn, "llm_briefs_today", str(briefs_today + 1), updated_at)
        set_sync_state(conn, "last_llm_brief_at", updated_at, updated_at)
        conn.commit()
    return result


def _brief_after_sync(conn: Any, settings: Settings, *, force: bool = False) -> str | None:
    """Post-sync brief hook shared by background and manual sync; never fails the sync."""
    try:
        llm_result = _maybe_run_daily_brief(conn, settings, force=force)
        if llm_result is None:
            return None
        if llm_result.status == "ok":
            insert_service_event(
                conn,
                ts_utc=_utc_now_iso(),
                source="llm",
                level="info",
                event="llm_ok",
                message=f"Daily brief generated ({llm_result.provider}:{llm_result.model})",
                details={
                    "provider": llm_result.provider,
                    "model": llm_result.model,
                    "cost_usd": llm_result.cost_usd,
                    "latency_ms": llm_result.latency_ms,
                },
            )
            conn.commit()
            _rebuild_snapshot(conn, settings)
        else:
            err_msg = str(llm_result.error_text or "LLM brief failed")[:500]
            insert_service_event(
                conn,
                ts_utc=_utc_now_iso(),
                source="llm",
                level="error",
                event="llm_error",
                message=err_msg,
                details={"provider": llm_result.provider, "model": llm_result.model},
            )
            conn.commit()
            print(
                f"[{_utc_now_iso()}] llm error ({llm_result.provider}:{llm_result.model}): {err_msg}",
                file=sys.stderr,
                flush=True,
            )
        return llm_result.status
    except Exception as exc:  # noqa: BLE001 — never fail sync cycle on LLM error
        print(f"[{_utc_now_iso()}] llm error: {_safe_error_text(exc)}", file=sys.stderr, flush=True)
        return "error"


def run_manual_brief_cycle(
    settings: Settings,
    *,
    window_days: int = 14,
    target_activity_id: str | None = None,
) -> dict[str, Any]:
    """Force-generate an LLM brief (optionally targeting a specific activity_id) and rebuild garmin.json."""
    conn = connect_db(_db_path(settings))
    try:
        init_db(conn)
        llm_result = _maybe_run_daily_brief(
            conn,
            settings,
            window_days=window_days,
            force=True,
            target_activity_id=target_activity_id,
        )
        if llm_result is None:
            return {"status": "disabled", "llm_brief_status": None}
        if llm_result.status == "ok":
            insert_service_event(
                conn,
                ts_utc=_utc_now_iso(),
                source="llm",
                level="info",
                event="llm_ok",
                message=f"Daily brief generated ({llm_result.provider}:{llm_result.model})",
                details={
                    "provider": llm_result.provider,
                    "model": llm_result.model,
                    "cost_usd": llm_result.cost_usd,
                    "latency_ms": llm_result.latency_ms,
                },
            )
            conn.commit()
            _rebuild_snapshot(conn, settings)
            return {
                "llm_brief_status": "ok",
                "model": llm_result.model,
                "cost_usd": llm_result.cost_usd,
                "latency_ms": llm_result.latency_ms,
            }
        err_msg = str(llm_result.error_text or "LLM brief failed")[:500]
        insert_service_event(
            conn,
            ts_utc=_utc_now_iso(),
            source="llm",
            level="error",
            event="llm_error",
            message=err_msg,
            details={"provider": llm_result.provider, "model": llm_result.model},
        )
        conn.commit()
        raise RuntimeError(err_msg)
    finally:
        conn.close()


def _run_backfill(settings: Settings, api_key: str, days: int) -> dict[str, Any]:
    conn = connect_db(_db_path(settings))
    try:
        init_db(conn)
        with GarminClientWrapper(api_key, token_cache_file=_token_cache_path(settings)) as client:
            chunks = backfill(conn, client, days=days)
        snap_path = _rebuild_snapshot(conn, settings)
    finally:
        conn.close()
    return {
        "chunks": len(chunks),
        "daily_rows": sum(c.daily_rows for c in chunks),
        "vo2_rows": sum(c.vo2_rows for c in chunks),
        "activity_rows": sum(c.activity_rows for c in chunks),
        "warnings": [w for c in chunks for w in c.warnings],
        "snapshot_path": str(snap_path),
    }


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

    snapshot_parser = subparsers.add_parser(
        "snapshot",
        help="Rebuild atomic garmin.json offline from existing SQLite archive",
    )
    snapshot_parser.add_argument(
        "--reparse",
        action="store_true",
        help="Re-normalize daily, sleep, and HRV fields from raw_snapshots offline before rebuilding snapshot",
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

    import_parser = subparsers.add_parser(
        "import-export",
        help="Idempotently import historical JSON summaries from a Garmin GDPR export without overwriting existing API data",
    )
    import_parser.add_argument(
        "--dir",
        type=Path,
        required=True,
        help="Path to the Garmin export root folder (containing DI_CONNECT/)",
    )
    import_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and count records without modifying SQLite or rebuilding garmin.json",
    )

    serve_parser = subparsers.add_parser(
        "serve",
        help="Run dashboard + API + /mcp with built-in periodic sync and LLM brief (first run backfills 30 days)",
    )
    serve_parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    serve_parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")

    analyze_parser = subparsers.add_parser(
        "analyze",
        help="Generate a structured daily LLM brief from compact SQLite metrics",
    )
    analyze_parser.add_argument("--window-days", type=int, default=14, help="Lookback window days (default: 14)")
    analyze_parser.add_argument("--provider", default=None, help="Override LLM_PROVIDER")
    analyze_parser.add_argument("--model", default=None, help="Override LLM_MODEL")
    analyze_parser.add_argument("--base-url", default=None, help="Override LLM_BASE_URL")
    analyze_parser.add_argument("--language", default=None, help="Output language override (default: LLM_LANGUAGE)")
    analyze_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print compact PII-free context and estimated prompt tokens offline without calling any API",
    )

    compare_parser = subparsers.add_parser(
        "compare-llm",
        help="Benchmark multiple LLM models on the identical compact prompt",
    )
    compare_parser.add_argument(
        "--models",
        required=True,
        help="Comma-separated list of specs (e.g. 'openrouter:deepseek/deepseek-chat,openrouter:openai/gpt-4.1-mini')",
    )
    compare_parser.add_argument("--window-days", type=int, default=14, help="Lookback window days (default: 14)")
    compare_parser.add_argument("--language", default=None, help="Output language override (default: LLM_LANGUAGE)")
    compare_parser.add_argument("--save", action="store_true", help="Persist benchmark rows into llm_runs")
    compare_parser.add_argument("--json", action="store_true", dest="as_json", help="Print results as JSON")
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
            print(json.dumps(_run_backfill(settings, api_key, days=args.days), indent=2))
            return 0

        if args.command == "snapshot":
            conn = connect_db(_db_path(settings))
            try:
                init_db(conn)
                reparsed = reparse_all_from_raw(conn) if args.reparse else None
                snap_path = _rebuild_snapshot(conn, settings)
            finally:
                conn.close()
            out: dict[str, Any] = {"snapshot_path": str(snap_path)}
            if reparsed is not None:
                out["reparsed"] = reparsed
            print(json.dumps(out, indent=2))
            return 0

        if args.command == "backup":
            out_path = backup_db(_db_path(settings), args.dest)
            print(json.dumps({"backup_path": str(out_path)}, indent=2))
            return 0

        if args.command == "import-export":
            conn = connect_db(_db_path(settings))
            try:
                init_db(conn)
                summary = import_garmin_export(conn, args.dir, dry_run=args.dry_run)
                if not args.dry_run:
                    snap_path = _rebuild_snapshot(conn, settings)
                    summary["snapshot_path"] = str(snap_path)
            finally:
                conn.close()
            print(json.dumps(summary, indent=2))
            return 0

        if args.command == "serve":
            import uvicorn

            from garmin_hub.web import create_app

            uvicorn.run(create_app(settings, background_sync=True), host=args.host, port=args.port)
            return 0

        if args.command == "analyze":
            language = args.language or settings.llm_language
            conn = connect_db(_db_path(settings))
            try:
                init_db(conn)
                if args.dry_run:
                    context = build_analysis_context(
                        conn,
                        window_days=args.window_days,
                        user_gender=settings.user_gender,
                        user_birth_year=settings.user_birth_year,
                        user_height_cm=settings.user_height_cm,
                    )
                    system_prompt, user_prompt = build_prompts(context, language=language)
                    print(
                        json.dumps(
                            {
                                "as_of_date": context["as_of_date"],
                                "window_days": context["window_days"],
                                "language": language,
                                "estimated_prompt_tokens": estimate_prompt_tokens(system_prompt, user_prompt),
                                "prompt_hash": compute_prompt_hash(system_prompt, user_prompt),
                                "context": context,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return 0

                provider = (args.provider or settings.llm_provider).strip().lower()
                model = (args.model or settings.llm_model).strip()
                if provider == "none" or not provider:
                    raise ValueError("LLM_PROVIDER is 'none'. Set LLM_PROVIDER in .env or pass --provider.")
                base_url = (args.base_url if args.base_url is not None else settings.llm_base_url).strip()
                run_id, result = run_daily_brief(
                    conn,
                    provider=provider,
                    model=model,
                    window_days=args.window_days,
                    api_key=settings.llm_api_key,
                    base_url=base_url,
                    language=language,
                    user_gender=settings.user_gender,
                    user_birth_year=settings.user_birth_year,
                    user_height_cm=settings.user_height_cm,
                )
                snap_path = str(_rebuild_snapshot(conn, settings)) if result.status == "ok" else None
            finally:
                conn.close()
            print(
                json.dumps(
                    {
                        "run_id": run_id,
                        "provider": result.provider,
                        "model": result.model,
                        "status": result.status,
                        "input_tokens": result.input_tokens,
                        "output_tokens": result.output_tokens,
                        "cost_usd": result.cost_usd,
                        "latency_ms": result.latency_ms,
                        "prompt_hash": result.prompt_hash,
                        "summary": result.summary,
                        "error_text": result.error_text,
                        "snapshot_path": snap_path,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0 if result.status == "ok" else 1

        if args.command == "compare-llm":
            specs = [part.strip() for part in args.models.split(",") if part.strip()]
            if not specs:
                raise ValueError("Pass at least one model in --models.")
            language = args.language or settings.llm_language
            default_provider = settings.llm_provider if settings.llm_provider != "none" else "openrouter"
            conn = connect_db(_db_path(settings))
            try:
                init_db(conn)
                results = compare_models(
                    conn,
                    specs=specs,
                    window_days=args.window_days,
                    language=language,
                    default_provider=default_provider,
                    api_key=settings.llm_api_key,
                    base_url=settings.llm_base_url,
                    save=args.save,
                )
                if args.save and any(r.status == "ok" for r in results):
                    _rebuild_snapshot(conn, settings)
            finally:
                conn.close()
            if args.as_json:
                print(
                    json.dumps(
                        [
                            {
                                "provider": r.provider,
                                "model": r.model,
                                "status": r.status,
                                "input_tokens": r.input_tokens,
                                "output_tokens": r.output_tokens,
                                "cost_usd": r.cost_usd,
                                "latency_ms": r.latency_ms,
                                "prompt_hash": r.prompt_hash,
                                "summary": r.summary,
                                "error_text": r.error_text,
                            }
                            for r in results
                        ],
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(format_comparison_table(results))
            return 0 if any(r.status == "ok" for r in results) else 1
    except Exception as exc:  # noqa: BLE001 — fail fast with actionable CLI message
        print(f"error: {exc}", file=sys.stderr)
        return 1

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
