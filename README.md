# garmin-hub

Self-hosted Garmin Connect Personal API hub inside Tailscale: single-client collector, SQLite archive, atomic `garmin.json` snapshot, FastAPI REST endpoints, read-only Streamable HTTP MCP server (`/mcp`) for Hermes Agent, and (Phase 3+) web dashboard and LLM daily brief.

- **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Status & roadmap:** [docs/STATUS.md](docs/STATUS.md)

## Setup

1. Copy `.env.template` to `.env` (only if `.env` does not exist yet):
   - Set `GARMIN_API_KEY` and `GARMIN_API_KEY_EXPIRES_AT`.
   - Set a strong random `MCP_API_KEY` (e.g. `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`).

## Local CLI

```bash
# Offline SDK introspection
.venv/bin/garmin-hub probe --list-methods

# Live sync (rolling 4-day window -> data/garmin.sqlite + data/garmin.json)
.venv/bin/garmin-hub sync --days 4

# Historical backfill (<= 28-day chunks)
.venv/bin/garmin-hub backfill --days 60

# Rebuild data/garmin.json offline from existing SQLite
.venv/bin/garmin-hub snapshot

# Create consistent atomic SQLite backup
.venv/bin/garmin-hub backup --dest /path/to/backup.sqlite

# Run FastAPI + Bearer-protected /mcp locally
.venv/bin/garmin-hub serve --host 127.0.0.1 --port 8080

# Run periodic collector loop
.venv/bin/garmin-hub worker --interval-minutes 60
```

## Docker Compose + Tailscale Serve

```bash
docker compose up -d --build
tailscale serve --bg http://127.0.0.1:8080
```

Connect Hermes Agent to:
- **URL:** `https://<your-tailnet-host>/mcp`
- **Transport:** Streamable HTTP (`stateless_http=True`, `json_response=True`)
- **Header:** `Authorization: Bearer <MCP_API_KEY>`

## Endpoints & MCP Tools

- **REST & UI:** `GET /` (responsive dark/light dashboard), `GET /health`, `GET /garmin.json` (`Cache-Control: no-store`), `GET /api/trends?days=30`, `GET /api/activities?days=90`, `GET /api/briefs?limit=14`.
- **MCP (`POST /mcp`, read-only, Bearer auth):** `garmin_get_overview`, `garmin_get_daily_metrics`, `garmin_get_sleep`, `garmin_get_recovery`, `garmin_get_vo2_max`, `garmin_list_activities`, `garmin_get_trends`, `garmin_get_llm_briefs`.

## Tests (Offline)

```bash
.venv/bin/python -m unittest discover -s tests -v
```
