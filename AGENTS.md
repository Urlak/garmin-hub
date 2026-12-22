# AGENTS.md

**garmin-hub** — self-hosted Garmin Connect Personal API collector, SQLite archive, atomic `garmin.json` snapshot, interactive web dashboard, LLM daily brief, and read-only MCP server for Hermes Agent inside Tailscale.

- **Status & roadmap:** `docs/STATUS.md`

## Tech Stack & Invariants
- **Runtime:** Python 3.12+ (`src/` layout, editable `.venv`).
- **Storage:** SQLite WAL (`data/garmin.sqlite`) via stdlib `sqlite3`.
- **Single API client:** only the collector exchanges `GARMIN_API_KEY` for short-lived Bearer JWTs and calls Garmin Connect Personal API. Web UI and MCP read exclusively from local SQLite / `data/garmin.json`.
- **Immutable raw inputs:** preserve verbatim API responses in `raw_snapshots`; normalized tables and `garmin.json` are derived layers.
- **Zero PII in code, tests, or git:** never commit `.env`, `data/`, `*.sqlite*`, or real health payloads. Probe commands print structural metadata only (types, keys, counts).
- **No side effects on import:** load `.env` and validate config at CLI/server entrypoints only.

## Commands
- **Tests (offline):** `.venv/bin/python -m unittest discover -s tests -v`
- **SDK introspection (offline):** `.venv/bin/garmin-hub probe --list-methods`
- **Live API probe (requires `GARMIN_API_KEY` in `.env`):** `.venv/bin/garmin-hub probe --days 2`
- **Sync recent window & rebuild snapshot:** `.venv/bin/garmin-hub sync --days 4`
- **Chunked historical backfill (<= 28d slices):** `.venv/bin/garmin-hub backfill --days 60`
- **Rebuild `data/garmin.json` offline:** `.venv/bin/garmin-hub snapshot`
- **Atomic SQLite backup:** `.venv/bin/garmin-hub backup --dest /path/to/backup.sqlite`
