# Status — `garmin-hub`

**Active Phase:** Extended Analytics Phases 1–5 + UI Complete (committed & pushed) — optional Fitbod CSV integration & Phase 5 NAS backup/Obsidian export next

## Milestones

| Phase | Scope | Status |
| :--- | :--- | :--- |
| 0 | Repo scaffold, `.venv`, SDK introspection, live API probe (14/14 ok) | Done (`9054562`) |
| 1 | Collector (nested `daily_summaries`), SQLite WAL (`raw_snapshots` + normalized), 3d rolling window, `analytics.py`, atomic `garmin.json`, CLI | Done (`1503377`) |
| 2 | Read-only MCP (`MCPServer` on `/mcp`, Streamable HTTP + `MCP_API_KEY`), FastAPI wrapper, `worker`, Docker Compose, architecture docs | Done (`ee0a1c4`) |
| 3 | Weight/floors/intensity minutes + proxy metrics (`Readiness est.`, `ACWR`) + vendored UI (`Chart.js` + `Alpine.js`, dark/light, responsive) + QA fixes + Activities range selector | Done (`c36cb1e`) |
| 4 | Provider-agnostic LLM daily brief (`openrouter`, `deepseek`, `openai`, `ollama`, `openai_compatible`, `gemini`) + `analyze` & `compare-llm` CLI + worker daily gate | Done (live verified: OpenRouter benchmark of 5 flash models + `analyze` brief) |
| 4b | Extended analytics backend (Phases 1–5, UI untouched): schema +9 cols & offline reparse (`41a25ae`), PMC CTL/ATL/TSB + TRIMP + RE/GAP/VAM/estimated watch strength (`30409ee`), TDEE + weight ETA + Sleep Coach drivers + BB event summary (`761029d`), nocturnal HR Dip % & Nadir + 90d HR backfill (`8633e72`), snapshot/API/MCP/LLM wiring | Done (44/44 tests OK) |
| 5 | Automated `sqlite3 .backup` to NAS, optional `03_Health_Medical/Garmin_Trends.md` export, travel context hook | Pending |

## Key Verification Findings

- **Phase 1 live sync (verified locally against Personal API):** `garmin-hub sync --days 4` returned `daily_rows=4`, `vo2_rows=6`, `activity_rows=5`, `raw_rows=9`, `warnings=[]`; produced `data/garmin.sqlite` (176 KB) and `data/garmin.json` (11.6 KB, `schema_version=1`, `stale=false`).
- **Nested `daily_summaries` schema:** Personal API nests daily fields under `calories.burnedActive`, `stress.avgLevel`, `heartRate.{resting,min,max}Value`, `bodyBattery.{max,min,latest,charged,drained}Value`, `movement.steps`, and `pulseOx.avgValue`; fixed in `collector.py` using `_first_not_none` to preserve valid zero values (commit `1503377`).
- **Phase 2 offline integration tests (at Phase 2; full suite is now 28 tests):** `14/14 OK` (`0.113s`) covering REST endpoints, fail-closed `503`/`401` Bearer auth on `/mcp`, `initialize`, `tools/list` (all 8 `garmin_*` tools), and `tools/call`.
- **Phase 3 UI & QA fixes (committed through `c36cb1e`):** vendored `Chart.js 4.4.8` + `Alpine.js 3.14.8` dashboard (zero external CDNs), dark/light theme fix, full calendar X-axis with honest gaps, range-accurate Steps average, ACWR `<14d` empty state, Activities enrichment + `7d/30d/90d/All` selector, live freshness ticker, `/favicon.ico`, and accessibility semantics.
- **Phase 4 offline verification:** `28/28 OK` (`0.106s`) + `node --check src/garmin_hub/static/app.js` exit `0`; covers PII-free LLM context (excludes activity names and GPS), OpenRouter (`usage.cost`) / DeepSeek / Gemini adapters via `httpx.MockTransport`, error logging in `llm_runs`, `compare-llm` (`save=False` side-effect-free), `analyze --dry-run`, worker daily gate (`LLM_DAILY_HOUR` + `last_llm_brief_date`), and `/api/briefs` token fields.
- **Health Insights & `Insights` tab (2026-12-22):** migrated `daily_metrics` (+15 nullable columns for Sleep Coach, HRV corridor, respiration, SpO2 min, stress proportions, `floors_goal`), added `reparse_all_from_raw()` (`garmin-hub snapshot --reparse`), optional `get_effective_weight_goals` & `get_heart_rate_zones` sync hooks, deterministic `Health Signals` / `Sleep Intelligence` / `Weight EMA & Goal` / `Fitness Age levers` / `Cardio & Load Quality` wired into `garmin.json`, `/api/trends`, `llm.py` context, and MCP (`overview`/`sleep`/`recovery`). Merged `AI Coach` into the 3rd tab **`Insights`** (`Today · Activities · Insights`) and upgraded `Today` HRV (corridor band), `Weight` (goal line + EMA/pace), and `Floors` (dynamic goal) charts.
- **Human-readable UX & visual goal/range upgrades (2026-12-22):** added `format_minutes_hm()`, numeric range metadata on `health_signals`, `sleep_debt_nights`, `start_kg`/`progress_pct` + `compute_daily_weight_ema_series()` wired into `garmin.json` and `/api/trends`; pre-formatted LLM context in human units (`Xh Ym`, `~X.X nights`) with `whats_off` + `likely_causes` schema and regex safeguard against raw `>=180 min` dumps; upgraded Chart.js `referenceOverlay` plugin (labeled dashed goal/norm lines, green shaded ACWR `0.8–1.3` band, Y-axis auto-scaling, smoothed Weight EMA curve, Weight goal progress bar), fixed blank initial Steps chart render (`requestAnimationFrame` + computed visibility check), and refactored hierarchy across `Insights` (3 measured-fact pills, collapsed reasons, informative 2×2 tiles, single 2-segment Easy/Hard bar in `Cardio Mix`, clear `High stress (7d)` / `Rest` labels), `Today` (`Last sync · ...`, `Rest HR` numeric tile without fake ring, `Health Trends` with 30d SVG sparklines, `10.1k auto` / `Auto Goal`, partial-today bar styling + legend, wrapping `Summary ▼` strip), and `Activities` (single Easy/Hard bar on cards, granular Z1–Z5 moved into details). Offline verification: `30/30 OK` (`0.123s`) + `node --check app.js` exit `0`. Live refresh: `garmin-hub analyze` `run_id=9` (`$0.00061`, `6939ms`) + snapshot rebuilt + local `serve` running `?v=5`.
- **Extended analytics Phases 1–5 (2026-12-23):** implemented without touching `static/` UI so UI layout can be planned separately. Added 9 nullable `daily_metrics` columns (`total_kcal`, `resting_kcal`, `wear_hours` clamped `0..24`, `sleep_need_factors_json`, `sleep_score_qualifiers_json`, `bb_events_json`, `hr_dip_pct`, `hr_nadir_ts`, `hr_nadir_offset_pct`), TrainingPeaks-style PMC (`CTL`/`ATL`/entering-day `TSB`/`Ramp Rate` + TRIMP fallback), Strava-like `relative_effort`, `net_active_kcal`, `gap_distance_m`, `vam_m_per_h`, strictly informational `watch_strength_summary` (never sent to LLM), completed-day TDEE + weight ETA, late-sync sleep fallback + Sleep Coach drivers/qualifiers, 7d Body Battery event drivers, and timezone-aligned nocturnal HR Dip % & rolling-median HR Nadir. Backfilled 90d intraday HR (`raw daily_heart_rate`: **85/90 days**, 5 hit HTTP 429; **82 days** with `hr_dip_pct`, avg `17.5%`, **83 days** with `hr_nadir_ts`). Verified `44/44 OK` (`0.163s`), `garmin-hub snapshot --reparse`, and `analyze --dry-run` (zero PII, zero `watch_strength_summary` in LLM context).
- **Extended analytics UI (2026-12-23):** updated `static/index.html` (`?v=6`/`?v=7`), `app.js`, and `app.css` strictly following plain-English progressive disclosure: `Training Form` / `ACWR` toggle & dual Fitness (42d) / Fatigue (7d) curve, `Weight` daily burn (completed days) & honest `Goal ETA`, `Body Battery` 7d energy drivers strip, `Sleep` stale-night label + need-change drivers + weak-component chips + HR minimum timing, `Health Signals` 6th signal (`Overnight HR Drop`) with dynamic `Show all 6`, `Cardio Mix` 7d energy drivers, and expanded `Activities` details (`Effort score`, `Net workout kcal`, `Flat-equiv. dist.`, `Climb rate`, dashed approximate `Watch estimate` for strength).

## Key Decisions & Open Choices

- **LLM default locked (2026-12-22):** `LLM_PROVIDER=openrouter`, `LLM_MODEL=deepseek/deepseek-v4.1-flash-1214`, `LLM_LANGUAGE=en`, `LLM_DAILY_HOUR=7`, `OPENROUTER_API_KEY` in `.env` (`600`). Live `compare-llm` on 5 flash models (all ok, ~$0.004 total): DeepSeek v4.1 Flash 1214 — cheapest ($0.00022) + accurate numeric deltas; `z-ai/glm-5.3-flash` — richest watch-outs (HRV 3-day trend, sleep debt, stale weight), kept as future candidate; `google/gemini-3.1-flash-lite` — fastest (1.4s) but terse; `qwen/qwen3.8-flash` — slowest (27s) and verbose; `xiaomi/mimo-v2.6-flash` — decent, inconsistent units.
- **Future idea — dual-model brief:** combine two models (DeepSeek v4.1 Flash + GLM-5.3 Flash) e.g. `compare-llm` on the same prompt with a merge/selection step; GLM-5.3-flash left as candidate. Not implemented yet.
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

Done on 2026-12-23: Extended Analytics Phases 1–5 + plain-English UI updates implemented, verified, committed, and pushed.

Remaining:

1. Optional future Phase 6: Fitbod CSV import (`fitbod_sets`) for accurate strength volume/tonnage/1RM joined with Garmin physiology by `date_iso`.
2. Run the `worker` process continuously (sync hourly + daily LLM gate at `LLM_DAILY_HOUR=7`) so briefs are generated automatically.
3. **Ops Phase 5:** automated `sqlite3 .backup` to NAS, optional read-only `03_Health_Medical/Garmin_Trends.md` Obsidian export, optional travel context hook from `gmail-knowledge-db-dotnet`, and HP ProDesk 600 G6 Mini Docker + Tailscale + Hermes MCP cutover from `garminmcp.com`.
