"""Fixtures for real Chromium integration tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.fixtures.http_server import LocalTestServer

from darkwing_duck.browser.launcher import find_chromium_executable
from darkwing_duck.exceptions import BrowserLaunchError


@pytest.fixture(scope="session")
def chromium_executable() -> Path:
    try:
        return find_chromium_executable()
    except BrowserLaunchError as exc:
        pytest.skip(f"Chromium/Chrome not available in environment: {exc}")


@pytest.fixture(scope="session")
def local_server() -> Iterator[LocalTestServer]:
    with LocalTestServer() as server:
        yield server
