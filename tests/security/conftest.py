"""Fixtures for real Chromium security and egress tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from darkwing_duck.browser.launcher import find_chromium_executable
from darkwing_duck.exceptions import BrowserLaunchError


@pytest.fixture(scope="session")
def chromium_executable() -> Path:
    try:
        return find_chromium_executable()
    except BrowserLaunchError as exc:
        pytest.skip(f"Chromium/Chrome not available in environment: {exc}")
