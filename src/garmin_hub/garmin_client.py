"""Resilient wrapper around garmin-connect-personal-api-python with 401 refresh and 429 backoff."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator
from garmin_personal_api.errors import HttpError

T = TypeVar("T")
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class GarminClientWrapper:
    """Single-client wrapper handling Bearer JWT refresh (401) and retry/backoff (429/5xx)."""

    def __init__(
        self,
        api_key: str,
        *,
        token_cache_file: Path,
        auth: Any | None = None,
        client: Any | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_retries: int = 3,
        base_backoff_s: float = 1.0,
    ) -> None:
        self._api_key = api_key
        self._token_cache_file = token_cache_file
        self._auth = auth
        self._client = client
        self._owns_auth = auth is None
        self._owns_client = client is None
        self._sleep_fn = sleep_fn
        self._max_retries = max_retries
        self._base_backoff_s = base_backoff_s

    def __enter__(self) -> GarminClientWrapper:
        if self._auth is None:
            self._token_cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._auth = PersonalApiAuthenticator(bearer_token_cache_file=self._token_cache_file)
        if self._client is None:
            token = self._auth.obtain_token(self._api_key)
            self._client = GarminPersonalApiClient(token.access_token)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._owns_client and self._client is not None and hasattr(self._client, "close"):
            self._client.close()
        if self._owns_auth and self._auth is not None and hasattr(self._auth, "close"):
            self._auth.close()

    def _ensure_client(self) -> Any:
        if self._client is None:
            raise RuntimeError("GarminClientWrapper must be used as a context manager")
        return self._client

    def _refresh_token(self) -> None:
        if self._auth is None:
            raise RuntimeError("Cannot refresh token without an authenticator")
        new_token = self._auth.obtain_token(self._api_key, force_refresh=True)
        self._ensure_client().update_bearer_token(new_token.access_token)

    def _call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        refreshed = False
        retry_attempt = 0
        while True:
            try:
                return fn(*args, **kwargs)
            except HttpError as exc:
                if exc.status_code == 401 and not refreshed and self._auth is not None:
                    refreshed = True
                    self._refresh_token()
                    continue
                if exc.status_code in RETRYABLE_STATUS_CODES and retry_attempt < self._max_retries:
                    delay = self._base_backoff_s * (2**retry_attempt)
                    retry_attempt += 1
                    self._sleep_fn(delay)
                    continue
                raise

    def get_daily_summaries(self, start_date: str, end_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_daily_summaries, start_date, end_date)

    def get_daily_steps(self, start_date: str, end_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_daily_steps, start_date, end_date)

    def get_daily_body_battery(self, start_date: str, end_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_daily_body_battery, start_date, end_date)

    def get_daily_sleep_summaries(self, start_date: str, end_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_daily_sleep_summaries, start_date, end_date)

    def get_daily_hrv_summaries(self, start_date: str, end_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_daily_hrv_summaries, start_date, end_date)

    def get_daily_heart_rate(self, calendar_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_daily_heart_rate, calendar_date)

    def get_daily_vo2_max(self, start_date: str, end_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_daily_vo2_max, start_date, end_date)

    def get_fitness_age(self, calendar_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_fitness_age, calendar_date)

    def get_weight_measurements(self, start_date: str, end_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_weight_measurements, start_date, end_date)

    def get_effective_weight_goals(self, start_date: str, end_date: str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_effective_weight_goals, start_date, end_date)

    def get_heart_rate_zones(self) -> Any:
        client = self._ensure_client()
        return self._call(client.get_heart_rate_zones)

    def get_user_profile_settings(self) -> Any:
        client = self._ensure_client()
        return self._call(client.get_user_profile_settings)

    def search_activities(
        self,
        *,
        start: int = 0,
        limit: int = 50,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> Any:
        client = self._ensure_client()
        return self._call(
            client.search_activities,
            start=start,
            limit=limit,
            start_date=start_date,
            end_date=end_date,
        )

    def get_activity(self, activity_id: int | str) -> Any:
        client = self._ensure_client()
        return self._call(client.get_activity, activity_id)

    def download_activity(self, activity_id: int | str) -> bytes:
        client = self._ensure_client()
        return self._call(client.download_activity, activity_id)
