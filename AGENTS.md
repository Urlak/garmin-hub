# AGENTS.md

**garmin-hub** — self-hosted Garmin Connect Personal API collector, SQLite archive, atomic `garmin.json` snapshot, interactive web dashboard, LLM daily brief, and read-only MCP server for Hermes Agent inside Tailscale.

- **Status & roadmap:** `docs/STATUS.md`
- **Architecture:** `docs/ARCHITECTURE.md`

## Tech Stack & Invariants
- **Runtime:** Python 3.12+ (`src/` layout, editable `.venv`).
- **Storage:** SQLite WAL (`data/garmin.sqlite`) via stdlib `sqlite3`.
- **Single API client:** only the collector exchanges `GARMIN_API_KEY` for short-lived Bearer JWTs and calls Garmin Connect Personal API. Web UI and MCP read exclusively from local SQLite / `data/garmin.json`.
- **Immutable raw inputs:** preserve verbatim API responses in `raw_snapshots`; normalized tables and `garmin.json` are derived layers.
- **Zero PII in code, tests, or git:** never commit `.env`, `data/`, `*.sqlite*`, or real health payloads. Probe commands print structural metadata only (types, keys, counts).
- **No side effects on import:** load `.env` and validate config at CLI/server entrypoints only.

## Contracts
- **SQLite (`data/garmin.sqlite`, WAL):** 6 tables (`raw_snapshots`, `daily_metrics`, `vo2_max_records`, `activities`, `llm_runs`, `sync_state`). Partial endpoint updates use `COALESCE` so fields are never clobbered.
- **Snapshot (`data/garmin.json`, schema v1):** atomic write (`tmp` → `os.replace`) containing `meta` (`stale`, `api_key_warning`), `today` (+ `vo2_max`), `baselines`, `series` (`last_7d`, `last_30d`), `recent_activities`, `llm_brief`.
- **HTTP & MCP (`web.py`, `mcp_server.py`):** `GET /` (vendored `Chart.js` + `Alpine.js` UI, zero external CDNs), `GET /health`, `GET /garmin.json`, `GET /api/trends?days=1..365`, `GET /api/activities`, `GET /api/briefs`, and `POST /mcp` (`mcp==2.4.0` `MCPServer`, stateless Streamable HTTP, 8 read-only bounded tools). `/mcp` fails closed (`503` if `MCP_API_KEY` unset, `401` on bad/missing `Authorization: Bearer`).

## Commands
- **Tests (offline):** `.venv/bin/python -m unittest discover -s tests -v`
- **SDK introspection (offline):** `.venv/bin/garmin-hub probe --list-methods`
- **Live API probe (requires `GARMIN_API_KEY` in `.env`):** `.venv/bin/garmin-hub probe --days 2`
- **Sync recent window & rebuild snapshot:** `.venv/bin/garmin-hub sync --days 4`
- **Chunked historical backfill (<= 28d slices):** `.venv/bin/garmin-hub backfill --days 60`
- **Rebuild `data/garmin.json` offline:** `.venv/bin/garmin-hub snapshot`
- **Atomic SQLite backup:** `.venv/bin/garmin-hub backup --dest /path/to/backup.sqlite`
- **Run API + read-only MCP (`/mcp`):** `.venv/bin/garmin-hub serve --host 127.0.0.1 --port 8080`
- **Run scheduled sync worker:** `.venv/bin/garmin-hub worker [--interval-minutes N] [--days 4] [--once]`
- **Generate LLM daily brief (or offline preview):** `.venv/bin/garmin-hub analyze [--dry-run] [--provider P] [--model M] [--window-days 14] [--language en]`
- **Benchmark candidate LLM models:** `.venv/bin/garmin-hub compare-llm --models "openrouter:deepseek/deepseek-chat,openrouter:openai/gpt-4.1-mini" [--save] [--json]`
- **Docker Compose:** `docker compose up -d --build` (binds `127.0.0.1:8080` only; expose via `tailscale serve`)
