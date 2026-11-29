"""Command-line diagnostics interface for Darkwing-Duck audit logs."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .audit import summarize_audit_file
from .browser.launcher import find_chromium_executable
from .exceptions import BrowserLaunchError


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="darkwing-duck",
        description="Inspect and summarize Darkwing-Duck JSON Lines audit logs.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    report_parser = subparsers.add_parser(
        "report",
        help="Summarize a JSON Lines audit log file and print recommendations.",
    )
    report_parser.add_argument(
        "audit_file",
        type=Path,
        help="Path to the JSON Lines (.jsonl) audit file.",
    )
    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Inspect Python, websockets, and local Chrome/Chromium availability.",
    )
    doctor_parser.add_argument(
        "--executable-path",
        type=Path,
        default=None,
        help="Optional explicit Chromium/Chrome executable path to verify.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning a process exit status code."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "report":
        audit_file: Path = args.audit_file
        if not audit_file.is_file():
            print(f"Error: audit file not found: {audit_file}", file=sys.stderr)
            return 1
        try:
            summary = summarize_audit_file(audit_file)
        except OSError as exc:
            print(f"Error reading audit file {audit_file}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "doctor":
        ws_version = importlib.metadata.version("websockets")
        exe_error: str | None = None
        exe_path: str | None = None
        try:
            exe_path = str(find_chromium_executable(args.executable_path))
        except BrowserLaunchError as exc:
            exe_error = str(exc)

        diagnostics = {
            "darkwing_duck": __version__,
            "python": platform.python_version(),
            "platform": sys.platform,
            "websockets": ws_version,
            "chromium_executable": exe_path,
            "status": "ok" if exe_path is not None else "missing_chromium",
            "error": exe_error,
        }
        print(json.dumps(diagnostics, indent=2))
        return 0 if exe_path is not None else 1

    return 1  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
