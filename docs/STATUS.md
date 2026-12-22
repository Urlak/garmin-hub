# Status — `garmin-hub`

**Active Phase:** Phase 1 Complete (offline verified) — ready for live `sync` and Phase 2

## Milestones

| Phase | Scope | Status |
| :--- | :--- | :--- |
| 0 | Repo scaffold, `.venv`, SDK introspection, live API probe (14/14 ok) | Done (`9054562`) |
| 1 | Collector, SQLite WAL (`raw_snapshots` + normalized), 3d rolling window, `analytics.py`, atomic `garmin.json`, CLI | Done (offline verified) |
| 2 | Read-only MCP (`MCPServer` on `/mcp`, Streamable HTTP + `MCP_API_KEY`), FastAPI wrapper, Docker Compose, retire `garminmcp.com` | Pending |
| 3 | Interactive vendored UI (`Chart.js` + `Alpine.js` + `Lucide`) | Pending |
| 4 | Provider-agnostic LLM daily brief + `compare-llm` benchmark CLI | Pending |
| 5 | Automated `sqlite3 .backup` to NAS, optional `03_Health_Medical/Garmin_Trends.md` export, travel context hook | Pending |

## Discovered SDK Surface (Phase 0)

- **`garmin-connect-personal-api-python==1.1.0`** (module: `garmin_personal_api`)
  - `PersonalApiAuthenticator(timeout=30.0, session=None, bearer_token_cache_file=~/.config/garmin/connect-personal-api-bearer-token.json, clock=time)` -> `.obtain_token(api_key, *, force_refresh=False) -> BearerToken(access_token, expires_at)` (context manager).
  - `GarminPersonalApiClient(bearer_token, *, timeout=30.0, session=None, activity_types_cache_ttl=172800)` (context manager), plus `.update_bearer_token(bearer_token)`.
  - Key read methods: `get_daily_summaries`, `get_daily_steps`, `get_daily_stress`, `get_daily_body_battery`, `get_daily_heart_rate`, `get_daily_sleep`, `get_daily_sleep_summaries`, `get_daily_hrv`, `get_daily_hrv_summaries`, `get_daily_spo2`, `get_daily_vo2_max`, `get_fitness_age`, `get_weight_measurements`, `get_wellness_activity_summaries`, `search_activities`, `get_activity`, `get_activity_workouts`, `get_activity_types`, `get_heart_rate_zones`, `get_user_profile_settings`.
  - Error classes: `GarminPersonalApiError`, `HttpError`.
  - Note: in Phase 1/Docker, pass an explicit `bearer_token_cache_file` inside `DATA_DIR` so the cached JWT lives on the mounted volume.
- **`mcp==2.4.0`**
  - Breaking v2 rename: `FastMCP` is now `MCPServer` (`from mcp.server.mcpserver import MCPServer`); `mcp.server.fastmcp` does not exist in v2.
  - Streamable HTTP methods present: `streamable_http_app`, `run_streamable_http_async` (also `sse_app`, `run_sse_async`, `run_stdio_async`).
- **Other pinned/installed runtime versions:** `fastapi==0.168.4`, `uvicorn==0.58.0`, `httpx==0.29.0`, `python-dotenv==1.2.4`, `pydantic==2.14.4`, `starlette==1.11.2`.

## Exact Next Step

1. Run `.venv/bin/garmin-hub sync --days 4` locally against your `.env` to verify real SQLite ingestion and `data/garmin.json` output.
2. Start Phase 2: FastAPI + `MCPServer` (`/mcp`, Streamable HTTP + `Bearer MCP_API_KEY`) + Docker Compose.
