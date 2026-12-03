"""Real Chromium security tests for redirects, frames, subresources, popups, and egress."""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from darkwing_duck import Browser, HostNotAllowed, LaunchConfig, Policy
from darkwing_duck.browser import AsyncBrowser
from darkwing_duck.security import EgressAllowlistProxy


class _DualServer:
    def __init__(self) -> None:
        self.blocked_hits: list[str] = []
        parent = self

        class BlockedHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                parent.blocked_hits.append(self.path)
                body = (
                    b"console.log('pwned');" if self.path.endswith(".js") else b"<h1>Blocked</h1>"
                )
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.blocked_srv = ThreadingHTTPServer(("127.0.0.1", 0), BlockedHandler)
        blocked_port = int(self.blocked_srv.server_address[1])
        blocked_base = f"http://127.0.0.1:{blocked_port}"

        class AllowedHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/redirect-evil":
                    self.send_response(302)
                    self.send_header("Location", f"{blocked_base}/stolen")
                    self.end_headers()
                    return
                if self.path == "/with-subresources":
                    html = (
                        "<!doctype html><html><body>"
                        f"<script src='{blocked_base}/evil.js'></script>"
                        f"<iframe src='{blocked_base}/frame'></iframe>"
                        f"<button id='pop' onclick=\"window.open('{blocked_base}/popup')\">"
                        "Go</button>"
                        "<div id='ok'>Allowed</div>"
                        "</body></html>"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return
                body = b"<!doctype html><html><body>Allowed Home</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.allowed_srv = ThreadingHTTPServer(("127.0.0.1", 0), AllowedHandler)
        self.allowed_port = int(self.allowed_srv.server_address[1])
        self.allowed_url = f"http://127.0.0.1:{self.allowed_port}"
        self.blocked_url = blocked_base
        self._threads = [
            threading.Thread(target=self.allowed_srv.serve_forever, daemon=True),
            threading.Thread(target=self.blocked_srv.serve_forever, daemon=True),
        ]

    def __enter__(self) -> _DualServer:
        for t in self._threads:
            t.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.allowed_srv.shutdown()
        self.allowed_srv.server_close()
        self.blocked_srv.shutdown()
        self.blocked_srv.server_close()


def test_real_chromium_blocks_redirect_subresources_frames_and_popups(
    chromium_executable: Path,
) -> None:
    with _DualServer() as dual:
        policy = Policy(
            profile="restricted",
            allowed_hosts=[f"127.0.0.1:{dual.allowed_port}"],
            allow_private_networks=True,
            respect_robots=False,
            requests_per_second=50.0,
        )
        with Browser.launch(
            policy=policy,
            headless=True,
            executable_path=chromium_executable,
        ) as browser:
            page = browser.new_page()

            # 4. Redirect from allowed host -> disallowed host must be blocked pre-request
            with pytest.raises(HostNotAllowed):
                page.goto(f"{dual.allowed_url}/redirect-evil")
            assert dual.blocked_hits == []

            # 5, 6, 7. Disallowed <script>, <iframe>, and window.open popup never reach blocked_srv
            page.goto(f"{dual.allowed_url}/with-subresources")
            assert page.locator("#ok").text_content() == "Allowed"
            page.locator("#pop").click()
            page.wait_for_timeout(150)
            assert dual.blocked_hits == []


async def test_real_chromium_external_egress_proxy_isolation(
    chromium_executable: Path,
) -> None:
    with _DualServer() as dual:
        policy = Policy(
            profile="restricted",
            allowed_hosts=[f"127.0.0.1:{dual.allowed_port}"],
            allow_private_networks=True,
            respect_robots=False,
            requests_per_second=50.0,
        )
        # 18. External proxy layer denies disallowed server at socket/HTTP level even if queried
        async with EgressAllowlistProxy(policy) as proxy:
            cfg = LaunchConfig(
                headless=True,
                executable_path=chromium_executable,
                args=[
                    f"--proxy-server={proxy.url}",
                    "--proxy-bypass-list=<-loopback>",
                ],
            )
            async with await AsyncBrowser.launch(policy=policy, config=cfg) as browser:
                page = await browser.new_page()
                resp = await page.goto(f"{dual.allowed_url}/")
                assert resp is not None and resp.status == 200
                with pytest.raises(HostNotAllowed):
                    await page.goto(f"{dual.blocked_url}/stolen")
                await asyncio.sleep(0.05)
                assert dual.blocked_hits == []
