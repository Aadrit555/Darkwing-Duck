"""Command-line diagnostics interface for Darkwing-Duck audit logs."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.metadata
import json
import os
import platform
import sys
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import certifi

from . import __version__
from .audit import summarize_audit_file
from .browser.launcher import discover_ws_endpoint, find_chromium_executable
from .cdp.connection import CDPConnection
from .exceptions import BrowserLaunchError, DarkwingDuckError, PolicyConfigurationError
from .mcp_server import DarkwingMCPServer, run_stdio_server
from .mcp_setup import CLIENT_NAMES, configure_mcp_clients
from .policy import Policy
from .security.egress_proxy import EgressAllowlistProxy
from .security.permissions import (
    ALL_POLICY_PROFILES,
    ActionCategory,
    PermissionLevel,
    PolicyProfile,
)
from .security.redaction import Redactor, sanitize_url_summary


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
    doctor_parser.add_argument(
        "--profile",
        choices=list(ALL_POLICY_PROFILES),
        default=None,
        help="Optional policy profile to validate readiness.",
    )
    doctor_parser.add_argument(
        "--allowed-host",
        action="append",
        default=None,
        help="Optional host allowlist entry to validate with --profile.",
    )
    doctor_parser.add_argument(
        "--audit-path",
        type=Path,
        default=None,
        help="Optional audit JSONL file path to verify writability.",
    )
    doctor_parser.add_argument(
        "--cdp-url",
        default=None,
        help="Optional HTTP or WebSocket CDP endpoint URL to probe (credentials/queries redacted).",
    )
    bundle_parser = subparsers.add_parser(
        "bundle",
        help="Create an opt-in redacted diagnostic zip bundle from an audit JSONL file.",
    )
    bundle_parser.add_argument(
        "audit_file",
        type=Path,
        help="Path to the JSON Lines (.jsonl) audit file.",
    )
    bundle_parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("darkwing-diagnostic-bundle.zip"),
        help="Output diagnostic zip path (default: darkwing-diagnostic-bundle.zip).",
    )
    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Run the policy-enforcing Darkwing-Duck MCP server over stdio.",
    )
    mcp_parser.add_argument(
        "--allowed-host",
        action="append",
        default=None,
        help=(
            "Lock allowed domain/host (repeatable). Defaults to DARKWING_ALLOWED_HOSTS "
            "env var if set; otherwise unlocked."
        ),
    )
    mcp_parser.add_argument(
        "--no-robots",
        action="store_true",
        help="Disable robots.txt checks by default when launching browsers.",
    )
    mcp_parser.add_argument(
        "--rps",
        type=float,
        default=0.5,
        help="Default per-host rate limit in requests per second (default: 0.5).",
    )
    mcp_parser.add_argument(
        "--audit-path",
        type=Path,
        default=None,
        help="Default JSON Lines audit log file path (or DARKWING_AUDIT_PATH).",
    )
    mcp_parser.add_argument(
        "--executable-path",
        type=Path,
        default=None,
        help="Optional default Chromium/Chrome executable path.",
    )
    mcp_parser.add_argument(
        "--profile",
        choices=list(ALL_POLICY_PROFILES),
        default=None,
        help=(
            "Policy profile (restricted, standard, development). "
            "Defaults to DARKWING_POLICY_PROFILE or 'restricted'."
        ),
    )
    mcp_parser.add_argument(
        "--allow-private-network",
        action="store_true",
        help="Explicitly allow private/loopback/link-local destinations.",
    )
    mcp_parser.add_argument(
        "--check-dns",
        action="store_true",
        help="Validate DNS resolution does not point to blocked private/metadata IPs.",
    )
    mcp_parser.add_argument(
        "--allow-fill",
        action="store_true",
        help="Enable ordinary non-secret field filling under restricted profile.",
    )
    mcp_parser.add_argument(
        "--allow-browser-admin",
        action="store_true",
        help="Allow browser administration actions (e.g. tabs/contexts) in restricted profile.",
    )
    mcp_parser.add_argument(
        "--screenshot-dir",
        type=Path,
        default=None,
        help="Optional operator-scoped directory for saving MCP screenshots.",
    )
    mcp_parser.add_argument(
        "--degraded-audit",
        action="store_true",
        help="Continue if mandatory audit log persistence fails.",
    )
    mcp_parser.add_argument(
        "--headed",
        action="store_true",
        help="Default MCP browser launches to visible desktop windows.",
    )
    setup_parser = subparsers.add_parser(
        "mcp-setup",
        help="Print or write MCP server configs across IDEs and coding agents.",
    )
    setup_parser.add_argument(
        "--client",
        action="append",
        choices=["all", *CLIENT_NAMES],
        default=None,
        help="Target IDE/agent client (repeatable; defaults to all).",
    )
    setup_parser.add_argument(
        "--scope",
        choices=["user", "project"],
        default="user",
        help="Configure user-global client files or current repository configs (default: user).",
    )
    setup_parser.add_argument(
        "--command-mode",
        choices=["auto", "exe", "uv"],
        default=None,
        help="How clients launch darkwing-duck mcp (defaults to uv for project, auto for user).",
    )
    setup_parser.add_argument(
        "--allowed-host",
        action="append",
        default=None,
        help="Lock allowed domain/host in generated MCP args (repeatable).",
    )
    setup_parser.add_argument(
        "--apply",
        action="store_true",
        help="Write/update target config files on disk (without --apply, previews only).",
    )
    setup_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Repository root directory for --scope project.",
    )
    setup_parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override user home directory.",
    )
    proxy_parser = subparsers.add_parser(
        "proxy",
        help="Run a local allowlisting HTTP/CONNECT egress proxy for Chromium.",
    )
    proxy_parser.add_argument(
        "--allowed-host",
        action="append",
        required=True,
        help="Permitted destination host pattern (repeatable).",
    )
    proxy_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Local listen host (default: 127.0.0.1).",
    )
    proxy_parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Local listen port (default: ephemeral 0).",
    )
    proxy_parser.add_argument(
        "--allow-private-network",
        action="store_true",
        help="Explicitly allow private/loopback targets when listed in --allowed-host.",
    )
    proxy_parser.add_argument(
        "--audit-path",
        type=Path,
        default=None,
        help="Optional JSON Lines audit log file path.",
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
        return _run_doctor_command(args)

    if args.command == "bundle":
        return _run_bundle_command(args)

    if args.command == "mcp":
        raw_hosts: list[str] | None = args.allowed_host
        if raw_hosts is None:
            env_hosts = os.environ.get("DARKWING_ALLOWED_HOSTS", "").strip()
            if env_hosts:
                raw_hosts = [h.strip() for h in env_hosts.split(",") if h.strip()]

        audit_path: Path | str | None = args.audit_path
        if audit_path is None:
            env_audit = os.environ.get("DARKWING_AUDIT_PATH", "").strip()
            if env_audit:
                audit_path = env_audit

        raw_profile = args.profile or os.environ.get("DARKWING_POLICY_PROFILE", "").strip()
        if raw_profile and raw_profile not in ALL_POLICY_PROFILES:
            print(f"Error: unsupported DARKWING_POLICY_PROFILE {raw_profile!r}", file=sys.stderr)
            return 2
        profile: PolicyProfile = (
            cast(PolicyProfile, raw_profile) if raw_profile else "restricted"
        )

        action_overrides: dict[ActionCategory, PermissionLevel] = {}
        if args.allow_fill:
            action_overrides["fill_ordinary"] = "allow"
        if args.allow_browser_admin:
            action_overrides["browser_admin"] = "allow"

        server = DarkwingMCPServer(
            profile=profile,
            locked_allowed_hosts=raw_hosts,
            default_respect_robots=not args.no_robots,
            default_requests_per_second=args.rps,
            default_audit_path=audit_path,
            default_executable_path=args.executable_path,
            allow_private_networks=True if args.allow_private_network else None,
            check_dns=args.check_dns,
            action_permissions=action_overrides or None,
            fail_on_audit_error=False if args.degraded_audit else None,
            default_headless=not args.headed,
            screenshot_dir=args.screenshot_dir,
        )
        asyncio.run(run_stdio_server(server))
        return 0

    if args.command == "mcp-setup":
        results = configure_mcp_clients(
            clients=args.client or ("all",),
            scope=args.scope,
            command_mode=args.command_mode,
            allowed_hosts=args.allowed_host or (),
            apply=args.apply,
            project_root=args.project_root,
            home=args.home,
        )
        print(
            json.dumps(
                [
                    {
                        "client": r.client,
                        "path": str(r.path),
                        "applied": r.applied,
                        "format": r.format,
                        "payload": r.payload,
                    }
                    for r in results
                ],
                indent=2,
            )
        )
        return 0

    if args.command == "proxy":
        proxy_policy = Policy(
            profile="restricted",
            allowed_hosts=args.allowed_host,
            allow_private_networks=bool(args.allow_private_network),
            audit_path=args.audit_path,
        )

        async def _serve_proxy() -> None:
            proxy = EgressAllowlistProxy(proxy_policy, host=args.host, port=args.port)
            proxy_url = await proxy.start()
            print(json.dumps({"proxy_url": proxy_url, "allowed_hosts": args.allowed_host}))
            sys.stdout.flush()
            try:
                await asyncio.Event().wait()
            except (KeyboardInterrupt, asyncio.CancelledError):
                pass
            finally:
                await proxy.stop()

        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(_serve_proxy())
        return 0

    return 1  # pragma: no cover


def _check_policy_readiness(
    profile: PolicyProfile,
    allowed_hosts: Sequence[str] | None,
) -> tuple[bool, str | None]:
    try:
        Policy(profile=profile, allowed_hosts=allowed_hosts)
    except PolicyConfigurationError as exc:
        return False, str(exc)
    return True, None


def _check_audit_writability(audit_path: Path | None) -> dict[str, Any]:
    if audit_path is None:
        return {"configured": False, "writable": None, "error": None}
    existed = audit_path.exists()
    try:
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8"):
            pass
        if not existed:
            with contextlib.suppress(OSError):
                audit_path.unlink()
        return {"configured": True, "path": str(audit_path), "writable": True, "error": None}
    except OSError as exc:
        return {"configured": True, "path": str(audit_path), "writable": False, "error": str(exc)}


def _inspect_mcp_configs() -> list[dict[str, Any]]:
    inspected: list[dict[str, Any]] = []
    for scope in ("project", "user"):
        with contextlib.suppress(Exception):
            for entry in configure_mcp_clients(scope=scope, apply=False):
                if not entry.path.is_file():
                    continue
                valid = True
                err: str | None = None
                try:
                    raw = entry.path.read_text(encoding="utf-8-sig").strip()
                    if entry.format == "json" and raw:
                        parsed = json.loads(raw)
                        if not isinstance(parsed, dict):
                            valid = False
                            err = "Expected top-level JSON object"
                except (OSError, ValueError) as exc:
                    valid = False
                    err = str(exc)
                inspected.append(
                    {
                        "client": entry.client,
                        "scope": scope,
                        "path": str(entry.path),
                        "valid": valid,
                        "error": err,
                    }
                )
    return inspected


async def _probe_cdp_endpoint(cdp_url: str) -> dict[str, Any]:
    redactor = Redactor()
    summary_url = sanitize_url_summary(cdp_url)
    try:
        ws_url = discover_ws_endpoint(cdp_url)
        conn = await CDPConnection.connect(ws_url, open_timeout=3.0, default_timeout=3.0)
        try:
            ver = await conn.send("Browser.getVersion")
        finally:
            await conn.close()
        product_text, _ = redactor.redact_text(str(ver.get("product", "")))
        return {
            "url": summary_url,
            "reachable": True,
            "product": product_text,
            "error": None,
        }
    except (DarkwingDuckError, OSError, ValueError) as exc:
        err_text, _ = redactor.redact_text(str(exc))
        return {
            "url": summary_url,
            "reachable": False,
            "product": None,
            "error": err_text,
        }


def _collect_diagnostics(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    ws_version = importlib.metadata.version("websockets")
    certifi_path = certifi.where()
    exe_error: str | None = None
    exe_path: str | None = None
    try:
        exe_path = str(find_chromium_executable(args.executable_path))
    except BrowserLaunchError as exc:
        exe_error = str(exc)

    raw_hosts: Sequence[str] | None = getattr(args, "allowed_host", None)
    raw_profile = getattr(args, "profile", None)
    profile: PolicyProfile = cast(PolicyProfile, raw_profile) if raw_profile else "restricted"
    policy_ready, policy_error = _check_policy_readiness(profile, raw_hosts)
    audit_status = _check_audit_writability(getattr(args, "audit_path", None))
    mcp_configs = _inspect_mcp_configs()

    cdp_url = getattr(args, "cdp_url", None)
    cdp_probe = asyncio.run(_probe_cdp_endpoint(cdp_url)) if cdp_url else None

    ok = exe_path is not None
    if audit_status["configured"] and not audit_status["writable"]:
        ok = False
    if raw_profile is not None and not policy_ready:
        ok = False
    if cdp_probe is not None and not cdp_probe["reachable"]:
        ok = False

    diagnostics: dict[str, Any] = {
        "darkwing_duck": __version__,
        "python": platform.python_version(),
        "platform": sys.platform,
        "websockets": ws_version,
        "certifi_ca_bundle": certifi_path,
        "certifi_exists": Path(certifi_path).is_file(),
        "chromium_executable": exe_path,
        "status": "ok" if exe_path is not None else "missing_chromium",
        "error": exe_error,
        "policy": {
            "profile": profile,
            "ready": policy_ready,
            "error": policy_error,
        },
        "audit": audit_status,
        "mcp_configs": mcp_configs,
        "cdp_probe": cdp_probe,
    }
    return diagnostics, (0 if ok else 1)


def _run_doctor_command(args: argparse.Namespace) -> int:
    diagnostics, exit_code = _collect_diagnostics(args)
    print(json.dumps(diagnostics, indent=2))
    return exit_code


def _run_bundle_command(args: argparse.Namespace) -> int:
    audit_file: Path = args.audit_file
    if not audit_file.is_file():
        print(f"Error: audit file not found: {audit_file}", file=sys.stderr)
        return 1

    output_path: Path = args.output
    redactor = Redactor()
    diag_ns = argparse.Namespace(
        executable_path=None,
        profile=None,
        allowed_host=None,
        audit_path=None,
        cdp_url=None,
    )
    diagnostics, _ = _collect_diagnostics(diag_ns)

    try:
        summary, _ = redactor.redact_data(summarize_audit_file(audit_file))
        redacted_lines: list[str] = []
        for raw_line in audit_file.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                scrubbed_line, _ = redactor.redact_text(stripped)
                redacted_lines.append(json.dumps({"raw_line": scrubbed_line}))
                continue
            if isinstance(parsed, dict):
                scrubbed_obj, _ = redactor.redact_data(parsed)
                redacted_lines.append(json.dumps(scrubbed_obj))
            else:
                scrubbed_val, _ = redactor.redact_data(parsed)
                redacted_lines.append(json.dumps({"value": scrubbed_val}))

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("diagnostics.json", json.dumps(diagnostics, indent=2) + "\n")
            zf.writestr("summary.json", json.dumps(summary, indent=2) + "\n")
            zf.writestr(
                "audit_redacted.jsonl",
                "\n".join(redacted_lines) + ("\n" if redacted_lines else ""),
            )
    except OSError as exc:
        print(f"Error writing diagnostic bundle {output_path}: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "bundle": str(output_path),
                "events_included": len(redacted_lines),
                "redacted": True,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
