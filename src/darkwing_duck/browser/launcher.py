"""Chromium executable discovery, DevToolsActivePort parsing, and secure spawning."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

from ..config import LaunchConfig
from ..exceptions import BrowserLaunchError

_ENV_BIN_VARS = ("DARKWING_CHROMIUM_PATH", "CHROME_PATH", "CHROMIUM_PATH")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_URLOPEN = urllib.request.urlopen


def _candidate_executable_paths() -> list[Path]:
    candidates: list[Path] = []
    if sys.platform == "win32":
        roots = [
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_paths = (
            "Google/Chrome/Application/chrome.exe",
            "Chromium/Application/chrome.exe",
            "Google/Chrome Beta/Application/chrome.exe",
            "Microsoft/Edge/Application/msedge.exe",
        )
        for root in roots:
            if root:
                for rel in rel_paths:
                    candidates.append(Path(root) / rel)
        for cmd in ("chrome.exe", "chromium.exe", "msedge.exe"):
            found = shutil.which(cmd)
            if found:
                candidates.append(Path(found))
    elif sys.platform == "darwin":
        app_paths = (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        )
        for p in app_paths:
            candidates.append(Path(p))
            candidates.append(Path.home() / p.lstrip("/"))
        for cmd in ("google-chrome", "chromium"):
            found = shutil.which(cmd)
            if found:
                candidates.append(Path(found))
    else:
        for cmd in (
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
            "microsoft-edge",
        ):
            found = shutil.which(cmd)
            if found:
                candidates.append(Path(found))
        for p in (
            "/usr/bin/google-chrome",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
        ):
            candidates.append(Path(p))
    return candidates


def find_chromium_executable(executable_path: str | Path | None = None) -> Path:
    """Locate a Chromium or Google Chrome executable cleanly across platforms."""
    if executable_path is not None:
        raw = str(executable_path).strip()
        candidate = Path(raw)
        if candidate.is_file():
            return candidate
        if "/" not in raw and "\\" not in raw:
            resolved = shutil.which(raw)
            if resolved and Path(resolved).is_file():
                return Path(resolved)
        raise BrowserLaunchError(f"Configured Chromium executable not found: {executable_path}")

    for env_var in _ENV_BIN_VARS:
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            env_path = Path(env_val)
            if env_path.is_file():
                return env_path
            raise BrowserLaunchError(
                f"Chromium executable from {env_var} does not exist: {env_val}"
            )

    for candidate in _candidate_executable_paths():
        if candidate.is_file():
            return candidate

    raise BrowserLaunchError(
        "Could not locate Google Chrome or Chromium executable. "
        "Install Chrome/Chromium or pass LaunchConfig(executable_path=...)."
    )


def parse_devtools_active_port(port_file: Path) -> tuple[int, str]:
    """Parse Chromium's DevToolsActivePort file into (port, websocket_path)."""
    try:
        raw = port_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise BrowserLaunchError(f"Failed reading {port_file}: {exc}") from exc

    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) < 2:
        raise BrowserLaunchError(f"Incomplete DevToolsActivePort file: {port_file}")

    try:
        port = int(lines[0])
    except ValueError as exc:
        raise BrowserLaunchError(f"Invalid port in DevToolsActivePort: {lines[0]!r}") from exc
    if port < 1 or port > 65535:
        raise BrowserLaunchError(f"Port out of range in DevToolsActivePort: {port}")

    ws_path = lines[1]
    if not ws_path.startswith("/"):
        raise BrowserLaunchError(f"Invalid WebSocket path in DevToolsActivePort: {ws_path!r}")
    return port, ws_path


def discover_ws_endpoint(endpoint_url: str, *, timeout: float = 5.0) -> str:
    """Resolve a ws://, wss://, or http://localhost:<port> endpoint to a CDP WebSocket URL."""
    parsed = urlsplit(endpoint_url.strip())
    scheme = parsed.scheme.lower()
    if scheme in ("ws", "wss"):
        if not parsed.hostname:
            raise BrowserLaunchError(f"Malformed WebSocket endpoint: {endpoint_url}")
        return endpoint_url.strip()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise BrowserLaunchError(f"Unsupported CDP endpoint URL: {endpoint_url}")

    origin = f"{scheme}://{parsed.netloc}"
    version_url = f"{origin}/json/version"
    host = parsed.hostname.strip("[]").lower()
    try:
        if host in _LOOPBACK_HOSTS and urllib.request.urlopen is _DEFAULT_URLOPEN:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            resp_ctx = opener.open(version_url, timeout=timeout)
        else:
            resp_ctx = urllib.request.urlopen(version_url, timeout=timeout)
        with resp_ctx as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise BrowserLaunchError(
            f"Failed querying Chromium CDP discovery endpoint {version_url}: {exc}"
        ) from exc

    ws_url = payload.get("webSocketDebuggerUrl") if isinstance(payload, dict) else None
    if not isinstance(ws_url, str) or not ws_url.startswith(("ws://", "wss://")):
        raise BrowserLaunchError(
            f"Discovery endpoint {version_url} did not return a valid webSocketDebuggerUrl"
        )
    return ws_url


def build_chromium_command(
    executable: Path,
    profile_dir: Path,
    config: LaunchConfig,
) -> list[str]:
    """Build Chromium CLI arguments enforcing localhost-only ephemeral CDP debugging."""
    cmd = [
        str(executable),
        "--remote-debugging-port=0",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-default-apps",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
    ]
    if config.headless:
        cmd.append("--headless=new")
    cmd.extend(config.args)
    cmd.append("about:blank")
    return cmd


@dataclass
class LaunchedChromium:
    """Handle to a spawned Chromium OS process and its discovered CDP WebSocket URL."""

    process: subprocess.Popen[bytes]
    executable: Path
    profile_dir: Path
    is_temporary_profile: bool
    ws_url: str
    port: int
    stderr_file: IO[bytes] | None = None


def _is_loopback_port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def _read_stderr_tail(stderr_file: IO[bytes] | None, limit: int = 2048) -> str:
    if stderr_file is None:
        return ""
    try:
        stderr_file.flush()
        stderr_file.seek(0)
        data = stderr_file.read()
        return data[-limit:].decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


async def launch_chromium(config: LaunchConfig) -> LaunchedChromium:
    """Spawn Chromium cleanly, wait for DevToolsActivePort, and return LaunchedChromium."""
    executable = find_chromium_executable(config.executable_path)
    if config.user_data_dir is None:
        profile_dir = Path(tempfile.mkdtemp(prefix="darkwing-duck-profile-"))
        is_temp = True
    else:
        profile_dir = Path(config.user_data_dir)
        profile_dir.mkdir(parents=True, exist_ok=True)
        is_temp = False

    port_file = profile_dir / "DevToolsActivePort"
    pre_mtime_ns: int | None = None
    if port_file.exists():
        try:
            pre_mtime_ns = port_file.stat().st_mtime_ns
        except OSError:
            pre_mtime_ns = None

    cmd = build_chromium_command(executable, profile_dir, config)
    env = os.environ.copy()
    if config.env:
        env.update(config.env)

    # Held open for the Chromium child process stderr; closed on failure or in manager.stop().
    stderr_file: IO[bytes] = tempfile.TemporaryFile(mode="w+b")  # noqa: SIM115
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
            env=env,
        )
    except OSError as exc:
        stderr_file.close()
        if is_temp:
            shutil.rmtree(profile_dir, ignore_errors=True)
        raise BrowserLaunchError(f"Failed to start Chromium {executable}: {exc}") from exc

    deadline = time.monotonic() + config.startup_timeout_seconds
    try:
        while time.monotonic() < deadline:
            exit_code = proc.poll()
            if exit_code is not None:
                detail = _read_stderr_tail(stderr_file)
                msg = f"Chromium exited prematurely with code {exit_code}"
                if detail:
                    msg = f"{msg}: {detail}"
                raise BrowserLaunchError(msg)

            if port_file.is_file():
                try:
                    stat = port_file.stat()
                    if pre_mtime_ns is None or stat.st_mtime_ns != pre_mtime_ns:
                        port, ws_path = parse_devtools_active_port(port_file)
                        if await asyncio.to_thread(_is_loopback_port_open, port):
                            ws_url = f"ws://127.0.0.1:{port}{ws_path}"
                            return LaunchedChromium(
                                process=proc,
                                executable=executable,
                                profile_dir=profile_dir,
                                is_temporary_profile=is_temp,
                                ws_url=ws_url,
                                port=port,
                                stderr_file=stderr_file,
                            )
                except (OSError, BrowserLaunchError):
                    pass

            await asyncio.sleep(0.05)

        detail = _read_stderr_tail(stderr_file)
        msg = (
            f"Timed out after {config.startup_timeout_seconds}s waiting for "
            f"DevToolsActivePort in {profile_dir}"
        )
        if detail:
            msg = f"{msg}: {detail}"
        raise BrowserLaunchError(msg)
    except Exception:
        if proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                await asyncio.to_thread(proc.wait, 2.0)
        stderr_file.close()
        if is_temp:
            shutil.rmtree(profile_dir, ignore_errors=True)
        raise
