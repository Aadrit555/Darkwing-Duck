"""Unit tests for universal IDE/agent MCP configuration generation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from darkwing_duck.cli import main
from darkwing_duck.mcp_setup import configure_mcp_clients


def test_mcp_setup_writes_project_and_user_configs_safely(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "repo"
    project.mkdir()
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"

    # Existing settings in user configs must be preserved
    ag_cfg = home / ".gemini" / "antigravity" / "mcp_config.json"
    ag_cfg.parent.mkdir(parents=True)
    ag_cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "foo"}}}), encoding="utf-8")

    claude_cfg = home / ".claude.json"
    claude_cfg.write_text(json.dumps({"numStartups": 7}), encoding="utf-8")

    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text(
        'model = "gpt-5"\n\n[mcp_servers.darkwing-duck]\ncommand = "old"\n',
        encoding="utf-8",
    )

    project_res = configure_mcp_clients(
        clients=("all",),
        scope="project",
        command_mode="uv",
        apply=True,
        project_root=project,
        home=home,
        appdata=appdata,
    )
    assert {r.client for r in project_res} == {"opencode", "codex", "claude", "cursor", "vscode"}
    assert (project / "opencode.json").is_file()
    assert json.loads((project / ".vscode" / "mcp.json").read_text(encoding="utf-8"))["servers"][
        "darkwing-duck"
    ]["type"] == "stdio"

    user_res = configure_mcp_clients(
        clients=("all",),
        scope="user",
        command_mode="exe",
        allowed_hosts=("example.com",),
        apply=True,
        project_root=project,
        home=home,
        appdata=appdata,
    )
    assert {r.client for r in user_res} == {
        "opencode",
        "antigravity",
        "codex",
        "claude",
        "claude-desktop",
        "cursor",
        "vscode",
        "windsurf",
    }

    ag_after = json.loads(ag_cfg.read_text(encoding="utf-8"))
    assert "other" in ag_after["mcpServers"]
    assert ag_after["mcpServers"]["darkwing-duck"]["args"] == [
        "mcp",
        "--allowed-host",
        "example.com",
    ]

    claude_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert claude_after["numStartups"] == 7
    assert "darkwing-duck" in claude_after["mcpServers"]

    codex_after = codex_cfg.read_text(encoding="utf-8")
    assert 'model = "gpt-5"' in codex_after
    assert codex_after.count("[mcp_servers.darkwing-duck]") == 1

    # CLI dry-run never touches disk when --apply is omitted
    rc = main(
        [
            "mcp-setup",
            "--client",
            "vscode",
            "--scope",
            "project",
            "--project-root",
            str(tmp_path / "dry"),
        ]
    )
    assert rc == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview[0]["client"] == "vscode"
    assert preview[0]["applied"] is False
    assert not (tmp_path / "dry" / ".vscode" / "mcp.json").exists()
