"""Runtime configuration loaded explicitly at entrypoints."""

from __future__ import annotations

import datetime as dt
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
    user_height_cm: float | None = None
    user_birth_year: int | None = None
    user_gender: str | None = None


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

    raw_height = os.environ.get("USER_HEIGHT_CM", "").strip()
    user_height_cm: float | None = None
    if raw_height:
        try:
            height_val = float(raw_height)
        except ValueError as exc:
            raise ValueError(f"USER_HEIGHT_CM must be a number (50..260), got {raw_height!r}") from exc
        if not (50.0 <= height_val <= 260.0):
            raise ValueError(f"USER_HEIGHT_CM must be between 50 and 260, got {height_val}")
        user_height_cm = round(height_val, 1)

    raw_birth_year = os.environ.get("USER_BIRTH_YEAR", "").strip()
    user_birth_year: int | None = None
    if raw_birth_year:
        max_year = dt.date.today().year
        try:
            year_val = int(raw_birth_year)
        except ValueError as exc:
            raise ValueError(f"USER_BIRTH_YEAR must be a 4-digit year (1900..{max_year}), got {raw_birth_year!r}") from exc
        if not (1900 <= year_val <= max_year):
            raise ValueError(f"USER_BIRTH_YEAR must be between 1900 and {max_year}, got {year_val}")
        user_birth_year = year_val

    raw_gender = os.environ.get("USER_GENDER", "").strip().lower()
    user_gender: str | None = None
    if raw_gender:
        if raw_gender not in ("male", "female"):
            raise ValueError(f"USER_GENDER must be 'male' or 'female', got {raw_gender!r}")
        user_gender = raw_gender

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
        user_height_cm=user_height_cm,
        user_birth_year=user_birth_year,
        user_gender=user_gender,
    )


def require_garmin_api_key(settings: Settings) -> str:
    """Fail fast when GARMIN_API_KEY is missing."""
    if not settings.garmin_api_key:
        raise ValueError(
            "GARMIN_API_KEY is not set. Add it to .env (see .env.template) or export it in the environment."
        )
    return settings.garmin_api_key
