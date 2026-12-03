"""Browser launch configuration and security validation."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def _require_positive_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return numeric


def _require_non_negative_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return numeric


def _require_positive_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _validate_chromium_args(args: Sequence[str]) -> tuple[str, ...]:
    if isinstance(args, (str, bytes)):
        raise ValueError("args must be a sequence of CLI flags, not a string")
    validated: list[str] = []
    for raw_arg in args:
        if not isinstance(raw_arg, str) or not raw_arg.strip():
            raise ValueError("args entries must be non-empty strings")
        flag = raw_arg.strip()
        lower = flag.lower()
        if lower.startswith("--remote-debugging-port"):
            raise ValueError(
                "--remote-debugging-port is managed automatically by Darkwing-Duck"
            )
        if lower.startswith("--user-data-dir"):
            raise ValueError("Use user_data_dir instead of passing --user-data-dir in args")
        if lower.startswith("--remote-debugging-address"):
            _, sep, addr = lower.partition("=")
            if not sep or addr not in _LOOPBACK_HOSTS:
                raise ValueError(
                    "--remote-debugging-address must remain bound to a loopback address"
                )
        if lower == "--disable-web-security":
            raise ValueError("--disable-web-security is not permitted by Darkwing-Duck")
        validated.append(flag)
    return tuple(validated)


@dataclass(frozen=True)
class LaunchConfig:
    """Configuration for launching and connecting to a managed Chromium instance."""

    headless: bool = True
    executable_path: str | Path | None = None
    user_data_dir: str | Path | None = None
    args: Sequence[str] = ()
    slow_mo_ms: float = 0.0
    startup_timeout_seconds: float = 15.0
    command_timeout_seconds: float = 30.0
    navigation_timeout_seconds: float = 30.0
    viewport_width: int = 1280
    viewport_height: int = 720
    max_contexts: int = 16
    max_pages: int = 32
    max_output_chars: int = 16_000
    max_pending_commands: int = 256
    max_event_listeners: int = 256
    max_screenshot_bytes: int = 5 * 1024 * 1024
    screenshot_dir: str | Path | None = None
    env: Mapping[str, str] | None = field(default=None)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "slow_mo_ms",
            _require_non_negative_float(self.slow_mo_ms, "slow_mo_ms"),
        )
        object.__setattr__(
            self,
            "startup_timeout_seconds",
            _require_positive_float(self.startup_timeout_seconds, "startup_timeout_seconds"),
        )
        object.__setattr__(
            self,
            "command_timeout_seconds",
            _require_positive_float(self.command_timeout_seconds, "command_timeout_seconds"),
        )
        object.__setattr__(
            self,
            "navigation_timeout_seconds",
            _require_positive_float(
                self.navigation_timeout_seconds, "navigation_timeout_seconds"
            ),
        )
        for field_name in (
            "viewport_width",
            "viewport_height",
            "max_contexts",
            "max_pages",
            "max_output_chars",
            "max_pending_commands",
            "max_event_listeners",
            "max_screenshot_bytes",
        ):
            object.__setattr__(
                self,
                field_name,
                _require_positive_int(getattr(self, field_name), field_name),
            )
        object.__setattr__(self, "args", _validate_chromium_args(self.args))

        if self.executable_path is not None:
            exe_str = str(self.executable_path).strip()
            if not exe_str:
                raise ValueError("executable_path must not be empty")
            object.__setattr__(self, "executable_path", Path(exe_str))

        if self.user_data_dir is not None:
            profile_str = str(self.user_data_dir).strip()
            if not profile_str:
                raise ValueError("user_data_dir must not be empty")
            object.__setattr__(self, "user_data_dir", Path(profile_str))

        if self.screenshot_dir is not None:
            shot_str = str(self.screenshot_dir).strip()
            if not shot_str:
                raise ValueError("screenshot_dir must not be empty")
            object.__setattr__(self, "screenshot_dir", Path(shot_str))
