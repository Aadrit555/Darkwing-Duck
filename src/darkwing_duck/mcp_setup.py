"""Generate and install MCP client configurations across IDEs and CLI agents."""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

Scope = Literal["project", "user"]
CommandMode = Literal["auto", "exe", "uv"]

CLIENT_NAMES: tuple[str, ...] = (
    "opencode",
    "antigravity",
    "codex",
    "claude",
    "claude-desktop",
    "cursor",
    "vscode",
    "windsurf",
)


@dataclass(frozen=True, slots=True)
class ClientUpdateResult:
    """Result record for one target IDE or agent configuration file."""

    client: str
    path: Path
    applied: bool
    format: str
    payload: dict[str, Any] | str


def resolve_mcp_command(
    *,
    mode: CommandMode,
    allowed_hosts: Sequence[str] = (),
) -> list[str]:
    """Build the argv list used by MCP clients to launch `darkwing-duck mcp`."""
    extra_args: list[str] = ["mcp"]
    for host in allowed_hosts:
        cleaned = host.strip()
        if cleaned:
            extra_args.extend(["--allowed-host", cleaned])

    if mode == "uv":
        return ["uv", "run", "--no-sync", "darkwing-duck", *extra_args]

    exe_name = "darkwing-duck.exe" if sys.platform.startswith("win") else "darkwing-duck"
    on_path = shutil.which("darkwing-duck")
    if on_path:
        return [str(Path(on_path).resolve()), *extra_args]

    sibling = Path(sys.executable).with_name(exe_name)
    if sibling.is_file():
        return [str(sibling.resolve()), *extra_args]

    if mode == "exe":
        return [exe_name, *extra_args]

    return [str(Path(sys.executable).resolve()), "-m", "darkwing_duck", *extra_args]


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def _write_json_dict(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _upsert_codex_toml(existing: str, command: Sequence[str]) -> str:
    lines = existing.splitlines()
    filtered: list[str] = []
    skip_section = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            skip_section = (
                stripped == "[mcp_servers.darkwing-duck]"
                or stripped.startswith("[mcp_servers.darkwing-duck.")
            )
            if skip_section:
                continue
        if not skip_section:
            filtered.append(line)

    body = "\n".join(filtered).rstrip()
    block_lines = [
        "[mcp_servers.darkwing-duck]",
        f"command = {json.dumps(command[0])}",
        f"args = {json.dumps(list(command[1:]))}",
        "startup_timeout_sec = 20",
    ]
    block = "\n".join(block_lines)
    if body:
        return body + "\n\n" + block + "\n"
    return block + "\n"


def _target_paths(
    *,
    client: str,
    scope: Scope,
    project_root: Path,
    home: Path,
    appdata: Path | None,
) -> list[Path]:
    if scope == "project":
        if client == "opencode":
            return [project_root / "opencode.json"]
        if client == "codex":
            return [project_root / ".codex" / "config.toml"]
        if client == "claude":
            return [project_root / ".mcp.json"]
        if client == "cursor":
            return [project_root / ".cursor" / "mcp.json"]
        if client == "vscode":
            return [project_root / ".vscode" / "mcp.json"]
        if client in {"antigravity", "claude-desktop", "windsurf"}:
            return []

    # User-global scope
    if client == "opencode":
        opencode_dir = home / ".config" / "opencode"
        jsonc = opencode_dir / "opencode.jsonc"
        if jsonc.is_file():
            try:
                _load_json_dict(jsonc)
                return [jsonc]
            except json.JSONDecodeError:
                pass
        return [opencode_dir / "opencode.json"]
    if client == "antigravity":
        candidates = [
            home / ".gemini" / "antigravity" / "mcp_config.json",
            home / ".gemini" / "config" / "mcp_config.json",
        ]
        existing = [p for p in candidates if p.is_file()]
        return existing if existing else [candidates[0]]
    if client == "codex":
        return [home / ".codex" / "config.toml"]
    if client == "claude":
        return [home / ".claude.json"]
    if client == "claude-desktop":
        return [
            _app_config_path("Claude", "claude_desktop_config.json", home=home, appdata=appdata)
        ]
    if client == "cursor":
        return [home / ".cursor" / "mcp.json"]
    if client == "vscode":
        return [_app_config_path(Path("Code") / "User", "mcp.json", home=home, appdata=appdata)]
    if client == "windsurf":
        return [home / ".codeium" / "windsurf" / "mcp_config.json"]
    raise ValueError(f"Unsupported client: {client!r}")


def _app_config_path(
    subpath: str | Path,
    filename: str,
    *,
    home: Path,
    appdata: Path | None,
) -> Path:
    system = platform.system()
    if system == "Windows":
        base = appdata if appdata is not None else home / "AppData" / "Roaming"
        return base / subpath / filename
    if system == "Darwin":
        return home / "Library" / "Application Support" / subpath / filename
    return home / ".config" / subpath / filename


def configure_mcp_clients(
    *,
    clients: Sequence[str] = ("all",),
    scope: Scope = "user",
    command_mode: CommandMode | None = None,
    allowed_hosts: Sequence[str] = (),
    apply: bool = False,
    project_root: Path | None = None,
    home: Path | None = None,
    appdata: Path | None = None,
) -> list[ClientUpdateResult]:
    """Build and optionally apply MCP configurations for one or more clients."""
    selected: list[str] = []
    if not clients or "all" in clients:
        selected = list(CLIENT_NAMES)
    else:
        for name in clients:
            if name not in CLIENT_NAMES:
                raise ValueError(f"Unknown MCP client: {name!r}")
            if name not in selected:
                selected.append(name)

    resolved_mode: CommandMode = (
        command_mode if command_mode is not None else ("uv" if scope == "project" else "auto")
    )
    cmd = resolve_mcp_command(mode=resolved_mode, allowed_hosts=allowed_hosts)
    root = project_root if project_root is not None else Path.cwd()
    user_home = home if home is not None else Path.home()
    env_appdata = os.environ.get("APPDATA")
    resolved_appdata = (
        appdata if appdata is not None else (Path(env_appdata) if env_appdata else None)
    )

    results: list[ClientUpdateResult] = []
    for client in selected:
        paths = _target_paths(
            client=client,
            scope=scope,
            project_root=root,
            home=user_home,
            appdata=resolved_appdata,
        )
        for path in paths:
            if client == "codex":
                existing = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
                updated_toml = _upsert_codex_toml(existing, cmd)
                if apply:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(updated_toml, encoding="utf-8")
                results.append(
                    ClientUpdateResult(
                        client=client,
                        path=path,
                        applied=apply,
                        format="toml",
                        payload=updated_toml,
                    )
                )
                continue

            data = _load_json_dict(path)
            entry_preview: dict[str, Any]
            if client == "opencode":
                data.setdefault("$schema", "https://opencode.ai/config.json")
                mcp_map = data.get("mcp")
                if not isinstance(mcp_map, dict):
                    mcp_map = {}
                    data["mcp"] = mcp_map
                entry: dict[str, Any] = {
                    "type": "local",
                    "command": cmd,
                    "enabled": True,
                }
                mcp_map["darkwing-duck"] = entry
                entry_preview = {"mcp": {"darkwing-duck": entry}}
            elif client == "vscode":
                servers = data.get("servers")
                if not isinstance(servers, dict):
                    servers = {}
                    data["servers"] = servers
                entry = {
                    "type": "stdio",
                    "command": cmd[0],
                    "args": cmd[1:],
                }
                servers["darkwing-duck"] = entry
                entry_preview = {"servers": {"darkwing-duck": entry}}
            else:
                servers = data.get("mcpServers")
                if not isinstance(servers, dict):
                    servers = {}
                    data["mcpServers"] = servers
                entry = {
                    "command": cmd[0],
                    "args": cmd[1:],
                }
                servers["darkwing-duck"] = entry
                entry_preview = {"mcpServers": {"darkwing-duck": entry}}

            if apply:
                _write_json_dict(path, data)
            results.append(
                ClientUpdateResult(
                    client=client,
                    path=path,
                    applied=apply,
                    format="json",
                    payload=entry_preview,
                )
            )
    return results
