"""Unit tests for Chromium discovery, DevToolsActivePort parsing, and launcher lifecycle."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from darkwing_duck.browser.launcher import (
    LaunchedChromium,
    build_chromium_command,
    discover_ws_endpoint,
    find_chromium_executable,
    launch_chromium,
    parse_devtools_active_port,
)
from darkwing_duck.browser.manager import BrowserProcessManager
from darkwing_duck.config import LaunchConfig
from darkwing_duck.exceptions import BrowserLaunchError


def test_find_chromium_executable_explicit_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = tmp_path / "chrome.exe"
    fake_bin.write_text("bin", encoding="utf-8")

    assert find_chromium_executable(fake_bin) == fake_bin
    with pytest.raises(BrowserLaunchError):
        find_chromium_executable(tmp_path / "missing.exe")

    monkeypatch.setenv("DARKWING_CHROMIUM_PATH", str(fake_bin))
    assert find_chromium_executable() == fake_bin

    monkeypatch.setenv("DARKWING_CHROMIUM_PATH", str(tmp_path / "bad.exe"))
    with pytest.raises(BrowserLaunchError):
        find_chromium_executable()


def test_parse_devtools_active_port_valid_and_invalid(tmp_path: Path) -> None:
    port_file = tmp_path / "DevToolsActivePort"
    port_file.write_text("54321\n/devtools/browser/abc-123\n", encoding="utf-8")
    assert parse_devtools_active_port(port_file) == (54321, "/devtools/browser/abc-123")

    port_file.write_text("54321\n", encoding="utf-8")
    with pytest.raises(BrowserLaunchError):
        parse_devtools_active_port(port_file)

    port_file.write_text("notaport\n/devtools/browser/abc\n", encoding="utf-8")
    with pytest.raises(BrowserLaunchError):
        parse_devtools_active_port(port_file)

    port_file.write_text("70000\n/devtools/browser/abc\n", encoding="utf-8")
    with pytest.raises(BrowserLaunchError):
        parse_devtools_active_port(port_file)

    port_file.write_text("54321\nno-leading-slash\n", encoding="utf-8")
    with pytest.raises(BrowserLaunchError):
        parse_devtools_active_port(port_file)


def test_discover_ws_endpoint_ws_and_http(monkeypatch: pytest.MonkeyPatch) -> None:
    direct = "ws://127.0.0.1:9222/devtools/browser/xyz"
    assert discover_ws_endpoint(direct) == direct

    with pytest.raises(BrowserLaunchError):
        discover_ws_endpoint("ftp://127.0.0.1:9222")

    class _FakeResp:
        def read(self) -> bytes:
            return json.dumps({"webSocketDebuggerUrl": direct}).encode("utf-8")

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr("urllib.request.urlopen", lambda url, timeout=5.0: _FakeResp())
    assert discover_ws_endpoint("http://127.0.0.1:9222") == direct


def test_build_chromium_command_security_flags(tmp_path: Path) -> None:
    cfg = LaunchConfig(headless=True, args=["--mute-audio"])
    cmd = build_chromium_command(tmp_path / "chrome", tmp_path / "prof", cfg)
    assert "--remote-debugging-port=0" in cmd
    assert "--remote-debugging-address=127.0.0.1" in cmd
    assert f"--user-data-dir={tmp_path / 'prof'}" in cmd
    assert "--headless=new" in cmd
    assert "--mute-audio" in cmd
    assert cmd[-1] == "about:blank"


async def test_launch_chromium_and_manager_cleanup_with_mock_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = tmp_path / "fake_chrome.exe"
    fake_bin.write_text("x", encoding="utf-8")
    profile_dir = tmp_path / "persistent-profile"
    profile_dir.mkdir()
    # Pre-existing stale DevToolsActivePort must not fool launcher
    port_file = profile_dir / "DevToolsActivePort"
    port_file.write_text("11111\n/devtools/browser/stale\n", encoding="utf-8")

    class _FakeProc:
        def __init__(self) -> None:
            self.terminated = False
            self.killed = False
            self._alive = True

        def poll(self) -> int | None:
            return None if self._alive else 0

        def wait(self, timeout: float | None = None) -> int:
            if self._alive:
                raise subprocess.TimeoutExpired("fake", timeout or 1.0)
            return 0

        def terminate(self) -> None:
            self.terminated = True
            self._alive = False

        def kill(self) -> None:
            self.killed = True
            self._alive = False

    fake_proc = _FakeProc()

    def fake_popen(*args: Any, **kwargs: Any) -> _FakeProc:
        port_file.write_text("55555\n/devtools/browser/fresh\n", encoding="utf-8")
        return fake_proc

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    monkeypatch.setattr(
        "darkwing_duck.browser.launcher._is_loopback_port_open",
        lambda p: p == 55555,
    )

    cfg = LaunchConfig(executable_path=fake_bin, user_data_dir=profile_dir)
    launched = await launch_chromium(cfg)
    assert launched.port == 55555
    assert launched.ws_url == "ws://127.0.0.1:55555/devtools/browser/fresh"
    assert launched.is_temporary_profile is False

    mgr = BrowserProcessManager(launched)
    assert mgr.is_running is True
    await mgr.stop(grace_seconds=0.05)
    assert fake_proc.terminated is True
    # Persistent user_data_dir MUST NOT be deleted
    assert profile_dir.exists()


async def test_manager_removes_temp_profile_and_reports_early_exit(tmp_path: Path) -> None:
    temp_profile = tmp_path / "temp-prof"
    temp_profile.mkdir()
    (temp_profile / "marker.txt").write_text("keep-only-while-running", encoding="utf-8")

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    launched = LaunchedChromium(
        process=proc,
        executable=Path(sys.executable),
        profile_dir=temp_profile,
        is_temporary_profile=True,
        ws_url="ws://127.0.0.1:50000/devtools/browser/x",
        port=50000,
    )
    mgr = BrowserProcessManager(launched)
    await mgr.stop(grace_seconds=0.05)
    assert not temp_profile.exists()
