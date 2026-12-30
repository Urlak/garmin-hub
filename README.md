# Garmin Hub

Garmin Hub is a personal health and training dashboard that runs privately on your own computer (macOS, Windows, or Linux) using your official Garmin Connect Personal API key. See your sleep, recovery, heart rate variability, VO2 max norms, weight trends, and workouts in one fast dark/light interface — with optional daily AI coaching summaries.

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Local-first](https://img.shields.io/badge/storage-local%20SQLite-0f766e)

- **Local-first & private:** Your data is stored in a local SQLite database (`./data/garmin.sqlite`). No Garmin Hub cloud account, no analytics, and no external CDNs.
- **Complete daily & training view:** Track sleep, HRV, Body Battery, readiness, VO2 max norms, weight and BMI trends, and workouts with heart rate zones.
- **Optional AI & MCP:** Add a Daily AI Brief (cloud provider or local Ollama) and connect AI assistants through a read-only MCP endpoint whenever you're ready.

### Screenshots

> All screenshots below use 100% synthetic demo data.

| Today Dashboard | VO2 Max Norms Scale |
| :---: | :---: |
| ![Today dashboard](docs/screenshots/today.png) | ![VO2 max norms scale](docs/screenshots/vo2.png) |
| **Insights & Morning Brief** | **Activities & HR Zones** |
| ![Insights tab](docs/screenshots/insights.png) | ![Activities tab](docs/screenshots/activities.png) |

---

## Getting Started

All you need to get your dashboard running is a Garmin Personal API key.

### 1. Get your Garmin Personal API key

Takes about 1 minute:

1. Open [Garmin Connect → Personal API Token](https://connect.garmin.com/app/settings/personalApiToken) (see Garmin's [Personal API docs](https://developer.garmin.com/gc-developer-program/personal/personal-api)).
2. Generate a read-only Personal API key (valid for up to 365 days) and copy it somewhere safe.

### 2. Install and start Garmin Hub

Choose whichever setup path you prefer:

#### Recommended: Install with an AI Agent

If you use **Claude Code**, **Antigravity**, **Cursor**, or another AI coding agent, keep your Garmin Personal API key ready (do **not** paste it into chat) and give your agent this prompt:

```text
Install and run Garmin Hub from https://github.com/Urlak/garmin-hub on my computer:
1. Check if `git` and `uv` are installed (ask before installing anything missing).
2. Clone https://github.com/Urlak/garmin-hub.git into a local `garmin-hub` folder and cd into it.
3. Copy `.env.template` to `.env` if `.env` does not exist yet.
4. Open `.env` in my text editor (e.g. `open -e .env` on macOS or `notepad .env` on Windows) — or show me its exact path — and wait while I paste my `GARMIN_API_KEY` and save the file. Do not ask me to paste keys into chat.
5. Once I confirm `.env` is saved, run `uv run garmin-hub serve`, verify `http://127.0.0.1:8080/health` responds, and give me the link `http://127.0.0.1:8080` to open in my browser.
```

> **Tip:** You can talk to your AI agent naturally at any time — for example, *"Open `.env` for me"*, *"Check why Garmin Hub didn't start"*, or *"Restart Garmin Hub"*. Always paste secret keys directly into `.env`, never into chat.

#### Manual Installation (macOS & Windows)

1. **Install [`uv`](https://docs.astral.sh/uv/getting-started/installation/)** (it automatically downloads Python and everything Garmin Hub needs; you'll also need [`git`](https://git-scm.com/downloads)):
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

3. **Open `.env` and add your Garmin API key:**
   > On **macOS**, `.env` is a hidden file and won't show up in Finder by default. Press **`Cmd + Shift + .`** in Finder to reveal hidden files, or open it directly from your terminal:
   - **macOS:** `open -e .env`
   - **Windows (PowerShell):** `notepad .env`
   - **Any OS (VS Code):** `code .env`

   Paste your key right after `GARMIN_API_KEY=` and save the file.

4. **Start Garmin Hub:**
   ```bash
   uv run garmin-hub serve
   ```

### 3. Open your Dashboard

Visit **`http://127.0.0.1:8080`** in your browser.

On your first start, Garmin Hub automatically imports your last **30 days** of Garmin history. After that, it refreshes every 60 minutes (or whenever you click **Sync** in the header).

> **Everyday use:** Keep the terminal window open while using Garmin Hub. Press **`Ctrl+C`** to stop it. Next time, open your terminal inside the `garmin-hub` folder and run `uv run garmin-hub serve`.

---

## Recommended Setup

Your dashboard is already working. These recommended settings in `.env` help you get more out of Garmin Hub.

> **Quick tips for editing `.env`:**
> - **Opening `.env`:** On macOS `.env` is hidden in Finder — run `open -e .env` (macOS), `notepad .env` (Windows), press `Cmd + Shift + .` in Finder, or ask your AI agent *"Open `.env` for me"*.
> - **Check for `#`:** Lines starting with `#` are comments and are completely ignored. Remove any leading `#` on settings you want active.
> - **Restart to apply:** Save `.env`, stop Garmin Hub (`Ctrl+C`), and run `uv run garmin-hub serve` again (or ask your AI agent to restart it).

### Daily AI Brief

Turn on a plain-language morning summary of your sleep, recovery, and training load — plus automatic and on-demand coaching reviews on your workouts in **Activities**.

> **Important:** For cloud providers, you must fill in **all three** fields: `LLM_PROVIDER`, **`LLM_MODEL`** (there is no default model), and `LLM_API_KEY`.

**Example — Cloud provider (OpenRouter):**

```env
LLM_PROVIDER=openrouter
LLM_MODEL=deepseek/deepseek-chat
LLM_API_KEY=your-key-here
LLM_LANGUAGE=en
```

**Supported providers & example models:**

| `LLM_PROVIDER` | Example `LLM_MODEL` | API Key |
| :--- | :--- | :--- |
| `openrouter` | `deepseek/deepseek-chat` or `openai/gpt-4.1-mini` | `LLM_API_KEY` (or `OPENROUTER_API_KEY`) |
| `gemini` | `gemini-2.5-flash` | `LLM_API_KEY` (or `GEMINI_API_KEY`) |
| `deepseek` | `deepseek-chat` | `LLM_API_KEY` (or `DEEPSEEK_API_KEY`) |
| `openai` | `gpt-4.1-mini` | `LLM_API_KEY` (or `OPENAI_API_KEY`) |
| `ollama` | `llama3.1:8b` | None (runs locally) |
| `openai_compatible` | Your endpoint's model name | `LLM_API_KEY` + `LLM_BASE_URL` |

**Example — Local Ollama (no API key needed, data stays on your computer):**

```env
LLM_PROVIDER=ollama
LLM_MODEL=llama3.1:8b
LLM_LANGUAGE=en
```

- **`LLM_LANGUAGE`** controls the report language (default: `en`; for example `en`, `ru`, `de`).
- Provider-specific keys (`OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`) also work and are checked before `LLM_API_KEY` — remove the leading `#` on those lines if you use them.
- **Using an AI agent?** After pasting your API key directly into `.env`, you can say: *"I added my LLM key to `.env`, help me finish setting up Daily AI Brief and restart Garmin Hub."*

When enabled, briefs run automatically after a sync once last night's sleep arrives (with a noon fallback if you didn't wear your watch overnight), after each new workout finishes (≥12m delay), or whenever a today's training session does not yet have a saved review — with no hard daily cap. Past training cards in **Activities** keep their saved **AI review** behind a toggle button and offer **Generate AI review** for any earlier session.

### Personal Profile

Garmin Hub automatically reads your gender, age, and height from Garmin Connect for **VO2 Max norms** and **BMI target** calculations. Set these in `.env` if Garmin Connect doesn't provide them or your profile has missing or incorrect information:

```env
USER_GENDER=female
USER_BIRTH_YEAR=1990
USER_HEIGHT_CM=168
```

- `USER_GENDER` — `male` or `female`
- `USER_BIRTH_YEAR` — 4-digit year (`YYYY`)
- `USER_HEIGHT_CM` — height in centimeters (50–260)

*(If you copied `.env` from an older version of Garmin Hub, make sure these lines do **not** start with `#`, then save and restart.)*

### AI / MCP Integration

Connect external AI agents (such as Claude, Cursor, or any Streamable HTTP MCP client) to your local Garmin Hub data through the read-only `/mcp` endpoint. Leave `MCP_API_KEY` blank in `.env` to keep `/mcp` disabled (returns `503`).

`MCP_API_KEY` is **your own locally generated shared secret** (not issued by Garmin) so only your client can query your data. Generate one on macOS, Windows, or Linux with:

```bash
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Paste the result into `.env` as `MCP_API_KEY=<value>`, restart Garmin Hub, and configure your MCP client:

- **URL:** `http://127.0.0.1:8080/mcp` (or `https://<your-tailnet-host>/mcp` via Tailscale)
- **Transport:** Streamable HTTP (`stateless_http=True`, `json_response=True`)
- **Header:** `Authorization: Bearer <MCP_API_KEY>`

---

## Your Data & Privacy

- **Stored locally on your computer:** All data downloaded from Garmin lives inside `./data/` (`garmin.sqlite` and `garmin.json`). There is no Garmin Hub cloud account, no analytics, and no external CDNs — even Chart.js and Alpine.js are bundled locally.
- **API key security:** Your read-only `GARMIN_API_KEY` stays in your local `.env` file (which is excluded from git). You can also add `GARMIN_API_KEY_EXPIRES_AT=YYYY-MM-DD` to `.env` to see a 30-day renewal reminder on the dashboard before the key expires. Never paste API keys into AI chats.
- **Daily AI Brief data sharing:** Off by default (`LLM_PROVIDER=none`). When enabled with a cloud provider, Garmin Hub sends only compact numeric summaries and trends (such as sleep duration, heart rate variability change, readiness score, and training load) — **never** your name, email, birth date, workout titles, or GPS coordinates. With local **Ollama**, nothing leaves your computer.
- **Read-only MCP security:** `/mcp` is strictly read-only and fails closed (`503` if `MCP_API_KEY` is unset, `401` on missing or invalid `Authorization: Bearer` tokens).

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

- **REST & UI:** `GET /` (responsive dark/light dashboard), `GET /health`, `GET /garmin.json` (`Cache-Control: no-store`), `GET /api/trends?days=30`, `GET /api/activities?days=90`, `GET /api/briefs?limit=14`, `POST /api/sync`, `POST /api/brief` (optional `?activity_id=<id>` for a single workout review).
- **MCP (`POST /mcp`, read-only, Bearer auth):** `garmin_get_overview`, `garmin_get_daily_metrics`, `garmin_get_sleep`, `garmin_get_recovery`, `garmin_get_vo2_max`, `garmin_list_activities`, `garmin_get_activity_details`, `garmin_get_trends`, `garmin_get_llm_briefs`, `garmin_get_system_status`, `garmin_get_year_review`.

### Architecture, Status & Development

- **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Status & roadmap:** [docs/STATUS.md](docs/STATUS.md)

```bash
# Run offline unit & integration tests
uv run python -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
