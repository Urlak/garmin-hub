# Garmin Hub

Garmin Hub is a personal health and training dashboard that runs privately on your own computer (macOS or Windows) using your official Garmin Connect Personal API key. See your sleep, recovery, heart rate variability, VO2 max norms, weight trends, and workouts in one fast dark/light interface — with an optional daily AI coach summary.

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Local-first](https://img.shields.io/badge/storage-local%20SQLite-0f766e)

## Getting Started

First, create your **Garmin Personal API key** (takes about 1 minute):

1. Open [Garmin Connect → Personal API Token](https://connect.garmin.com/app/settings/personalApiToken) (see Garmin's [Personal API docs](https://developer.garmin.com/gc-developer-program/personal/personal-api)).
2. Generate a read-only Personal API key (valid for up to 365 days) and copy it somewhere safe.
3. Optionally note the expiration date so you can add `GARMIN_API_KEY_EXPIRES_AT=YYYY-MM-DD` to `.env` for a 30-day reminder on the dashboard.

Then pick **Option A** (do it yourself) or **Option B** (let an AI coding agent set it up for you):

---

### Option A — Manual Installation (macOS & Windows)

1. **Install [`uv`](https://docs.astral.sh/uv/getting-started/installation/)** (it automatically downloads Python and everything Garmin Hub needs):
   - **macOS / Linux (Terminal):**
     ```bash
     curl -LsSf https://astral.sh/uv/install.sh | sh
     ```
     *(or `brew install uv`)*
   - **Windows (PowerShell):**
     ```powershell
     powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
     ```
   Close and reopen your terminal after installing `uv`.

2. **Download Garmin Hub and create your `.env` config file:**
   - **macOS / Linux (Terminal):**
     ```bash
     git clone https://github.com/Urlak/garmin-hub.git
     cd garmin-hub
     cp .env.template .env
     ```
   - **Windows (PowerShell):**
     ```powershell
     git clone https://github.com/Urlak/garmin-hub.git
     cd garmin-hub
     Copy-Item .env.template .env
     ```

3. **Add your Garmin API key:**
   Open `.env` in any text editor (TextEdit, Notepad, VS Code) and paste your key right after `GARMIN_API_KEY=`. Everything else in `.env` is optional.

4. **Start Garmin Hub:**
   ```bash
   uv run garmin-hub serve
   ```

5. **Open the dashboard:**
   Visit **`http://127.0.0.1:8080`** in your browser.

On your first start, Garmin Hub automatically imports your last **30 days** of Garmin history. After that, it refreshes every 60 minutes (or whenever you click **Sync** in the header).

---

### Option B — Install with an AI Agent

If you use **Claude Code**, **Antigravity**, **Cursor**, or another AI coding agent, keep your Garmin Personal API key ready (do **not** paste it into chat) and give your agent this prompt:

```text
Install and run Garmin Hub from https://github.com/Urlak/garmin-hub on my computer:
1. Check if `git` and `uv` are installed (ask before installing anything missing).
2. Clone https://github.com/Urlak/garmin-hub.git into a local `garmin-hub` folder and cd into it.
3. Copy `.env.template` to `.env` if `.env` does not exist yet.
4. Stop and tell me where `.env` is so I can paste my `GARMIN_API_KEY` (and any optional settings) directly into `.env` — do not ask me to paste keys in chat.
5. Once I confirm `.env` is saved, run `uv run garmin-hub serve`, verify `http://127.0.0.1:8080/health` responds, and give me the link `http://127.0.0.1:8080` to open in my browser.
```

---

## Screenshots

> All screenshots below use 100% synthetic demo data.

| Today Dashboard | VO2 Max Norms Scale |
| :---: | :---: |
| ![Today dashboard](docs/screenshots/today.png) | ![VO2 max norms scale](docs/screenshots/vo2.png) |
| **Insights & Morning Brief** | **Activities & HR Zones** |
| ![Insights tab](docs/screenshots/insights.png) | ![Activities tab](docs/screenshots/activities.png) |

## Your Data & Privacy

- **Stored on your computer:** All data downloaded from Garmin lives inside the local `./data/` folder (`garmin.sqlite` and `garmin.json`). There is no Garmin Hub cloud account, no analytics, and no external CDNs — even the charts and scripts are bundled locally.
- **If you turn on the Daily AI Brief:** It is **off by default** (`LLM_PROVIDER=none`). When enabled, Garmin Hub sends only compact numeric summaries and trends (such as sleep duration, heart rate variability change, readiness score, and training load) to the AI provider you choose — **never** your name, email, birth date, workout titles, or GPS coordinates. You can also run a local model with **Ollama** so nothing leaves your computer.

## Optional Features

### Daily AI Brief

Turn on a short, plain-English daily summary by setting these in `.env`:

- `LLM_PROVIDER` — `openrouter`, `deepseek`, `openai`, `gemini`, `ollama`, or `openai_compatible` (leave as `none` to disable).
- `LLM_MODEL` — the model name for your chosen provider.
- `LLM_API_KEY` (or provider-specific `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`; not needed for `ollama`).
- `LLM_LANGUAGE` — output language (default: `en`).

When enabled, briefs run automatically after a sync once last night's sleep arrives (with a noon fallback if you didn't wear your watch overnight), after each new workout finishes (≥12m delay), or whenever a today's training session does not yet have a saved review — with no hard daily cap. Past training cards in **Activities** keep their saved **AI review** behind a toggle button and offer **Generate AI review** for any earlier session.

### Profile Overrides

Garmin Hub automatically reads your gender, age, and height from Garmin Connect for VO2 max norms and BMI target calculations. If those fields are missing in your Garmin profile, you can optionally set them in `.env`:

- `USER_GENDER` — `male` or `female`
- `USER_BIRTH_YEAR` — 4-digit year (`YYYY`)
- `USER_HEIGHT_CM` — height in centimeters

### Read-Only MCP (`/mcp`)

Leave `MCP_API_KEY` blank in `.env` to keep `/mcp` disabled (returns `503`).

`MCP_API_KEY` is **your own locally generated shared secret** (not issued by Garmin) that protects `/mcp` so only your AI/MCP client can query your local data. Generate one with:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Paste the result into `.env` as `MCP_API_KEY=<value>`, then connect your MCP client (e.g. Claude, Cursor, or any Streamable HTTP MCP client):

- **URL:** `http://127.0.0.1:8080/mcp` (or `https://<your-tailnet-host>/mcp` via Tailscale)
- **Transport:** Streamable HTTP (`stateless_http=True`, `json_response=True`)
- **Header:** `Authorization: Bearer <MCP_API_KEY>`

---

## Advanced

### Docker + Tailscale (for NAS & Always-On Servers)

Docker is optional — it is only needed if you want to run Garmin Hub 24/7 on a server or NAS. `docker-compose.yml` runs a single container (`web`, bound to `127.0.0.1:8080`) with `./data:/app/data`:

```bash
docker compose up -d --build
tailscale serve --bg http://127.0.0.1:8080
```

### CLI Commands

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

### HTTP Endpoints & MCP Tools

- **REST & UI:** `GET /` (responsive dark/light dashboard), `GET /health`, `GET /garmin.json` (`Cache-Control: no-store`), `GET /api/trends?days=30`, `GET /api/activities?days=90`, `GET /api/briefs?limit=14`, `POST /api/sync`.
- **MCP (`POST /mcp`, read-only, Bearer auth):** `garmin_get_overview`, `garmin_get_daily_metrics`, `garmin_get_sleep`, `garmin_get_recovery`, `garmin_get_vo2_max`, `garmin_list_activities`, `garmin_get_trends`, `garmin_get_llm_briefs`, `garmin_get_system_status`.

### Architecture, Status & Development

- **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Status & roadmap:** [docs/STATUS.md](docs/STATUS.md)

```bash
# Run offline unit & integration tests
uv run python -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
