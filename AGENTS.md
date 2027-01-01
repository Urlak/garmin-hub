# AGENTS.md

**garmin-hub** — self-hosted Garmin Connect Personal API collector, SQLite archive, atomic `garmin.json` snapshot, interactive web dashboard, LLM daily brief, and read-only MCP server for MCP clients.

- **Status & roadmap:** `docs/STATUS.md`
- **Architecture:** `docs/ARCHITECTURE.md`

## Tech Stack & Invariants
- **Runtime:** Python 3.12+ (`src/` layout), managed with `uv` (`uv.lock`).
- **Storage:** SQLite WAL (`data/garmin.sqlite`) via stdlib `sqlite3`.
- **Single API client:** only the collector exchanges `GARMIN_API_KEY` for short-lived Bearer JWTs and calls Garmin Connect Personal API. Web UI and MCP read exclusively from local SQLite / `data/garmin.json`.
- **Immutable raw inputs:** preserve verbatim API responses in `raw_snapshots`; normalized tables and `garmin.json` are derived layers.
- **Zero PII in code, tests, or git:** never commit `.env`, `data/`, `*.sqlite*`, or real health payloads. Probe commands print structural metadata only (types, keys, counts).
- **No side effects on import:** load `.env` and validate config at CLI/server entrypoints only.
- **Agent setup:** never ask users to paste API keys into chat — copy `.env.template` to `.env` (if absent) and have the user edit `.env` directly.

## Contracts
- **SQLite (`data/garmin.sqlite`, WAL):** 9 tables (`raw_snapshots`, `daily_metrics`, `vo2_max_records`, `activities`, `activity_details`, `llm_runs`, `sync_state`, `service_events`, `year_reviews`). Partial endpoint updates use `COALESCE` so fields are never clobbered.
- **Snapshot (`data/garmin.json`, schema v1):** atomic write (`tmp` → `os.replace`) containing `meta` (`stale`, `api_key_warning`), `today` (+ `vo2_max`), `baselines`, `series` (`last_7d`, `last_30d`), `recent_activities`, `llm_brief`.
- **HTTP & MCP (`web.py`, `mcp_server.py`):** `GET /` (vendored `Chart.js` + `Alpine.js` UI, zero external CDNs), `GET /health`, `GET /garmin.json`, `GET /api/trends?days=1..365`, `GET /api/activities`, `GET /api/activities/{id}/details`, `POST /api/activities/{id}/fetch-fit`, `GET /api/briefs`, `POST /api/sync`, `POST /api/brief`, and `POST /mcp` (`mcp==2.4.1` `MCPServer`, stateless Streamable HTTP, 11 read-only bounded tools). `/mcp` fails closed (`503` if `MCP_API_KEY` unset, `401` on bad/missing `Authorization: Bearer`).

## Commands
- **Tests (offline):** `uv run python -m unittest discover -s tests -v`
- **SDK introspection (offline):** `uv run garmin-hub probe --list-methods`
- **Live API probe (requires `GARMIN_API_KEY` in `.env`):** `uv run garmin-hub probe --days 2`
- **Sync recent window & rebuild snapshot:** `uv run garmin-hub sync --days 4`
- **Chunked historical backfill (<= 28d slices):** `uv run garmin-hub backfill --days 60`
- **Idempotent GDPR export import (offline, existing-wins):** `uv run garmin-hub import-export --dir /path/to/export [--dry-run]`
- **Rebuild `data/garmin.json` offline:** `uv run garmin-hub snapshot`
- **Atomic SQLite backup:** `uv run garmin-hub backup --dest /path/to/backup.sqlite`
- **Run everything (dashboard + API + `/mcp` + background sync every `SYNC_INTERVAL_MINUTES` + LLM brief; first run on empty DB backfills 30d):** `uv run garmin-hub serve --host 127.0.0.1 --port 8080`
- **Generate LLM daily brief (or offline preview):** `uv run garmin-hub analyze [--dry-run] [--provider P] [--model M] [--window-days 14] [--language en]`
- **Benchmark candidate LLM models:** `uv run garmin-hub compare-llm --models "openrouter:deepseek/deepseek-chat,openrouter:openai/gpt-4.1-mini" [--save] [--json]`
- **Docker Compose:** `docker compose up -d --build` (single container bound to `127.0.0.1:8080` only; expose via `tailscale serve`)

## Deploy & Review Flow
- Pushing `main` to `origin` triggers an automatic NAS Docker rebuild; the user verifies UI changes on the NAS instance.
- Verify UI/code locally offline first, then propose **commit + push** (`origin` and `github`) in a single confirmation prompt and state the expected footer marker (`Build vXX · <sha>` from `GET /health` `build_sha` / `GARMIN_HUB_BUILD_SHA`).
