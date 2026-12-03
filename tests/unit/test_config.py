"""Unit tests for LaunchConfig validation and flag security checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from darkwing_duck.config import LaunchConfig


def test_launch_config_defaults_and_normalization() -> None:
    cfg = LaunchConfig(
        headless=False,
        executable_path=" /usr/bin/chromium ",
        user_data_dir=" /tmp/profile ",
        args=["--mute-audio"],
        slow_mo_ms=50,
    )
    assert cfg.headless is False
    assert cfg.executable_path == Path("/usr/bin/chromium")
    assert cfg.user_data_dir == Path("/tmp/profile")
    assert cfg.args == ("--mute-audio",)
    assert cfg.slow_mo_ms == 50.0


def test_launch_config_rejects_unsafe_debugging_flags() -> None:
    with pytest.raises(ValueError, match="loopback"):
        LaunchConfig(args=["--remote-debugging-address=0.0.0.0"])
    with pytest.raises(ValueError, match="loopback"):
        LaunchConfig(args=["--remote-debugging-address=192.168.1.50"])
    with pytest.raises(ValueError, match="remote-debugging-port"):
        LaunchConfig(args=["--remote-debugging-port=9222"])
    with pytest.raises(ValueError, match="user_data_dir"):
        LaunchConfig(args=["--user-data-dir=/tmp/bad"])
    with pytest.raises(ValueError, match="disable-web-security"):
        LaunchConfig(args=["--disable-web-security"])
    # Explicit loopback address is accepted
    ok = LaunchConfig(args=["--remote-debugging-address=127.0.0.1"])
    assert ok.args == ("--remote-debugging-address=127.0.0.1",)


def test_launch_config_rejects_invalid_numeric_or_string_fields() -> None:
    with pytest.raises(ValueError, match="slow_mo_ms"):
        LaunchConfig(slow_mo_ms=-1)
    with pytest.raises(ValueError, match="startup_timeout_seconds"):
        LaunchConfig(startup_timeout_seconds=0)
    with pytest.raises(ValueError, match="command_timeout_seconds"):
        LaunchConfig(command_timeout_seconds=float("nan"))
    with pytest.raises(ValueError, match="navigation_timeout_seconds"):
        LaunchConfig(navigation_timeout_seconds=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="viewport_width"):
        LaunchConfig(viewport_width=0)
    with pytest.raises(ValueError, match="viewport_height"):
        LaunchConfig(viewport_height=False)
    with pytest.raises(ValueError, match="args"):
        LaunchConfig(args="--mute-audio")
    with pytest.raises(ValueError, match="executable_path"):
        LaunchConfig(executable_path="   ")
    with pytest.raises(ValueError, match="user_data_dir"):
        LaunchConfig(user_data_dir="")
    with pytest.raises(ValueError, match="max_contexts"):
        LaunchConfig(max_contexts=0)
    with pytest.raises(ValueError, match="screenshot_dir"):
        LaunchConfig(screenshot_dir="  ")
