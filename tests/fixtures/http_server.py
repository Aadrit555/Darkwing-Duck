"""Local deterministic HTTP server fixture for real Chromium integration tests."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _IntegrationHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(
        self,
        status: int,
        body: str,
        *,
        content_type: str = "text/html; charset=utf-8",
        headers: dict[str, str] | None = None,
    ) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if headers:
            for key, val in headers.items():
                self.send_header(key, val)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/robots.txt":
            self._send(
                200,
                "User-agent: *\nDisallow: /private/\nAllow: /\n",
                content_type="text/plain; charset=utf-8",
            )
        elif self.path == "/":
            self._send(
                200,
                """<!doctype html>
<html>
<head><title>Darkwing Integration Home</title></head>
<body>
  <h1 id="heading">Welcome</h1>
  <a id="next-link" href="/page2">Next Page</a>
  <a id="rate-link" href="/rate-limit">Trigger Rate Limit</a>
</body>
</html>""",
            )
        elif self.path == "/page2":
            self._send(
                200,
                "<!doctype html><html><head><title>Page Two</title></head>"
                "<body><p id='msg'>Arrived on page two</p></body></html>",
            )
        elif self.path == "/redirect-src":
            self._send(
                302,
                "",
                headers={"Location": "/page2"},
            )
        elif self.path == "/dom-lab":
            self._send(
                200,
                """<!doctype html>
<html>
<head>
  <title>DOM &amp; Input Lab</title>
  <style>
    body { margin: 0; padding: 24px; font-family: sans-serif; height: 2200px; }
    #hidden-box { display: none; }
    #btn { width: 140px; height: 40px; }
  </style>
</head>
<body>
  <input id="username" type="text" placeholder="Enter user" />
  <input id="disabled-input" type="text" disabled value="locked" />
  <input id="agree" type="checkbox" />
  <select id="role">
    <option value="viewer">Viewer</option>
    <option value="admin">Administrator</option>
  </select>
  <button id="btn" type="button">Action</button>
  <div id="click-log">none</div>
  <div id="dbl-log">0</div>
  <div id="key-log"></div>
  <div id="wheel-log">0</div>
  <div id="hidden-box">Hidden text</div>
  <ul id="items">
    <li class="row">Alpha</li>
    <li class="row">Beta</li>
    <li class="row">Gamma</li>
  </ul>
  <div style="margin-top: 1400px;">
    <button id="far-btn" type="button">Bottom</button>
  </div>
  <script>
    const btn = document.getElementById("btn");
    const clickLog = document.getElementById("click-log");
    const dblLog = document.getElementById("dbl-log");
    const keyLog = document.getElementById("key-log");
    const wheelLog = document.getElementById("wheel-log");
    btn.addEventListener("click", () => { clickLog.textContent = "clicked"; });
    btn.addEventListener("dblclick", () => {
      dblLog.textContent = String(Number(dblLog.textContent) + 1);
    });
    document.getElementById("username").addEventListener("keydown", (e) => {
      keyLog.textContent = e.key;
    });
    window.addEventListener("wheel", (e) => {
      wheelLog.textContent = String(Math.round(e.deltaY));
    });
  </script>
</body>
</html>""",
            )
        elif self.path == "/storage":
            self._send(
                200,
                "<!doctype html><html><head><title>Storage</title></head>"
                "<body><p>Context test</p></body></html>",
            )
        elif self.path == "/rate-limit":
            self._send(
                429,
                "<html><body>Too Many Requests</body></html>",
                headers={"Retry-After": "9"},
            )
        elif self.path == "/cf-header":
            self._send(
                403,
                "<html><body>Blocked</body></html>",
                headers={"CF-Mitigated": "challenge"},
            )
        elif self.path == "/cf-markup":
            self._send(
                200,
                "<html><body><div class='cf-chl-widget'>Verify you are human</div></body></html>",
            )
        elif self.path == "/denied":
            self._send(403, "<html><body>Forbidden</body></html>")
        elif self.path == "/boom":
            self._send(503, "<html><body>Service Unavailable</body></html>")
        else:
            self._send(404, "<html><body>Not Found</body></html>")


class LocalTestServer:
    """Context-managed local HTTP server bound to loopback 127.0.0.1."""

    def __init__(self) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _IntegrationHTTPHandler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def localhost_url(self) -> str:
        return f"http://localhost:{self.port}"

    def __enter__(self) -> LocalTestServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)
