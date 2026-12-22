"""CLI entrypoint for garmin-hub."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from garmin_hub.config import load_settings, require_garmin_api_key
from garmin_hub.probe import list_sdk_capabilities, run_live_probe


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="garmin-hub",
        description="Self-hosted Garmin Connect Personal API hub",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    probe_parser = subparsers.add_parser(
        "probe",
        help="Inspect installed SDK capabilities or run a PII-free live API structure probe",
    )
    probe_parser.add_argument(
        "--list-methods",
        action="store_true",
        help="List installed garmin-connect-personal-api-python and mcp APIs offline",
    )
    probe_parser.add_argument(
        "--days",
        type=int,
        default=2,
        help="Number of recent days to probe in live mode (default: 2)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "probe":
        if args.list_methods:
            print(json.dumps(list_sdk_capabilities(), indent=2, sort_keys=True))
            return 0
        try:
            settings = load_settings()
            api_key = require_garmin_api_key(settings)
            report = run_live_probe(api_key=api_key, days=args.days)
        except Exception as exc:  # noqa: BLE001 — fail fast with actionable CLI message
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
