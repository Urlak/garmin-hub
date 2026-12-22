"""Runtime configuration loaded explicitly at entrypoints."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    garmin_api_key: str
    garmin_api_key_expires_at: str
    mcp_api_key: str
    data_dir: Path
    sync_interval_minutes: int
    llm_provider: str
    llm_model: str
    llm_api_key: str
    llm_base_url: str
    llm_language: str = "en"
    llm_daily_hour: int = 7


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from optional .env file and current environment."""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        load_dotenv(override=False)

    raw_interval = os.environ.get("SYNC_INTERVAL_MINUTES", "60").strip()
    try:
        sync_interval = int(raw_interval)
    except ValueError as exc:
        raise ValueError(f"SYNC_INTERVAL_MINUTES must be an integer, got {raw_interval!r}") from exc
    if sync_interval <= 0:
        raise ValueError(f"SYNC_INTERVAL_MINUTES must be > 0, got {sync_interval}")

    raw_daily_hour = os.environ.get("LLM_DAILY_HOUR", "7").strip()
    try:
        llm_daily_hour = int(raw_daily_hour)
    except ValueError as exc:
        raise ValueError(f"LLM_DAILY_HOUR must be an integer (0..23), got {raw_daily_hour!r}") from exc
    if not (0 <= llm_daily_hour <= 23):
        raise ValueError(f"LLM_DAILY_HOUR must be between 0 and 23, got {llm_daily_hour}")

    return Settings(
        garmin_api_key=os.environ.get("GARMIN_API_KEY", "").strip(),
        garmin_api_key_expires_at=os.environ.get("GARMIN_API_KEY_EXPIRES_AT", "").strip(),
        mcp_api_key=os.environ.get("MCP_API_KEY", "").strip(),
        data_dir=Path(os.environ.get("DATA_DIR", "./data").strip() or "./data"),
        sync_interval_minutes=sync_interval,
        llm_provider=os.environ.get("LLM_PROVIDER", "none").strip() or "none",
        llm_model=os.environ.get("LLM_MODEL", "").strip(),
        llm_api_key=os.environ.get("LLM_API_KEY", "").strip(),
        llm_base_url=os.environ.get("LLM_BASE_URL", "").strip(),
        llm_language=os.environ.get("LLM_LANGUAGE", "en").strip() or "en",
        llm_daily_hour=llm_daily_hour,
    )


def require_garmin_api_key(settings: Settings) -> str:
    """Fail fast when GARMIN_API_KEY is missing."""
    if not settings.garmin_api_key:
        raise ValueError(
            "GARMIN_API_KEY is not set. Add it to .env (see .env.template) or export it in the environment."
        )
    return settings.garmin_api_key
