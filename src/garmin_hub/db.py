"""SQLite WAL archive for raw Garmin payloads, normalized metrics, and run metadata."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

USER_TZ_OFFSET_KEY = "user_tz_offset_minutes"
SERVICE_EVENTS_MAX_ROWS = 500

DAILY_METRIC_COLUMNS = (
    "steps",
    "step_goal",
    "distance_m",
    "active_kcal",
    "resting_hr",
    "min_hr",
    "max_hr",
    "body_battery_high",
    "body_battery_low",
    "body_battery_latest",
    "body_battery_charged",
    "body_battery_drained",
    "stress_avg",
    "sleep_seconds",
    "deep_sleep_seconds",
    "light_sleep_seconds",
    "rem_sleep_seconds",
    "awake_sleep_seconds",
    "sleep_score",
    "sleep_start_ts",
    "sleep_end_ts",
    "hrv_last_night",
    "hrv_weekly_avg",
    "hrv_status",
    "spo2_avg",
    "floors_ascended",
    "floors_descended",
    "floors_goal",
    "intensity_moderate_min",
    "intensity_vigorous_min",
    "intensity_goal_min",
    "weight_kg",
    "respiration_avg",
    "spo2_min",
    "stress_rest_pct",
    "stress_high_pct",
    "sleep_need_min",
    "next_sleep_need_min",
    "sleep_avg_hr",
    "sleep_avg_stress",
    "sleep_awake_count",
    "sleep_nap_seconds",
    "breathing_disruption",
    "hrv_baseline_low",
    "hrv_baseline_upper",
    "hrv_5min_high",
    "total_kcal",
    "resting_kcal",
    "wear_hours",
    "sleep_need_factors_json",
    "sleep_score_qualifiers_json",
    "bb_events_json",
    "hr_dip_pct",
    "hr_nadir_ts",
    "hr_nadir_offset_pct",
)

DAILY_METRIC_MIGRATIONS = (
    ("floors_ascended", "REAL"),
    ("floors_descended", "REAL"),
    ("floors_goal", "INTEGER"),
    ("intensity_moderate_min", "INTEGER"),
    ("intensity_vigorous_min", "INTEGER"),
    ("intensity_goal_min", "INTEGER"),
    ("weight_kg", "REAL"),
    ("respiration_avg", "REAL"),
    ("spo2_min", "INTEGER"),
    ("stress_rest_pct", "REAL"),
    ("stress_high_pct", "REAL"),
    ("sleep_need_min", "INTEGER"),
    ("next_sleep_need_min", "INTEGER"),
    ("sleep_avg_hr", "REAL"),
    ("sleep_avg_stress", "REAL"),
    ("sleep_awake_count", "INTEGER"),
    ("sleep_nap_seconds", "INTEGER"),
    ("breathing_disruption", "TEXT"),
    ("hrv_baseline_low", "REAL"),
    ("hrv_baseline_upper", "REAL"),
    ("hrv_5min_high", "REAL"),
    ("total_kcal", "REAL"),
    ("resting_kcal", "REAL"),
    ("wear_hours", "REAL"),
    ("sleep_need_factors_json", "TEXT"),
    ("sleep_score_qualifiers_json", "TEXT"),
    ("bb_events_json", "TEXT"),
    ("hr_dip_pct", "REAL"),
    ("hr_nadir_ts", "INTEGER"),
    ("hr_nadir_offset_pct", "REAL"),
)

VO2_MAX_COLUMNS = (
    "vo2_max_running",
    "vo2_max_cycling",
    "vo2_max_generic",
    "fitness_age",
    "achievable_fitness_age",
)

ACTIVITY_COLUMNS = (
    "start_time_utc",
    "start_time_local",
    "date_iso",
    "activity_type",
    "name",
    "duration_s",
    "distance_m",
    "avg_hr",
    "max_hr",
    "calories",
    "elevation_gain_m",
    "vo2_max",
    "training_load",
    "aerobic_te",
    "anaerobic_te",
    "diff_body_battery",
    "raw_json",
)

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS raw_snapshots (
    endpoint TEXT NOT NULL,
    date_iso TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (endpoint, date_iso)
);

CREATE TABLE IF NOT EXISTS daily_metrics (
    date_iso TEXT PRIMARY KEY,
    steps INTEGER,
    step_goal INTEGER,
    distance_m REAL,
    active_kcal REAL,
    resting_hr INTEGER,
    min_hr INTEGER,
    max_hr INTEGER,
    body_battery_high INTEGER,
    body_battery_low INTEGER,
    body_battery_latest INTEGER,
    body_battery_charged INTEGER,
    body_battery_drained INTEGER,
    stress_avg INTEGER,
    sleep_seconds INTEGER,
    deep_sleep_seconds INTEGER,
    light_sleep_seconds INTEGER,
    rem_sleep_seconds INTEGER,
    awake_sleep_seconds INTEGER,
    sleep_score INTEGER,
    sleep_start_ts INTEGER,
    sleep_end_ts INTEGER,
    hrv_last_night REAL,
    hrv_weekly_avg REAL,
    hrv_status TEXT,
    spo2_avg REAL,
    floors_ascended REAL,
    floors_descended REAL,
    floors_goal INTEGER,
    intensity_moderate_min INTEGER,
    intensity_vigorous_min INTEGER,
    intensity_goal_min INTEGER,
    weight_kg REAL,
    respiration_avg REAL,
    spo2_min INTEGER,
    stress_rest_pct REAL,
    stress_high_pct REAL,
    sleep_need_min INTEGER,
    next_sleep_need_min INTEGER,
    sleep_avg_hr REAL,
    sleep_avg_stress REAL,
    sleep_awake_count INTEGER,
    sleep_nap_seconds INTEGER,
    breathing_disruption TEXT,
    hrv_baseline_low REAL,
    hrv_baseline_upper REAL,
    hrv_5min_high REAL,
    total_kcal REAL,
    resting_kcal REAL,
    wear_hours REAL,
    sleep_need_factors_json TEXT,
    sleep_score_qualifiers_json TEXT,
    bb_events_json TEXT,
    hr_dip_pct REAL,
    hr_nadir_ts INTEGER,
    hr_nadir_offset_pct REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vo2_max_records (
    date_iso TEXT PRIMARY KEY,
    vo2_max_running REAL,
    vo2_max_cycling REAL,
    vo2_max_generic REAL,
    fitness_age REAL,
    achievable_fitness_age REAL,
    source_endpoint TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activities (
    activity_id TEXT PRIMARY KEY,
    start_time_utc TEXT,
    start_time_local TEXT,
    date_iso TEXT,
    activity_type TEXT,
    name TEXT,
    duration_s REAL,
    distance_m REAL,
    avg_hr REAL,
    max_hr REAL,
    calories REAL,
    elevation_gain_m REAL,
    vo2_max REAL,
    training_load REAL,
    aerobic_te REAL,
    anaerobic_te REAL,
    diff_body_battery REAL,
    raw_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    window_days INTEGER NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_hash TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL,
    latency_ms INTEGER,
    summary_json TEXT,
    status TEXT NOT NULL,
    error_text TEXT
);

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS service_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    source TEXT NOT NULL,
    level TEXT NOT NULL,
    event TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_activities_date_iso ON activities (date_iso DESC);

CREATE INDEX IF NOT EXISTS idx_llm_runs_status_id ON llm_runs (status, id DESC);

CREATE INDEX IF NOT EXISTS idx_service_events_ts ON service_events (id DESC);

CREATE TABLE IF NOT EXISTS year_reviews (
    year INTEGER PRIMARY KEY,
    coverage_days INTEGER NOT NULL,
    activity_count INTEGER NOT NULL,
    computed_at TEXT NOT NULL,
    stats_json TEXT NOT NULL,
    ai_review_json TEXT,
    ai_generated_at TEXT,
    ai_provider TEXT,
    ai_model TEXT,
    ai_language TEXT,
    ai_coverage_days INTEGER,
    ai_cost_usd REAL,
    ai_input_tokens INTEGER,
    ai_output_tokens INTEGER,
    ai_latency_ms INTEGER
);

CREATE TABLE IF NOT EXISTS activity_details (
    activity_id TEXT PRIMARY KEY,
    detail_json TEXT,
    detail_fetched_at TEXT,
    fit_summary_json TEXT,
    fit_status TEXT,
    fit_parser_version INTEGER,
    fit_fetched_at TEXT
);
"""


def connect_db(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open SQLite connection with row factory, foreign keys, and busy timeout."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    if not read_only:
        conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create all schema tables and apply idempotent column migrations."""
    conn.executescript(SCHEMA_DDL)
    existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(daily_metrics)").fetchall()}
    for col_name, col_type in DAILY_METRIC_MIGRATIONS:
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE daily_metrics ADD COLUMN {col_name} {col_type}")
    conn.commit()


def upsert_raw_snapshot(
    conn: sqlite3.Connection,
    endpoint: str,
    date_iso: str,
    payload: Any,
    fetched_at: str,
) -> None:
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    conn.execute(
        """
        INSERT INTO raw_snapshots (endpoint, date_iso, fetched_at, payload_json)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(endpoint, date_iso) DO UPDATE SET
            fetched_at = excluded.fetched_at,
            payload_json = excluded.payload_json
        """,
        (endpoint, date_iso, fetched_at, payload_json),
    )


def upsert_daily_metric(
    conn: sqlite3.Connection,
    date_iso: str,
    fields: Mapping[str, Any],
    updated_at: str,
) -> None:
    """Merge partial daily metrics using COALESCE so non-null values from other endpoints stay intact."""
    columns = ("date_iso", *DAILY_METRIC_COLUMNS, "updated_at")
    values = [date_iso, *(fields.get(col) for col in DAILY_METRIC_COLUMNS), updated_at]
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{col} = COALESCE(excluded.{col}, daily_metrics.{col})" for col in DAILY_METRIC_COLUMNS)
    conn.execute(
        f"""
        INSERT INTO daily_metrics ({", ".join(columns)})
        VALUES ({placeholders})
        ON CONFLICT(date_iso) DO UPDATE SET
            {updates},
            updated_at = excluded.updated_at
        """,
        values,
    )


def upsert_daily_metric_backfill(
    conn: sqlite3.Connection,
    date_iso: str,
    fields: Mapping[str, Any],
    updated_at: str,
) -> None:
    """Backfill daily metrics with existing-wins COALESCE so Personal API values are never overwritten."""
    columns = ("date_iso", *DAILY_METRIC_COLUMNS, "updated_at")
    values = [date_iso, *(fields.get(col) for col in DAILY_METRIC_COLUMNS), updated_at]
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{col} = COALESCE(daily_metrics.{col}, excluded.{col})" for col in DAILY_METRIC_COLUMNS)
    conn.execute(
        f"""
        INSERT INTO daily_metrics ({", ".join(columns)})
        VALUES ({placeholders})
        ON CONFLICT(date_iso) DO UPDATE SET
            {updates}
        """,
        values,
    )


def upsert_vo2_max(
    conn: sqlite3.Connection,
    date_iso: str,
    fields: Mapping[str, Any],
    source_endpoint: str,
    updated_at: str,
) -> None:
    """Merge sparse VO2 max and fitness age readings without wiping previously saved values."""
    columns = ("date_iso", *VO2_MAX_COLUMNS, "source_endpoint", "updated_at")
    values = [date_iso, *(fields.get(col) for col in VO2_MAX_COLUMNS), source_endpoint, updated_at]
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{col} = COALESCE(excluded.{col}, vo2_max_records.{col})" for col in VO2_MAX_COLUMNS)
    conn.execute(
        f"""
        INSERT INTO vo2_max_records ({", ".join(columns)})
        VALUES ({placeholders})
        ON CONFLICT(date_iso) DO UPDATE SET
            {updates},
            source_endpoint = CASE
                WHEN excluded.vo2_max_running IS NOT NULL
                  OR excluded.vo2_max_cycling IS NOT NULL
                  OR excluded.vo2_max_generic IS NOT NULL
                THEN excluded.source_endpoint
                ELSE vo2_max_records.source_endpoint
            END,
            updated_at = excluded.updated_at
        """,
        values,
    )


def upsert_vo2_max_backfill(
    conn: sqlite3.Connection,
    date_iso: str,
    fields: Mapping[str, Any],
    source_endpoint: str,
    updated_at: str,
) -> None:
    """Backfill VO2 max / fitness age with existing-wins COALESCE so API values stay intact."""
    columns = ("date_iso", *VO2_MAX_COLUMNS, "source_endpoint", "updated_at")
    values = [date_iso, *(fields.get(col) for col in VO2_MAX_COLUMNS), source_endpoint, updated_at]
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{col} = COALESCE(vo2_max_records.{col}, excluded.{col})" for col in VO2_MAX_COLUMNS)
    conn.execute(
        f"""
        INSERT INTO vo2_max_records ({", ".join(columns)})
        VALUES ({placeholders})
        ON CONFLICT(date_iso) DO UPDATE SET
            {updates}
        """,
        values,
    )


def upsert_activity(
    conn: sqlite3.Connection,
    record: Mapping[str, Any],
    updated_at: str,
) -> None:
    activity_id = str(record["activity_id"])
    columns = ("activity_id", *ACTIVITY_COLUMNS, "updated_at")
    values = [activity_id, *(record.get(col) for col in ACTIVITY_COLUMNS), updated_at]
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{col} = excluded.{col}" for col in ACTIVITY_COLUMNS)
    conn.execute(
        f"""
        INSERT INTO activities ({", ".join(columns)})
        VALUES ({placeholders})
        ON CONFLICT(activity_id) DO UPDATE SET
            {updates},
            updated_at = excluded.updated_at
        """,
        values,
    )


def insert_activity_if_missing(
    conn: sqlite3.Connection,
    record: Mapping[str, Any],
    updated_at: str,
) -> bool:
    """Insert an activity only when activity_id is absent; return True if inserted."""
    activity_id = str(record["activity_id"])
    columns = ("activity_id", *ACTIVITY_COLUMNS, "updated_at")
    values = [activity_id, *(record.get(col) for col in ACTIVITY_COLUMNS), updated_at]
    placeholders = ", ".join("?" for _ in columns)
    cursor = conn.execute(
        f"""
        INSERT OR IGNORE INTO activities ({", ".join(columns)})
        VALUES ({placeholders})
        """,
        values,
    )
    return cursor.rowcount > 0


def insert_llm_run(
    conn: sqlite3.Connection,
    *,
    created_at: str,
    window_days: int,
    provider: str,
    model: str,
    prompt_hash: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
    cost_usd: float | None,
    latency_ms: int | None,
    summary_json: str | None,
    status: str,
    error_text: str | None,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO llm_runs (
            created_at, window_days, provider, model, prompt_hash,
            input_tokens, output_tokens, cost_usd, latency_ms,
            summary_json, status, error_text
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            created_at,
            window_days,
            provider,
            model,
            prompt_hash,
            input_tokens,
            output_tokens,
            cost_usd,
            latency_ms,
            summary_json,
            status,
            error_text,
        ),
    )
    return int(cursor.lastrowid)


def set_sync_state(conn: sqlite3.Connection, key: str, value: str, updated_at: str) -> None:
    conn.execute(
        """
        INSERT INTO sync_state (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at
        """,
        (key, value, updated_at),
    )


def get_sync_state(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM sync_state").fetchall()
    return {str(row["key"]): str(row["value"]) for row in rows}


def get_user_tz_offset_minutes(conn: sqlite3.Connection) -> int | None:
    """Return validated user UTC offset in minutes saved in sync_state, or None."""
    row = conn.execute(
        "SELECT value FROM sync_state WHERE key = ?",
        (USER_TZ_OFFSET_KEY,),
    ).fetchone()
    if row is None:
        return None
    try:
        offset = int(str(row["value"]).strip())
    except (TypeError, ValueError):
        return None
    if not (-720 <= offset <= 840) or offset % 15 != 0:
        return None
    return offset


def user_now(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> dt.datetime:
    """Return current datetime in the user's auto-detected Garmin timezone (or host local fallback)."""
    offset = get_user_tz_offset_minutes(conn)
    if now is not None:
        if now.tzinfo is not None and offset is not None:
            return now.astimezone(dt.timezone(dt.timedelta(minutes=offset)))
        return now
    if offset is not None:
        return dt.datetime.now(dt.timezone(dt.timedelta(minutes=offset)))
    return dt.datetime.now().astimezone()


def user_today(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> dt.date:
    """Return current calendar date in the user's auto-detected Garmin timezone."""
    return user_now(conn, now=now).date()


def insert_service_event(
    conn: sqlite3.Connection,
    *,
    ts_utc: str,
    source: str,
    level: str,
    event: str,
    message: str,
    details: Mapping[str, Any] | None = None,
    max_rows: int = SERVICE_EVENTS_MAX_ROWS,
) -> int:
    """Append a bounded operational event log row and prune older entries beyond max_rows."""
    safe_message = str(message)[:500]
    details_json = json.dumps(dict(details), ensure_ascii=False, separators=(",", ":")) if details is not None else None
    cursor = conn.execute(
        """
        INSERT INTO service_events (ts_utc, source, level, event, message, details_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ts_utc, source, level, event, safe_message, details_json),
    )
    if max_rows > 0:
        conn.execute(
            """
            DELETE FROM service_events
            WHERE id < (SELECT id FROM service_events ORDER BY id DESC LIMIT 1 OFFSET ?)
            """,
            (max_rows - 1,),
        )
    return int(cursor.lastrowid)


def upsert_activity_detail(
    conn: sqlite3.Connection,
    activity_id: str,
    detail_payload: Mapping[str, Any],
    fetched_at: str,
) -> None:
    """Persist get_activity JSON payload without clobbering any cached FIT fields."""
    detail_json = json.dumps(dict(detail_payload), ensure_ascii=False, separators=(",", ":"))
    conn.execute(
        """
        INSERT INTO activity_details (activity_id, detail_json, detail_fetched_at)
        VALUES (?, ?, ?)
        ON CONFLICT(activity_id) DO UPDATE SET
            detail_json = excluded.detail_json,
            detail_fetched_at = excluded.detail_fetched_at
        """,
        (str(activity_id), detail_json, fetched_at),
    )


def upsert_activity_fit(
    conn: sqlite3.Connection,
    activity_id: str,
    *,
    fit_summary: Mapping[str, Any] | None,
    fit_status: str,
    parser_version: int,
    fetched_at: str,
) -> None:
    """Persist parsed zero-GPS FIT summary without clobbering cached detail_json."""
    fit_json = (
        json.dumps(dict(fit_summary), ensure_ascii=False, separators=(",", ":"))
        if fit_summary is not None
        else None
    )
    conn.execute(
        """
        INSERT INTO activity_details (
            activity_id, fit_summary_json, fit_status, fit_parser_version, fit_fetched_at
        )
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(activity_id) DO UPDATE SET
            fit_summary_json = excluded.fit_summary_json,
            fit_status = excluded.fit_status,
            fit_parser_version = excluded.fit_parser_version,
            fit_fetched_at = excluded.fit_fetched_at
        """,
        (str(activity_id), fit_json, fit_status, int(parser_version), fetched_at),
    )


def get_activity_detail(conn: sqlite3.Connection, activity_id: str) -> dict[str, Any] | None:
    """Load cached activity_details row for a single activity_id."""
    row = conn.execute(
        """
        SELECT activity_id, detail_json, detail_fetched_at,
               fit_summary_json, fit_status, fit_parser_version, fit_fetched_at
        FROM activity_details
        WHERE activity_id = ?
        """,
        (str(activity_id),),
    ).fetchone()
    return dict(row) if row is not None else None


def load_activity_details_map(
    conn: sqlite3.Connection,
    activity_ids: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """Batch-load cached activity_details rows keyed by activity_id."""
    clean_ids = sorted({str(aid) for aid in activity_ids if aid is not None and str(aid).strip()})
    if not clean_ids:
        return {}
    out: dict[str, dict[str, Any]] = {}
    chunk_size = 400
    for i in range(0, len(clean_ids), chunk_size):
        chunk = clean_ids[i : i + chunk_size]
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT activity_id, detail_json, detail_fetched_at,
                   fit_summary_json, fit_status, fit_parser_version, fit_fetched_at
            FROM activity_details
            WHERE activity_id IN ({placeholders})
            """,
            chunk,
        ).fetchall()
        for row in rows:
            out[str(row["activity_id"])] = dict(row)
    return out


def load_workout_reviews_by_activity(conn: sqlite3.Connection, *, limit: int = 200) -> dict[str, dict[str, Any]]:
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


def list_service_events(
    conn: sqlite3.Connection,
    *,
    limit: int = 20,
    level: str | None = None,
) -> list[dict[str, Any]]:
    """Return newest operational events with optional level filter."""
    bounded_limit = max(1, min(100, int(limit)))
    if level and level.strip():
        rows = conn.execute(
            """
            SELECT id, ts_utc, source, level, event, message, details_json
            FROM service_events
            WHERE LOWER(level) = LOWER(?)
            ORDER BY id DESC
            LIMIT ?
            """,
            (level.strip(), bounded_limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT id, ts_utc, source, level, event, message, details_json
            FROM service_events
            ORDER BY id DESC
            LIMIT ?
            """,
            (bounded_limit,),
        ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        parsed_details: Any = None
        if row["details_json"]:
            try:
                parsed_details = json.loads(row["details_json"])
            except (TypeError, json.JSONDecodeError):
                parsed_details = None
        results.append(
            {
                "id": int(row["id"]),
                "ts_utc": str(row["ts_utc"]),
                "source": str(row["source"]),
                "level": str(row["level"]),
                "event": str(row["event"]),
                "message": str(row["message"]),
                "details": parsed_details,
            }
        )
    return results


def backup_db(src_path: Path, dst_path: Path) -> Path:
    """Create a consistent SQLite backup atomically using sqlite3 backup API."""
    if not src_path.exists():
        raise FileNotFoundError(f"Source database not found: {src_path}")
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{dst_path.name}.", suffix=".tmp", dir=dst_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with sqlite3.connect(src_path) as src_conn, sqlite3.connect(tmp_path) as dst_conn:
            src_conn.backup(dst_conn)
        os.replace(tmp_path, dst_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return dst_path


def load_hr_meta_and_resting(
    conn: sqlite3.Connection,
    dates: Sequence[str],
) -> tuple[dict[str, str], dict[str, float]]:
    """Return latest daily_heart_rate fetched_at per date (incl. d+1d) and resting_hr per date."""
    unique_dates = {d for d in dates if isinstance(d, str) and len(d) == 10}
    if not unique_dates:
        return {}, {}
    needed = set(unique_dates)
    for d_str in unique_dates:
        try:
            needed.add((dt.date.fromisoformat(d_str) + dt.timedelta(days=1)).isoformat())
        except ValueError:
            continue
    placeholders = ",".join("?" for _ in needed)
    ordered = sorted(needed)
    hr_rows = conn.execute(
        f"""
        SELECT date_iso, MAX(fetched_at) AS fetched_at
        FROM raw_snapshots
        WHERE endpoint = 'daily_heart_rate' AND date_iso IN ({placeholders})
        GROUP BY date_iso
        """,
        ordered,
    ).fetchall()
    hr_meta = {str(r["date_iso"]): str(r["fetched_at"]) for r in hr_rows if r["fetched_at"] is not None}

    dm_placeholders = ",".join("?" for _ in unique_dates)
    dm_rows = conn.execute(
        f"SELECT date_iso, resting_hr FROM daily_metrics WHERE date_iso IN ({dm_placeholders})",
        sorted(unique_dates),
    ).fetchall()
    resting_map: dict[str, float] = {}
    for r in dm_rows:
        if r["resting_hr"] is not None:
            resting_map[str(r["date_iso"])] = float(r["resting_hr"])
    return hr_meta, resting_map


def load_hr_values_for_dates(
    conn: sqlite3.Connection,
    dates: Sequence[str],
) -> dict[str, list[Any]]:
    """Load parsed heartRateValues lists for the requested dates (latest snapshot per date)."""
    unique_dates = sorted({d for d in dates if isinstance(d, str) and len(d) == 10})
    if not unique_dates:
        return {}
    placeholders = ",".join("?" for _ in unique_dates)
    rows = conn.execute(
        f"""
        SELECT date_iso, payload_json
        FROM raw_snapshots
        WHERE endpoint = 'daily_heart_rate' AND date_iso IN ({placeholders})
        ORDER BY fetched_at ASC
        """,
        unique_dates,
    ).fetchall()
    out: dict[str, list[Any]] = {}
    for r in rows:
        try:
            payload = json.loads(r["payload_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        vals = payload.get("heartRateValues") if isinstance(payload, dict) else None
        if isinstance(vals, list):
            out[str(r["date_iso"])] = vals
    return out


def next_date_iso(date_iso: str) -> str | None:
    try:
        return (dt.date.fromisoformat(date_iso) + dt.timedelta(days=1)).isoformat()
    except (TypeError, ValueError):
        return None


def list_available_years(
    conn: sqlite3.Connection,
    *,
    today: dt.date | None = None,
) -> list[int]:
    """Return distinct years (>= 2000) present in daily_metrics or activities, newest first."""
    rows = conn.execute(
        """
        SELECT DISTINCT CAST(substr(date_iso, 1, 4) AS INTEGER) AS yr
        FROM daily_metrics
        WHERE date_iso IS NOT NULL AND length(date_iso) >= 4
        UNION
        SELECT DISTINCT CAST(substr(date_iso, 1, 4) AS INTEGER) AS yr
        FROM activities
        WHERE date_iso IS NOT NULL AND length(date_iso) >= 4
        ORDER BY yr DESC
        """
    ).fetchall()
    years = sorted(
        {int(r["yr"]) for r in rows if r["yr"] is not None and 2000 <= int(r["yr"]) <= 2100},
        reverse=True,
    )
    if not years and today is not None:
        return [today.year]
    return years


def count_year_data(conn: sqlite3.Connection, year: int) -> tuple[int, int]:
    """Return (daily_rows_count, activity_count) for the given calendar year."""
    start_iso = f"{year:04d}-01-01"
    end_iso = f"{year:04d}-12-31"
    daily_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM daily_metrics WHERE date_iso BETWEEN ? AND ?",
        (start_iso, end_iso),
    ).fetchone()
    act_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM activities WHERE date_iso BETWEEN ? AND ?",
        (start_iso, end_iso),
    ).fetchone()
    return int(daily_row["cnt"] if daily_row else 0), int(act_row["cnt"] if act_row else 0)


def get_year_review(conn: sqlite3.Connection, year: int) -> dict[str, Any] | None:
    """Load persisted year_reviews row with decoded stats and optional ai_review JSON."""
    row = conn.execute(
        """
        SELECT year, coverage_days, activity_count, computed_at, stats_json,
               ai_review_json, ai_generated_at, ai_provider, ai_model, ai_language,
               ai_coverage_days, ai_cost_usd, ai_input_tokens, ai_output_tokens, ai_latency_ms
        FROM year_reviews
        WHERE year = ?
        """,
        (year,),
    ).fetchone()
    if row is None:
        return None
    try:
        stats = json.loads(row["stats_json"])
    except (TypeError, json.JSONDecodeError):
        stats = {}
    ai_review: dict[str, Any] | None = None
    if row["ai_review_json"]:
        try:
            parsed_ai = json.loads(row["ai_review_json"])
            if isinstance(parsed_ai, dict):
                ai_review = parsed_ai
        except (TypeError, json.JSONDecodeError):
            ai_review = None
    return {
        "year": int(row["year"]),
        "coverage_days": int(row["coverage_days"]),
        "activity_count": int(row["activity_count"]),
        "computed_at": row["computed_at"],
        "stats": stats if isinstance(stats, dict) else {},
        "ai_review": ai_review,
        "ai_generated_at": row["ai_generated_at"],
        "ai_provider": row["ai_provider"],
        "ai_model": row["ai_model"],
        "ai_language": row["ai_language"],
        "ai_coverage_days": int(row["ai_coverage_days"]) if row["ai_coverage_days"] is not None else None,
        "ai_cost_usd": float(row["ai_cost_usd"]) if row["ai_cost_usd"] is not None else None,
        "ai_input_tokens": int(row["ai_input_tokens"]) if row["ai_input_tokens"] is not None else None,
        "ai_output_tokens": int(row["ai_output_tokens"]) if row["ai_output_tokens"] is not None else None,
        "ai_latency_ms": int(row["ai_latency_ms"]) if row["ai_latency_ms"] is not None else None,
    }


def upsert_year_review_stats(
    conn: sqlite3.Connection,
    *,
    year: int,
    coverage_days: int,
    activity_count: int,
    computed_at: str,
    stats: Mapping[str, Any],
) -> None:
    """Persist computed stats_json while preserving any existing ai_review_json and AI metadata."""
    stats_json = json.dumps(stats, ensure_ascii=False, separators=(",", ":"))
    conn.execute(
        """
        INSERT INTO year_reviews (year, coverage_days, activity_count, computed_at, stats_json)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(year) DO UPDATE SET
            coverage_days = excluded.coverage_days,
            activity_count = excluded.activity_count,
            computed_at = excluded.computed_at,
            stats_json = excluded.stats_json
        """,
        (year, coverage_days, activity_count, computed_at, stats_json),
    )


def upsert_year_review_ai(
    conn: sqlite3.Connection,
    *,
    year: int,
    ai_review: Mapping[str, Any],
    ai_generated_at: str,
    provider: str,
    model: str,
    language: str,
    coverage_days: int,
    cost_usd: float | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    latency_ms: int | None = None,
) -> None:
    """Persist AI narrative review and metadata onto an existing year_reviews row."""
    ai_json = json.dumps(ai_review, ensure_ascii=False, separators=(",", ":"))
    conn.execute(
        """
        UPDATE year_reviews
        SET ai_review_json = ?,
            ai_generated_at = ?,
            ai_provider = ?,
            ai_model = ?,
            ai_language = ?,
            ai_coverage_days = ?,
            ai_cost_usd = ?,
            ai_input_tokens = ?,
            ai_output_tokens = ?,
            ai_latency_ms = ?
        WHERE year = ?
        """,
        (
            ai_json,
            ai_generated_at,
            provider,
            model,
            language,
            coverage_days,
            cost_usd,
            input_tokens,
            output_tokens,
            latency_ms,
            year,
        ),
    )
