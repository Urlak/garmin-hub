# Architecture — `garmin-hub`

Self-hosted Garmin Connect Personal API hub (optionally exposed inside Tailscale). Single API client writes immutable raw payloads and normalized metrics into SQLite WAL; REST endpoints, the read-only MCP server, the web dashboard, and the LLM brief read exclusively from local storage.

## Overview

```mermaid
flowchart LR
    subgraph ext["External API"]
        garmin(["Garmin Personal API\nOfficial read-only"])
    end

    subgraph ingest["Ingestion (Implemented)"]
        sync_loop["serve sync thread / collector.py\n4d sync + 30d first-run backfill"]
    end

    subgraph storage["Local Storage (./data)"]
        db[("garmin.sqlite\n9 WAL tables")]
        snap["garmin.json\nAtomic schema v1"]
    end

    subgraph serving["Serving Layer"]
        api["web.py + mcp_server.py\nFastAPI + Bearer /mcp"]
        llm["llm.py\nDaily brief analyzer"]
    end

    subgraph consumers["Consumers"]
        mcp_client(["MCP Client\nStreamable HTTP"])
        ui["Web Dashboard\nChart.js + Alpine.js"]
        md_export(["Markdown Export (Ph.5)\nGarmin_Trends.md"])
    end

    subgraph legend["Legend"]
        l1["Implemented"] --> l2["Active flow"]
        l2 -.-> l3["Planned"]
    end

    garmin -->|"4d / 28d chunks"| sync_loop
    sync_loop -->|"upsert raw+norm"| db
    sync_loop -->|"atomic replace"| snap
    db -->|"read trends"| api
    snap -->|"serve snapshot"| api
    db -->|"compact deltas"| llm
    api -->|"Bearer /mcp"| mcp_client
    api -->|"HTTP static UI"| ui
    llm -->|"brief card"| ui
    db -.->|"read-only export"| md_export

    classDef planned stroke-dasharray: 5 5
    class md_export,l3 planned
```

> **Note:** `llm.py` persists run metrics and brief JSON into `llm_runs` inside `garmin.sqlite`, after which `snapshot.py` includes the latest brief in `garmin.json`. `.env` loading and Bearer token checks happen at entrypoints/middleware and are omitted from the overview diagram.

## Module Boundaries

| Module | Role | External I/O |
| :--- | :--- | :--- |
| `config.py` | Frozen `Settings` dataclass and `load_settings()` / `require_garmin_api_key()` | Reads `.env` and `os.environ` only when called at entrypoints |
| `probe.py` | Offline SDK introspection (`list_sdk_capabilities`) and PII-free live shape probe (`run_live_probe`) | Garmin API only in live mode; prints structure only |
| `db.py` | SQLite WAL connection, idempotent DDL, `COALESCE` upserts, `sync_state`, atomic `backup_db()` | Local SQLite file (`./data/garmin.sqlite`) |
| `garmin_client.py` | Single `GarminClientWrapper` around `garmin-connect-personal-api-python` (`401` force-refresh + `429/5xx` backoff) | Garmin Connect Personal API + token cache in `DATA_DIR` |
| `collector.py` | `sync_window`, `sync_recent` (4d), chunked `backfill` (28d), and `sync_missing_activity_details` drip-feed (`get_activity`, max `10`/run, 90d lookback, stops cleanly on HTTP 429); handles nested `daily_summaries` and sparse `vo2_max` | Calls injected client, writes SQLite |
| `import_export.py` | Idempotent offline Garmin GDPR export importer (`DI_CONNECT/` JSON summaries only, existing-wins `COALESCE` + `INSERT OR IGNORE`, skips raw FIT blobs) | Reads export directory, writes SQLite |
| `analytics.py` | Pure deterministic baselines (`7d/28d/90d`), `Readiness (est.)`, `ACWR`, `PMC` (`CTL`/`ATL`/`TSB` + `Ramp Rate`, TRIMP fallback), `load_target` (daily effort budget + 7d hit rate), `energy_timeline` (chronological BB events), `sleep_schedule_7d` (consistency bars + suggested bedtime), `activity_prs` (per-sport PRs gated to `>= 2` sessions, excl. strength), activity enrichment (`Relative Effort`, `net_active_kcal`, `GAP`, `VAM`, estimated `watch_strength_summary`), `Health Signals` (6 signals incl. `hr_dip`), `Sleep Intelligence` (late-sync fallback + drivers + qualifiers), `Weight EMA/Goal/TDEE/ETA`, `Fitness Age levers`, `Cardio/Load Quality` (`bb_drivers_7d`), and nocturnal HR (`hr_dip_pct`, `hr_nadir_offset_pct`) | None (pure functions) |
| `fit_parser.py` | Pure `.FIT` / ZIP parser (`fitdecode`): emits downsampled zero-GPS series (~100 pts), cardiac drift / split insights, laps, and strength active/rest sets | None (pure functions) |
| `snapshot.py` | `build_snapshot()` (schema v1 + `insights`), `build_insights_bundle()`, and `write_snapshot_atomic()` (`tmp` + `os.replace`) | Reads SQLite, writes `./data/garmin.json` |
| `year_review.py` | Deterministic annual Year in Review stats (`coverage`, `trajectory`, `heatmap`, `seasons`, `patterns`, `sports`), compact PII-free LLM digest, and AI narrative runner | Reads SQLite, calls `llm.call_llm()`, writes `year_reviews` + `llm_runs` |
| `mcp_server.py` | Read-only `MCPServer` (`mcp==2.4.0`, Streamable HTTP, `stateless_http=True`, `json_response=True`) with 11 bounded tools (incl. `garmin_get_activity_details`, `garmin_get_year_review`), compacted payloads, snapshot reuse, and shared HRR cache | Opens short-lived read-only SQLite connection per tool call after one-time init |
| `web.py` | FastAPI app (`/`, `/static`, `/health`, `/garmin.json`, `/api/trends`, `/api/activities`, `/api/activities/{id}/details`, `POST /api/activities/{id}/fetch-fit`, `/api/briefs`, `/api/year-reviews`, `/api/year-review*`, `POST /api/sync`, `POST /api/brief`), `GZipMiddleware`, archive PR cache, background sync thread, + pure ASGI `BearerAuthMiddleware` guarding `/mcp` | Reads SQLite / `garmin.json` / `static/`; runs sync loop |
| `static/` | Self-contained Apple Fitness × widget dashboard (`index.html`, `app.css`, `app.js`, vendored `chart.umd.min.js` & `alpine.min.js`, zero external CDNs) | Fetches local `/garmin.json`, `/api/*` |
| `cli.py` | Entrypoint for `probe`, `sync`, `backfill`, `import-export`, `snapshot [--reparse]`, `backup`, `serve` (web + background sync thread), `analyze`, `compare-llm` | Dispatches to modules above |
| `llm.py` | Provider-agnostic daily brief generator (`openrouter`, `deepseek`, `openai`, `ollama`, `openai_compatible`, `gemini`) and `compare-llm` benchmark | Calls configured LLM HTTP API via `httpx`; writes `llm_runs` |

## Data & API Contracts

### SQLite Schema (`data/garmin.sqlite`, WAL mode)
- `raw_snapshots(endpoint, date_iso, fetched_at, payload_json)` — immutable raw Personal API responses keyed by `(endpoint, date_iso)`.
- `daily_metrics(date_iso PK, ...)` — daily steps, calories (`active_kcal`, `resting_kcal`, `total_kcal`), `wear_hours` (clamped `0..24`), HR (`resting_hr`, `min_hr`, `max_hr`, `hr_dip_pct`, `hr_nadir_ts`, `hr_nadir_offset_pct`), Body Battery (`high`, `low`, `latest`, `charged`, `drained`, `bb_events_json`), `stress_avg`, sleep stages/score/timestamps/`sleep_need_factors_json`/`sleep_score_qualifiers_json`, HRV (`last_night`, `weekly_avg`, `status`, baseline corridor), `spo2_avg`/`spo2_min`, `respiration_avg`, `updated_at`. Merged via `COALESCE(excluded.col, existing.col)`.
- `vo2_max_records(date_iso PK, ...)` — sparse `vo2_max_running`, `vo2_max_cycling`, `vo2_max_generic`, `fitness_age`, `achievable_fitness_age`, `source_endpoint`, `updated_at`. Merged via `COALESCE`.
- `activities(activity_id PK, ...)` — workout metadata, training load, aerobic/anaerobic TE, `diff_body_battery`, `vo2_max`, and verbatim `raw_json`.
- `activity_details(activity_id PK, detail_json, detail_fetched_at, fit_summary_json, fit_status, fit_parser_version, fit_fetched_at)` — cached `get_activity` summaries (no GPS/PII exposed) plus reserved FIT columns for on-demand Stage 2b breakdowns.
- `llm_runs(id PK, ...)` — schema reserved for Phase 4 model benchmarking (`provider`, `model`, tokens, `cost_usd`, `latency_ms`, `summary_json`, `status`, `error_text`).
- `sync_state(key PK, value, updated_at)` — tracks `last_attempt_at`, `last_sync_ok_at`, `last_error`, `weight_goal_kg`, `last_llm_brief_date` / `llm_briefs_today` / `last_llm_brief_at` (event-driven post-sync brief trigger: on sleep arrival or noon fallback, then after any workout finished ≥12m ago or any today's training activity missing a saved `workout_review`; no hard daily cap), and `user_tz_offset_minutes` (auto-derived from Garmin local/GMT timestamps so containers can run in UTC without manual `TZ` config).
- `year_reviews(year PK, ...)` — persisted annual `stats_json` (`coverage_days`, `activity_count`, `computed_at`) plus optional `ai_review_json` and AI run metadata (`ai_coverage_days`, `ai_provider`, `ai_model`, `ai_language`, tokens, cost). Stats recalculation preserves existing AI reviews while exposing `stale_stats` / `stale_ai`.
- `service_events(id PK, ts_utc, source, level, event, message, details_json)` — bounded operational event log (last 500 rows) recording `sync_ok`/`sync_warning`/`sync_error`/`auth_error`, and `llm_ok`/`llm_error`.

### Snapshot (`data/garmin.json`, schema v1)
- `schema_version`: `1`
- `meta`: `generated_at`, `last_sync_ok_at`, `last_attempt_at`, `stale`, `stale_hours`, `last_error`, `api_key_expires_at`, `api_key_days_left`, `api_key_warning` (`< 30` days), `user_tz_offset_minutes`.
- `today`: latest `daily_metrics` row + `vo2_max`, `weight` (`goal_kg`, `ema_kg`, `weekly_rate_kg`, `tdee_7d_median`, `tdee_28d_median`, `implied_daily_kcal_delta`, `eta_days`, `eta_date`, `eta_status`), `readiness`, `acwr`, `pmc` (`ctl`, `atl`, `tsb`, `ramp_rate_7d`, `ramp_warning`, `form_status`, `confidence`), `load_target` (`min_load`, `max_load`, `actual_load`, `status`, `band_label`, `days_on_target_7d`, `tracked_days_7d`), `energy_timeline` (`as_of_date`, `is_today`, `events[]`).
- `baselines`: `window_counts`, `medians_7d`, `medians_28d`, `medians_90d`, `rhr_delta`, `hrv_delta_pct`, `sleep_delta_min`, `steps_7d_avg`, `sleep_regularity_std_min`.
- `series`: `last_7d[]`, `last_30d[]` (each enriched with `active_minutes`, `readiness_est`, `acwr`, `ctl`, `atl`, `tsb`, `weight_ema`).
- `insights`: `data_coverage`, `health_signals` (6 signals incl. optional `hr_dip`), `sleep_intelligence` (with `as_of_date`, `is_stale_sleep`, `sleep_need_drivers`, `qualifiers`, `weak_components`, `hr_curve`, `schedule_7d`), `fitness_age`, `cardio_load` (incl. `bb_drivers_7d`), `pmc`, `hr_zones_profile`, `hr_profile`.
- `recent_activities`: up to 10 latest workouts (incl. `relative_effort`, `net_active_kcal`, `gap_distance_m`, `vam_m_per_h`, and estimated-only `watch_strength_summary` for `strength_training`).
- `llm_brief`: latest successful `llm_runs` summary or `null`.

### HTTP & MCP Interface
- `GET /` — responsive web dashboard (`static/index.html`, dark default + light toggle, zero external CDNs).
- `GET /health` — liveness, `db_exists`, `snapshot_exists`, `stale`, `last_sync_ok_at`, `mcp_configured`.
- `GET /garmin.json` — serves `data/garmin.json` (or builds on demand) with `Cache-Control: no-store`.
- `GET /api/trends?days=30` — clamped `1..365`; returns enriched `daily` (`active_minutes`, `readiness_est`, `acwr`, `ctl`, `atl`, `tsb`, `weight_ema`, `total_kcal`, `wear_hours`, `hr_dip_pct`, `hr_nadir_offset_pct`, `floors_ascended`), `vo2_max`, `baselines`, `readiness`, `acwr`, `pmc`, `weight`, `insights`.
- `GET /api/activities?days=90&year=&start_date=&end_date=&activity_type=&limit=50` — recent or date-bounded workouts from SQLite (`year` → `start_date`/`end_date` → `days`, `400` on invalid dates) + lightweight `detail_summary`/`has_detail`/`has_fit` + archive-wide conditional `prs` (`by_sport`, `pr_badges_by_activity`) + `workout_reviews` map (`activity_id → latest saved review`).
- `GET /api/activities/{activity_id}/details` — lazy non-PII/non-GPS activity details (`splits`, Running Dynamics, Stamina, RPE/Feel, `watch_hrr_2m_bpm`), same-sport deltas vs up to 5 prior sessions, and cached `fit` breakdown (`404` if missing).
- `POST /api/activities/{activity_id}/fetch-fit` — on-demand `download_activity` + `fitdecode` parser (stores compact zero-GPS `fit_summary_json` in `activity_details`; per-activity lock `409`, cooldown `429`, `503` if key unset, `404` if unknown, graceful `fit_status="unavailable"` for non-FIT/404).
- `GET /api/briefs?limit=14` — recent successful AI briefs from `llm_runs`.
- `POST /api/brief[?activity_id=...]` — force-generate an LLM brief immediately (optionally targeting any past `activity_id` regardless of age; shares sync lock, 10s double-click cooldown, `503` if LLM disabled, `404` if activity missing, classified `502` on provider rate-limit/quota/auth errors).
- `POST /mcp` — Streamable HTTP (`stateless_http=True`, `json_response=True`). Protected by `BearerAuthMiddleware`: returns `503` if `MCP_API_KEY` is unset (fail closed), `401` with `WWW-Authenticate: Bearer` on invalid/missing token. Mounted last at `/` to avoid `307` redirects.
  - Tools (all read-only, bounded): `garmin_get_overview`, `garmin_get_daily_metrics`, `garmin_get_sleep`, `garmin_get_recovery`, `garmin_get_vo2_max`, `garmin_list_activities`, `garmin_get_activity_details`, `garmin_get_trends`, `garmin_get_llm_briefs`, `garmin_get_system_status`, `garmin_get_year_review`.

## Deployment & Security Boundary
- **Single process:** `garmin-hub serve` runs FastAPI plus a daemon sync thread (shares `/api/sync` lock). **Docker Compose:** one `web` container (`python:3.12-slim`, bound to `127.0.0.1:8080`) with `./data:/app/data`.
- **Network:** expose only inside Tailscale via `tailscale serve --bg http://127.0.0.1:8080` (no public ports).
- **Portability:** migrating between hosts requires copying `.env` and `./data/` and running `docker compose up -d --build`.
