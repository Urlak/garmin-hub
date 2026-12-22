"""Offline SDK introspection and PII-free live API structure probe."""

from __future__ import annotations

import datetime as dt
import importlib
import importlib.metadata
import inspect
from typing import Any

GARMIN_DIST_NAME = "garmin-connect-personal-api-python"
GARMIN_MODULE_CANDIDATES = (
    "garmin_connect_personal_api",
    "garmin_personal_api",
    "garmin_connect",
)


def _safe_version(dist_name: str) -> str | None:
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _discover_garmin_modules() -> list[str]:
    """Find top-level importable modules provided by the Garmin distribution."""
    found: list[str] = []
    try:
        dist = importlib.metadata.distribution(GARMIN_DIST_NAME)
        top_level = dist.read_text("top_level.txt")
        if top_level:
            for line in top_level.splitlines():
                name = line.strip()
                if name and name not in found:
                    found.append(name)
        if not found and dist.files:
            for file in dist.files:
                parts = file.parts
                if not parts:
                    continue
                first = parts[0]
                if first.endswith(".dist-info") or first.startswith("_"):
                    continue
                mod = first[:-3] if first.endswith(".py") else first
                if mod and mod not in found:
                    found.append(mod)
    except importlib.metadata.PackageNotFoundError:
        pass

    for candidate in GARMIN_MODULE_CANDIDATES:
        if candidate not in found:
            found.append(candidate)
    return found


def _import_garmin_module() -> tuple[str | None, Any | None]:
    for mod_name in _discover_garmin_modules():
        try:
            return mod_name, importlib.import_module(mod_name)
        except ModuleNotFoundError:
            continue
    return None, None


def _describe_class(cls: type[Any]) -> dict[str, Any]:
    methods: dict[str, str] = {}
    for name, member in inspect.getmembers(cls, predicate=callable):
        if name.startswith("_"):
            continue
        try:
            methods[name] = str(inspect.signature(member))
        except (TypeError, ValueError):
            methods[name] = "(...)"
    return {
        "module": cls.__module__,
        "methods": dict(sorted(methods.items())),
    }


def list_sdk_capabilities() -> dict[str, Any]:
    """Introspect installed Garmin Personal API and MCP SDKs without network calls."""
    garmin_version = _safe_version(GARMIN_DIST_NAME)
    mod_name, garmin_mod = _import_garmin_module()

    exported_classes: dict[str, dict[str, Any]] = {}
    if garmin_mod is not None:
        for name, obj in inspect.getmembers(garmin_mod, inspect.isclass):
            if name.startswith("_"):
                continue
            exported_classes[name] = _describe_class(obj)

    mcp_version = _safe_version("mcp")
    mcp_info: dict[str, Any] = {
        "installed": mcp_version is not None,
        "version": mcp_version,
        "server_class": None,
        "server_module": None,
        "has_streamable_http_app": False,
        "streamable_http_methods": [],
    }
    if mcp_version is not None:
        for mod_name_candidate, cls_name in (
            ("mcp.server.mcpserver", "MCPServer"),
            ("mcp.server.fastmcp", "FastMCP"),
        ):
            try:
                server_mod = importlib.import_module(mod_name_candidate)
            except ModuleNotFoundError:
                continue
            server_cls = getattr(server_mod, cls_name, None)
            if server_cls is not None:
                mcp_info["server_class"] = cls_name
                mcp_info["server_module"] = mod_name_candidate
                mcp_info["has_streamable_http_app"] = hasattr(server_cls, "streamable_http_app")
                mcp_info["streamable_http_methods"] = sorted(
                    m
                    for m in dir(server_cls)
                    if not m.startswith("_")
                    and ("http" in m.lower() or "app" in m.lower() or "run" in m.lower() or "stream" in m.lower())
                )
                break

    return {
        "garmin_sdk": {
            "distribution": GARMIN_DIST_NAME,
            "installed": garmin_version is not None,
            "version": garmin_version,
            "module": mod_name,
            "classes": exported_classes,
        },
        "mcp_sdk": mcp_info,
    }


def _summarize_shape(payload: Any) -> dict[str, Any]:
    """Return structural metadata only — never values, tokens, or PII."""
    if payload is None:
        return {"type": "NoneType"}
    if isinstance(payload, dict):
        nested_types = {k: type(v).__name__ for k, v in sorted(payload.items())}
        return {
            "type": "dict",
            "key_count": len(payload),
            "keys": sorted(payload.keys()),
            "field_types": nested_types,
        }
    if isinstance(payload, list):
        first_keys: list[str] = []
        if payload and isinstance(payload[0], dict):
            first_keys = sorted(payload[0].keys())
        return {
            "type": "list",
            "item_count": len(payload),
            "item_type": type(payload[0]).__name__ if payload else None,
            "first_item_keys": first_keys,
        }
    return {"type": type(payload).__name__}


def run_live_probe(api_key: str, days: int = 2) -> dict[str, Any]:
    """Call verified Garmin Personal API read endpoints and return structural metadata only."""
    if days <= 0:
        raise ValueError(f"days must be > 0, got {days}")

    from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator

    end_date = dt.date.today()
    start_date = end_date - dt.timedelta(days=days - 1)
    start_iso = start_date.isoformat()
    end_iso = end_date.isoformat()
    vo2_start_iso = (end_date - dt.timedelta(days=max(days, 30) - 1)).isoformat()

    with PersonalApiAuthenticator() as auth:
        token = auth.obtain_token(api_key)

    probes = (
        ("get_daily_summaries", lambda c: c.get_daily_summaries(start_iso, end_iso)),
        ("get_daily_steps", lambda c: c.get_daily_steps(start_iso, end_iso)),
        ("get_daily_stress", lambda c: c.get_daily_stress(start_iso, end_iso)),
        ("get_daily_body_battery", lambda c: c.get_daily_body_battery(start_iso, end_iso)),
        ("get_daily_heart_rate", lambda c: c.get_daily_heart_rate(end_iso)),
        ("get_daily_sleep_summaries", lambda c: c.get_daily_sleep_summaries(start_iso, end_iso)),
        ("get_daily_sleep", lambda c: c.get_daily_sleep(end_iso)),
        ("get_daily_hrv_summaries", lambda c: c.get_daily_hrv_summaries(start_iso, end_iso)),
        ("get_daily_hrv", lambda c: c.get_daily_hrv(end_iso)),
        ("get_daily_spo2", lambda c: c.get_daily_spo2(end_iso)),
        ("get_daily_vo2_max_30d", lambda c: c.get_daily_vo2_max(vo2_start_iso, end_iso)),
        ("get_fitness_age", lambda c: c.get_fitness_age(end_iso)),
        ("get_weight_measurements_30d", lambda c: c.get_weight_measurements(vo2_start_iso, end_iso)),
        ("search_activities", lambda c: c.search_activities(start=0, limit=5, start_date=start_iso, end_date=end_iso)),
    )

    results: dict[str, Any] = {}
    with GarminPersonalApiClient(token.access_token) as client:
        for name, call in probes:
            try:
                payload = call(client)
                results[name] = {"ok": True, "shape": _summarize_shape(payload)}
            except Exception as exc:  # noqa: BLE001 — probe reports per-endpoint failures without aborting
                results[name] = {"ok": False, "error_type": type(exc).__name__, "error": str(exc)[:200]}

    return {
        "window": {"start_date": start_iso, "end_date": end_iso, "days": days, "vo2_start_date": vo2_start_iso},
        "token_expires_at": str(token.expires_at),
        "endpoints": results,
    }
