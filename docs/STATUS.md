# Status — `garmin-hub`

**Active Phase:** Phase 4 Complete (offline verified) — ready for live `compare-llm` benchmark and Phase 5 backup/Obsidian hooks

## Milestones

| Phase | Scope | Status |
| :--- | :--- | :--- |
| 0 | Repo scaffold, `.venv`, SDK introspection, live API probe (14/14 ok) | Done (`9054562`) |
| 1 | Collector (nested `daily_summaries`), SQLite WAL (`raw_snapshots` + normalized), 3d rolling window, `analytics.py`, atomic `garmin.json`, CLI | Done (`1503377`) |
| 2 | Read-only MCP (`MCPServer` on `/mcp`, Streamable HTTP + `MCP_API_KEY`), FastAPI wrapper, `worker`, Docker Compose, architecture docs | Done (`ee0a1c4`) |
| 3 | Weight/floors/intensity minutes + proxy metrics (`Readiness est.`, `ACWR`) + vendored UI (`Chart.js` + `Alpine.js`, dark/light, responsive) + QA fixes + Activities range selector | Done (`c36cb1e`) |
| 4 | Provider-agnostic LLM daily brief (`openrouter`, `deepseek`, `openai`, `ollama`, `openai_compatible`, `gemini`) + `analyze` & `compare-llm` CLI + worker daily gate | Done (offline verified) |
| 5 | Automated `sqlite3 .backup` to NAS, optional `03_Health_Medical/Garmin_Trends.md` export, travel context hook | Pending |

## Key Verification Findings

- **Phase 1 live sync (verified locally against Personal API):** `garmin-hub sync --days 4` returned `daily_rows=4`, `vo2_rows=6`, `activity_rows=5`, `raw_rows=9`, `warnings=[]`; produced `data/garmin.sqlite` (176 KB) and `data/garmin.json` (11.6 KB, `schema_version=1`, `stale=false`).
- **Nested `daily_summaries` schema:** Personal API nests daily fields under `calories.burnedActive`, `stress.avgLevel`, `heartRate.{resting,min,max}Value`, `bodyBattery.{max,min,latest,charged,drained}Value`, `movement.steps`, and `pulseOx.avgValue`; fixed in `collector.py` using `_first_not_none` to preserve valid zero values (commit `1503377`).
- **Phase 2 offline integration tests:** `14/14 OK` (`0.113s`) covering REST endpoints, fail-closed `503`/`401` Bearer auth on `/mcp`, `initialize`, `tools/list` (all 8 `garmin_*` tools), and `tools/call`.
- **Phase 3 UI & QA fixes (committed through `c36cb1e`):** vendored `Chart.js 4.4.8` + `Alpine.js 3.14.8` dashboard (zero external CDNs), dark/light theme fix, full calendar X-axis with honest gaps, range-accurate Steps average, ACWR `<14d` empty state, Activities enrichment + `7d/30d/90d/All` selector, live freshness ticker, `/favicon.ico`, and accessibility semantics.
- **Phase 4 offline verification:** `28/28 OK` (`0.106s`) + `node --check src/garmin_hub/static/app.js` exit `0`; covers PII-free LLM context (excludes activity names and GPS), OpenRouter (`usage.cost`) / DeepSeek / Gemini adapters via `httpx.MockTransport`, error logging in `llm_runs`, `compare-llm` (`save=False` side-effect-free), `analyze --dry-run`, worker daily gate (`LLM_DAILY_HOUR` + `last_llm_brief_date`), and `/api/briefs` token fields.

## Key Decisions & Open Choices

- **LLM model not locked yet:** benchmark cost vs. quality on real local metrics via `compare-llm` (e.g. DeepSeek / OpenRouter / GPT-4.1-mini / Gemini / Ollama) before picking the daily default; `LLM_PROVIDER=none` stays safe by default until decided.
- **Local runtime vs. target host:** Docker/Colima are not installed on this Mac, so local runs use `.venv/bin/garmin-hub serve --host 127.0.0.1 --port 8080`. Target always-on deployment is HP ProDesk 600 G6 Mini (`docker compose up -d --build` + `tailscale serve`).
- **Privacy invariant:** prompts contain only compact numeric/enum deltas and `effort_tag` — never activity `name`, GPS coordinates, or user identifiers.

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

1. Restart the running `garmin-hub serve` process (if active on port `8080`) so `/api/briefs` returns `input_tokens`/`output_tokens` and `/favicon.ico` serves cleanly.
2. *(Optional)* Backfill history so `ACWR` (`>=14d`) and LLM deltas have a full baseline:
   ```bash
   cd /Users/romanstrijac/Developer/personal-hub/garmin-hub
   .venv/bin/garmin-hub backfill --days 30   # or --days 90
   ```
3. Preview the compact PII-free prompt and estimated token count offline (no API key needed):
   ```bash
   .venv/bin/garmin-hub analyze --dry-run --window-days 14 --language ru
   ```
4. Add provider key(s) (`OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, and/or `GEMINI_API_KEY`) to your **existing** `.env` (never overwrite `.env`), then benchmark candidate models on the identical prompt (`--save` persists rows into `llm_runs`; `--json` outputs full payloads):
   ```bash
   .venv/bin/garmin-hub compare-llm \
     --models "openrouter:deepseek/deepseek-chat,openrouter:openai/gpt-4.1-mini,gemini:gemini-2.5-flash" \
     --window-days 14 --language ru
   ```
   *(For local Ollama without a key, include `ollama:llama3.1:8b`.)*
5. Lock in the winner in `.env` (`LLM_PROVIDER`, `LLM_MODEL`, `LLM_LANGUAGE=ru`, `LLM_DAILY_HOUR=7`), run a live check, and verify the brief appears in the `AI Coach` tab:
   ```bash
   .venv/bin/garmin-hub analyze --window-days 14
   ```
6. **Phase 5 (next milestone):** automated `sqlite3 .backup` to NAS, optional read-only `03_Health_Medical/Garmin_Trends.md` Obsidian export, optional travel context hook from `gmail-knowledge-db-dotnet`, and HP ProDesk 600 G6 Mini Docker + Tailscale + Hermes MCP cutover from `garminmcp.com`.
