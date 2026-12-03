"""Real Chromium reliability tests: crashes, timeouts, detachment, and tab isolation."""

from __future__ import annotations

import contextlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from tests.fixtures.http_server import LocalTestServer

from darkwing_duck import (
    Browser,
    BrowserLaunchError,
    ConnectionClosedError,
    DarkwingTimeoutError,
    ElementNotFoundError,
    LaunchConfig,
    Policy,
)


def _start_slow_server() -> tuple[ThreadingHTTPServer, int]:
    class SlowHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/slow":
                time.sleep(0.5)
                body = b"<html><head><title>Slow Done</title></head><body>slow</body></html>"
            else:
                body = (
                    b"<!doctype html><html><head><title>Fast</title></head>"
                    b"<body><button id='target'>Hit</button></body></html>"
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    port = int(srv.server_address[1])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


def test_launch_invalid_executable_raises_browser_launch_error(tmp_path: Path) -> None:
    missing = tmp_path / "nonexistent-chrome"
    with pytest.raises(BrowserLaunchError):
        Browser.launch(
            policy=Policy(respect_robots=False),
            executable_path=missing,
        )


def test_unexpected_chromium_kill_surfaces_connection_closed(
    chromium_executable: Path,
    local_server: LocalTestServer,
) -> None:
    policy = Policy(allowed_hosts=["127.0.0.1"], respect_robots=False, requests_per_second=50.0)
    browser = Browser.launch(
        policy=policy,
        headless=True,
        executable_path=chromium_executable,
    )
    try:
        page = browser.new_page()
        page.goto(f"{local_server.base_url}/")
        assert page.title() == "Darkwing Integration Home"

        proc_mgr = browser._async._process_manager
        assert proc_mgr is not None
        profile_dir = proc_mgr._launched.profile_dir
        proc_mgr._launched.process.kill()
        proc_mgr._launched.process.wait(timeout=3.0)

        with pytest.raises(ConnectionClosedError):
            page.title()
    finally:
        browser.close()
    assert not profile_dir.exists()


def test_navigation_timeout_recovery_detachment_and_tab_isolation(
    chromium_executable: Path,
) -> None:
    srv, port = _start_slow_server()
    try:
        policy = Policy(
            profile="restricted",
            allowed_hosts=[f"127.0.0.1:{port}"],
            allow_private_networks=True,
            respect_robots=False,
            requests_per_second=50.0,
        )
        with Browser.launch(
            policy=policy,
            headless=True,
            executable_path=chromium_executable,
            config=LaunchConfig(
                headless=True,
                executable_path=chromium_executable,
                navigation_timeout_seconds=0.15,
            ),
        ) as browser:
            page_a = browser.new_page()
            page_b = browser.new_page()

            with pytest.raises(DarkwingTimeoutError):
                page_a.goto(f"http://127.0.0.1:{port}/slow", timeout=0.12)

            # Page recovers cleanly on subsequent valid navigation
            page_a.goto(f"http://127.0.0.1:{port}/fast", timeout=5.0)
            assert page_a.title() == "Fast"

            # Stale ElementHandle after DOM detachment raises ElementNotFoundError on interaction
            stale = page_a.query_selector("#target")
            assert stale is not None
            page_a.evaluate("document.getElementById('target').remove()")
            assert stale.is_visible() is False
            with pytest.raises(ElementNotFoundError):
                stale.click()

            # Closing page_a leaves page_b healthy
            page_b.goto(f"http://127.0.0.1:{port}/fast", timeout=5.0)
            page_a.close()
            assert page_a.is_closed() is True
            assert page_b.title() == "Fast"
    finally:
        srv.shutdown()
        srv.server_close()


def test_repeated_chromium_launch_and_close_cleanup(
    chromium_executable: Path,
    local_server: LocalTestServer,
) -> None:
    policy = Policy(allowed_hosts=["127.0.0.1"], respect_robots=False, requests_per_second=50.0)
    profile_dirs: list[Path] = []
    for _ in range(2):
        with Browser.launch(
            policy=policy,
            headless=True,
            executable_path=chromium_executable,
        ) as browser:
            proc_mgr = browser._async._process_manager
            assert proc_mgr is not None
            profile_dirs.append(proc_mgr._launched.profile_dir)
            page = browser.new_page()
            page.goto(f"{local_server.base_url}/")
            assert page.title() == "Darkwing Integration Home"

    for pdir in profile_dirs:
        assert not pdir.exists()
