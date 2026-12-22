# Status — `garmin-hub`

**Active Phase:** Phase 3 Complete (offline verified) — ready for live browser check, backfill, and Phase 4 LLM brief

## Milestones

| Phase | Scope | Status |
| :--- | :--- | :--- |
| 0 | Repo scaffold, `.venv`, SDK introspection, live API probe (14/14 ok) | Done (`9054562`) |
| 1 | Collector (nested `daily_summaries`), SQLite WAL (`raw_snapshots` + normalized), 3d rolling window, `analytics.py`, atomic `garmin.json`, CLI | Done (`1503377`) |
| 2 | Read-only MCP (`MCPServer` on `/mcp`, Streamable HTTP + `MCP_API_KEY`), FastAPI wrapper, `worker`, Docker Compose, architecture docs | Done (`ee0a1c4`) |
| 3 | Weight/floors/intensity minutes + proxy metrics (`Readiness est.`, `ACWR`) + vendored UI (`Chart.js` + `Alpine.js`, dark/light, responsive) | Done (offline verified) |
| 4 | Provider-agnostic LLM daily brief + `compare-llm` benchmark CLI | Pending |
| 5 | Automated `sqlite3 .backup` to NAS, optional `03_Health_Medical/Garmin_Trends.md` export, travel context hook | Pending |

## Key Verification Findings

- **Phase 1 live sync (verified locally against Personal API):** `garmin-hub sync --days 4` returned `daily_rows=4`, `vo2_rows=6`, `activity_rows=5`, `raw_rows=9`, `warnings=[]`; produced `data/garmin.sqlite` (176 KB) and `data/garmin.json` (11.6 KB, `schema_version=1`, `stale=false`).
- **Nested `daily_summaries` schema:** Personal API nests daily fields under `calories.burnedActive`, `stress.avgLevel`, `heartRate.{resting,min,max}Value`, `bodyBattery.{max,min,latest,charged,drained}Value`, `movement.steps`, and `pulseOx.avgValue`; fixed in `collector.py` using `_first_not_none` to preserve valid zero values (commit `1503377`).
- **Phase 2 offline integration tests:** `14/14 OK` (`0.113s`) covering REST endpoints, fail-closed `503`/`401` Bearer auth on `/mcp`, `initialize`, `tools/list` (all 8 `garmin_*` tools), and `tools/call`.

## Discovered SDK Surface (Phase 0)

- **`garmin-connect-personal-api-python==1.1.0`** (module: `garmin_personal_api`)
  - `PersonalApiAuthenticator(timeout=30.0, session=None, bearer_token_cache_file=~/.config/garmin/connect-personal-api-bearer-token.json, clock=time)` -> `.obtain_token(api_key, *, force_refresh=False) -> BearerToken(access_token, expires_at)` (context manager).
  - `GarminPersonalApiClient(bearer_token, *, timeout=30.0, session=None, activity_types_cache_ttl=172800)` (context manager), plus `.update_bearer_token(bearer_token)`.
  - Key read methods: `get_daily_summaries`, `get_daily_steps`, `get_daily_stress`, `get_daily_body_battery`, `get_daily_heart_rate`, `get_daily_sleep`, `get_daily_sleep_summaries`, `get_daily_hrv`, `get_daily_hrv_summaries`, `get_daily_spo2`, `get_daily_vo2_max`, `get_fitness_age`, `get_weight_measurements`, `get_wellness_activity_summaries`, `search_activities`, `get_activity`, `get_activity_workouts`, `get_activity_types`, `get_heart_rate_zones`, `get_user_profile_settings`.
  - Error classes: `GarminPersonalApiError`, `HttpError`.
  - Bearer token cache path is overridden to `DATA_DIR/garmin_bearer_token.json` so the cached JWT stays on the mounted Docker volume.
- **`mcp==2.4.0`**
  - Breaking v2 rename: `FastMCP` is now `MCPServer` (`from mcp.server.mcpserver import MCPServer`); `mcp.server.fastmcp` does not exist in v2.
  - Streamable HTTP methods present: `streamable_http_app`, `run_streamable_http_async` (also `sse_app`, `run_sse_async`, `run_stdio_async`).
- **Other pinned/installed runtime versions:** `fastapi==0.168.4`, `uvicorn==0.58.0`, `httpx==0.29.0`, `python-dotenv==1.2.4`, `pydantic==2.14.4`, `starlette==1.11.2`.

## Exact Next Step

1. Optional: run `.venv/bin/garmin-hub backfill --days 30` (or `sync --days 4`) to populate `weight_kg`, `floors_ascended`, and `intensity_*` history.
2. Start locally via `.venv/bin/garmin-hub serve --host 127.0.0.1 --port 8080` and inspect `http://127.0.0.1:8080/` on desktop and mobile.
3. Start Phase 4: provider-agnostic LLM daily brief + `compare-llm` benchmark CLI.
