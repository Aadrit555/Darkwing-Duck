"""Managed Chromium process lifecycle and temporary profile cleanup."""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

from .launcher import LaunchedChromium


class BrowserProcessManager:
    """Supervises a LaunchedChromium subprocess, unexpected exits, and clean teardown."""

    def __init__(self, launched: LaunchedChromium) -> None:
        self._launched = launched
        self._closed = False
        self._monitor_task: asyncio.Task[None] | None = None

    @property
    def ws_url(self) -> str:
        return self._launched.ws_url

    @property
    def port(self) -> int:
        return self._launched.port

    @property
    def is_running(self) -> bool:
        return self._launched.process.poll() is None

    def start_monitor(self, on_unexpected_exit: Callable[[int], Any]) -> None:
        """Poll process liveness asynchronously and notify callback on unexpected termination."""
        if self._monitor_task is not None:
            return

        async def _watch() -> None:
            try:
                while not self._closed:
                    code = self._launched.process.poll()
                    if code is not None:
                        if not self._closed:
                            on_unexpected_exit(code)
                        return
                    await asyncio.sleep(0.25)
            except asyncio.CancelledError:
                return

        self._monitor_task = asyncio.create_task(_watch(), name="darkwing-proc-monitor")

    async def stop(self, *, grace_seconds: float = 3.0) -> None:
        """Wait for Chromium exit, terminate/kill if needed, and clean temporary profiles."""
        if self._closed:
            return
        self._closed = True

        if self._monitor_task is not None and not self._monitor_task.done():
            self._monitor_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._monitor_task
            self._monitor_task = None

        proc = self._launched.process
        if proc.poll() is None:
            try:
                await asyncio.to_thread(proc.wait, grace_seconds)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, 2.0)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        proc.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                        await asyncio.to_thread(proc.wait, 2.0)

        if self._launched.stderr_file is not None:
            with contextlib.suppress(OSError):
                self._launched.stderr_file.close()
            self._launched.stderr_file = None

        if self._launched.is_temporary_profile:
            await self._remove_temp_profile()

    async def _remove_temp_profile(self) -> None:
        profile = self._launched.profile_dir
        if not profile.exists():
            return
        # On Windows, Crashpad/subprocesses can briefly hold directory locks after exit
        for _ in range(10):
            try:
                await asyncio.to_thread(shutil.rmtree, profile)
                return
            except OSError:
                await asyncio.sleep(0.05)
        await asyncio.to_thread(shutil.rmtree, profile, True)
