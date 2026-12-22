# garmin-hub

Self-hosted Garmin Connect Personal API hub inside Tailscale: single-client collector, SQLite archive, atomic `garmin.json` snapshot, web dashboard, LLM daily brief, and local read-only MCP server for Hermes Agent.

## Setup (Phase 0)

```bash
cp .env.template .env
# Edit .env and set GARMIN_API_KEY and GARMIN_API_KEY_EXPIRES_AT
```

## Probe Commands

```bash
# Offline: inspect installed garmin-connect-personal-api-python & mcp APIs
.venv/bin/garmin-hub probe --list-methods

# Live (requires GARMIN_API_KEY in .env): prints structural metadata only (no PII)
.venv/bin/garmin-hub probe --days 2
```

## Tests (Offline)

```bash
.venv/bin/python -m unittest discover -s tests -v
```
