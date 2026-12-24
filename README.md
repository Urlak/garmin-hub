# garmin-hub

Your self-hosted Garmin Connect health & training dashboard — runs locally from one command with SQLite storage, an optional daily AI brief, and an optional read-only MCP server.

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Local-first](https://img.shields.io/badge/storage-local%20SQLite-0f766e)

## Features

- **Local-first & private:** raw Garmin Personal API payloads and normalized metrics stay in `./data/garmin.sqlite` (WAL mode) with an atomic `garmin.json` snapshot. Zero external CDNs.
- **One-command setup:** `uv run garmin-hub serve` handles everything in a single process — dashboard, REST API, optional `/mcp`, background sync, and automatic **30-day backfill** on first run.
- **Clean dark/light dashboard:** Apple-Fitness-inspired **Today**, **Activities**, and **Insights** tabs built with vendored `Chart.js` and `Alpine.js`, including age/sex **VO2 max norms** and **BMI** scales.
- **Smart daily AI brief (optional):** triggers automatically after any sync once last night's sleep arrives (noon fallback if no sleep) and once more after a new workout (max **2 briefs/day**). Prompts contain only compact numeric/enum deltas — never activity names, GPS coordinates, or user IDs.
- **Read-only MCP server (optional):** expose 9 bounded health/training tools over Streamable HTTP (`/mcp`) with Bearer token auth.

## Screenshots

> All screenshots below use 100% synthetic demo data.

| Today Dashboard | VO2 Max Norms Scale |
| :---: | :---: |
| ![Today dashboard](docs/screenshots/today.png) | ![VO2 max norms scale](docs/screenshots/vo2.png) |
| **Insights & Morning Brief** | **Activities & HR Zones** |
| ![Insights tab](docs/screenshots/insights.png) | ![Activities tab](docs/screenshots/activities.png) |

## Quick Start (`uv`)

1. Install [`uv`](https://docs.astral.sh/uv/getting-started/installation/) if needed:
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh   # or: brew install uv
   ```
2. Clone the repository and create `.env`:
   ```bash
   git clone <repo-url> && cd garmin-hub
   cp .env.template .env
   ```
3. Edit `.env` and set `GARMIN_API_KEY` (the only required key):
   - Open [Garmin Connect → Personal API Token](https://connect.garmin.com/app/settings/personalApiToken) (see Garmin's [Personal API docs](https://developer.garmin.com/gc-developer-program/personal/personal-api)), generate a read-only Personal API key (valid up to 365 days), and paste it into `.env` as `GARMIN_API_KEY=...`.
   - Optionally set `GARMIN_API_KEY_EXPIRES_AT=YYYY-MM-DD` to get an expiry warning 30 days ahead on the dashboard.
   - Everything else is optional:
     - `LLM_*` — daily AI brief (see [Optional: Daily AI Brief](#optional-daily-ai-brief)).
     - `MCP_API_KEY` — self-generated secret (not from Garmin) to enable read-only `/mcp` (see [Optional: Read-Only MCP (`/mcp`)](#optional-read-only-mcp-mcp)).
     - `USER_GENDER`, `USER_BIRTH_YEAR` (`YYYY`), `USER_HEIGHT_CM` — optional overrides for VO2 max norms & BMI target (auto-synced from Garmin by default).
4. Start everything with one command:
   ```bash
   uv run garmin-hub serve
   ```
5. Open `http://127.0.0.1:8080`.

On first run with an empty database, `serve` automatically backfills the last **30 days** from Garmin, then syncs every `SYNC_INTERVAL_MINUTES` (default `60`).

## Setup with an AI Agent

If you hand this repository link to a coding agent, give it these steps:

1. Clone the repo and `cd garmin-hub`.
2. Verify `uv` is installed (install it only with user approval if missing).
3. Copy `.env.template` to `.env` if `.env` does not exist yet.
4. **Stop and ask the user** to open `.env` and paste `GARMIN_API_KEY` (plus any optional `LLM_*` or `MCP_API_KEY` values) directly into `.env` — **never ask the user to paste API keys into chat**.
5. Run `uv run garmin-hub serve` and confirm `http://127.0.0.1:8080/health` responds.

## Optional: Daily AI Brief

Set `LLM_PROVIDER`, `LLM_MODEL`, and the matching API key in `.env` (no key needed for `ollama`):

- **Supported providers:** `openrouter`, `deepseek`, `openai`, `ollama`, `openai_compatible`, `gemini`.
- **Privacy:** prompts contain only compact numeric/enum deltas — never activity names, GPS coordinates, or user identifiers.
- **Trigger:** runs automatically after any sync (sleep arrival or noon fallback, then once after a new workout; max 2/day).

## Optional: Read-Only MCP (`/mcp`)

Leave `MCP_API_KEY` blank to keep `/mcp` disabled (returns `503`).

`MCP_API_KEY` is **your own locally generated shared secret** (not issued by Garmin) that protects `/mcp` so only your MCP client can query your local data. Generate one with:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Paste the generated value into `.env` as `MCP_API_KEY=<value>`, and use the same value in your MCP client's `Authorization: Bearer <MCP_API_KEY>` header.

Connect your MCP client (e.g. Claude, Cursor, or any Streamable HTTP MCP client) to:
- **URL:** `http://127.0.0.1:8080/mcp` (or `https://<your-tailnet-host>/mcp` via Tailscale)
- **Transport:** Streamable HTTP (`stateless_http=True`, `json_response=True`)
- **Header:** `Authorization: Bearer <MCP_API_KEY>`

## CLI Commands

```bash
# Run dashboard + API + /mcp + background sync + LLM brief
uv run garmin-hub serve --host 127.0.0.1 --port 8080

# Offline SDK introspection
uv run garmin-hub probe --list-methods

# One-off sync (rolling 4-day window -> data/garmin.sqlite + data/garmin.json)
uv run garmin-hub sync --days 4

# Manual historical backfill (<= 28-day chunks)
uv run garmin-hub backfill --days 60

# Rebuild data/garmin.json offline from existing SQLite
uv run garmin-hub snapshot

# Create consistent atomic SQLite backup
uv run garmin-hub backup --dest /path/to/backup.sqlite

# Preview compact PII-free LLM prompt offline
uv run garmin-hub analyze --dry-run --window-days 14

# Generate and save a daily LLM brief manually
uv run garmin-hub analyze --window-days 14

# Benchmark multiple candidate models side by side
uv run garmin-hub compare-llm --models "openrouter:deepseek/deepseek-chat,openrouter:openai/gpt-4.1-mini,gemini:gemini-2.5-flash"
```

## Endpoints & MCP Tools

- **REST & UI:** `GET /` (responsive dark/light dashboard), `GET /health`, `GET /garmin.json` (`Cache-Control: no-store`), `GET /api/trends?days=30`, `GET /api/activities?days=90`, `GET /api/briefs?limit=14`, `POST /api/sync`.
- **MCP (`POST /mcp`, read-only, Bearer auth):** `garmin_get_overview`, `garmin_get_daily_metrics`, `garmin_get_sleep`, `garmin_get_recovery`, `garmin_get_vo2_max`, `garmin_list_activities`, `garmin_get_trends`, `garmin_get_llm_briefs`, `garmin_get_system_status`.

## Documentation & Tests

- **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Status & roadmap:** [docs/STATUS.md](docs/STATUS.md)

```bash
# Run offline unit & integration tests
uv run python -m unittest discover -s tests -v
```

## Advanced: Docker + Tailscale

For an always-on host, `docker-compose.yml` runs a single container (`web`, bound to `127.0.0.1:8080`) with `./data:/app/data`:

```bash
docker compose up -d --build
tailscale serve --bg http://127.0.0.1:8080
```

## License

[MIT](LICENSE)
