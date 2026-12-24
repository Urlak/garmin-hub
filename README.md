# garmin-hub

Self-hosted Garmin Connect Personal API hub inside Tailscale: single-client collector, SQLite archive, atomic `garmin.json` snapshot, FastAPI REST endpoints, read-only Streamable HTTP MCP server (`/mcp`) for Hermes Agent, interactive web dashboard, and provider-agnostic LLM daily brief.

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

# Run periodic collector loop (every sync, incl. manual, may trigger the LLM brief: once sleep lands + once after a new workout, max 2/day)
.venv/bin/garmin-hub worker --interval-minutes 60

# Preview compact PII-free LLM prompt offline
.venv/bin/garmin-hub analyze --dry-run --window-days 14

# Generate and save a daily LLM brief (providers: openrouter, deepseek, openai, ollama, openai_compatible, gemini)
.venv/bin/garmin-hub analyze --window-days 14

# Benchmark multiple candidate models side by side
.venv/bin/garmin-hub compare-llm --models "openrouter:deepseek/deepseek-chat,openrouter:openai/gpt-4.1-mini,gemini:gemini-2.5-flash"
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
