"""Unit tests for CDP NetworkMonitor, Fetch policy gating, and redirect/response tracking."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from darkwing_duck.cdp.connection import CDPConnection, CDPSession
from darkwing_duck.cdp.events import EventDispatcher
from darkwing_duck.exceptions import ChallengeEncountered, ConnectionClosedError, HostNotAllowed
from darkwing_duck.network import NetworkMonitor, Request, Response
from darkwing_duck.policy import Policy


class _FakeSessionTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def send(self, payload: str) -> None:
        req = json.loads(payload)
        self.sent.append(req)
        self._queue.put_nowait(
            json.dumps({"id": req["id"], "sessionId": req.get("sessionId"), "result": {}})
        )

    def push_event(self, method: str, params: dict[str, Any], session_id: str = "S1") -> None:
        self._queue.put_nowait(
            json.dumps({"method": method, "params": params, "sessionId": session_id})
        )

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__EOF__":
            self._closed = True
            raise ConnectionClosedError("EOF")
        return item

    async def close(self) -> None:
        self._closed = True
        self._queue.put_nowait("__EOF__")


def _setup_session(
    policy: Policy,
) -> tuple[CDPConnection, CDPSession, _FakeSessionTransport, NetworkMonitor, EventDispatcher]:
    transport = _FakeSessionTransport()
    conn = CDPConnection(transport)
    conn.start()
    session = conn.create_session("S1")
    dispatcher = EventDispatcher()
    monitor = NetworkMonitor(session, policy, dispatcher=dispatcher)
    return conn, session, transport, monitor, dispatcher


async def test_fetch_interception_enforces_allowlist_and_subresource_passthrough() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    conn, _, transport, monitor, _ = _setup_session(policy)
    await monitor.enable()

    # Allowed Document request -> Fetch.continueRequest
    transport.push_event(
        "Fetch.requestPaused",
        {
            "requestId": "fetch-1",
            "request": {"url": "https://example.com/start"},
            "resourceType": "Document",
        },
    )
    # Blocked Document request -> Fetch.failRequest(Aborted) + HostNotAllowed recorded
    transport.push_event(
        "Fetch.requestPaused",
        {
            "requestId": "fetch-2",
            "request": {"url": "https://evil.org/phish"},
            "resourceType": "Document",
        },
    )
    # Non-Document subresource -> Fetch.continueRequest regardless of host
    transport.push_event(
        "Fetch.requestPaused",
        {
            "requestId": "fetch-3",
            "request": {"url": "https://cdn.other.org/script.js"},
            "resourceType": "Script",
        },
    )
    await asyncio.sleep(0.05)

    fetch_cmds = [
        c
        for c in transport.sent
        if c["method"].startswith("Fetch.") and c["method"] != "Fetch.enable"
    ]
    by_id = {c["params"]["requestId"]: c for c in fetch_cmds}
    assert {rid: cmd["method"] for rid, cmd in by_id.items()} == {
        "fetch-1": "Fetch.continueRequest",
        "fetch-2": "Fetch.failRequest",
        "fetch-3": "Fetch.continueRequest",
    }
    assert by_id["fetch-2"]["params"]["errorReason"] == "Aborted"
    assert isinstance(monitor.pop_blocked_error(), HostNotAllowed)

    await monitor.close()
    await conn.close()


async def test_network_monitor_tracks_redirects_responses_and_failures() -> None:
    policy = Policy(respect_robots=False)
    conn, _, transport, monitor, dispatcher = _setup_session(policy)
    await monitor.enable()

    requests_seen: list[Request] = []
    responses_seen: list[Response] = []
    failures_seen: list[tuple[Any, str]] = []
    dispatcher.on("request", requests_seen.append)
    dispatcher.on("response", responses_seen.append)
    dispatcher.on("requestfailed", failures_seen.append)

    # Initial request followed by 302 redirect to rate-limited endpoint
    transport.push_event(
        "Network.requestWillBeSent",
        {
            "requestId": "req-1",
            "loaderId": "L-1",
            "frameId": "F-1",
            "type": "Document",
            "wallTime": 100.5,
            "request": {"url": "https://example.com/old", "method": "GET", "headers": {}},
        },
    )
    transport.push_event(
        "Network.requestWillBeSent",
        {
            "requestId": "req-1",
            "loaderId": "L-1",
            "frameId": "F-1",
            "type": "Document",
            "wallTime": 100.6,
            "request": {"url": "https://example.com/new?secret=1", "method": "GET", "headers": {}},
            "redirectResponse": {
                "url": "https://example.com/old",
                "status": 302,
                "headers": {"Location": "/new"},
            },
        },
    )
    transport.push_event(
        "Network.responseReceived",
        {
            "requestId": "req-1",
            "loaderId": "L-1",
            "frameId": "F-1",
            "type": "Document",
            "response": {
                "url": "https://example.com/new?secret=1",
                "status": 429,
                "statusText": "Too Many Requests",
                "headers": {"Retry-After": "11"},
                "mimeType": "text/html",
                "timing": {"requestTime": 100.6},
            },
        },
    )
    transport.push_event(
        "Network.loadingFailed",
        {
            "requestId": "req-2",
            "type": "XHR",
            "errorText": "net::ERR_FAILED",
        },
    )
    await asyncio.sleep(0.05)

    assert len(requests_seen) == 2
    assert len(requests_seen[1].redirect_chain) == 1
    assert requests_seen[1].redirect_chain[0].status == 302

    assert len(responses_seen) == 1
    resp = responses_seen[0]
    assert resp.status == 429
    assert resp.headers == {"retry-after": "11"}
    assert resp.verdict is not None
    assert resp.verdict.kind == "rate_limited"
    assert resp.verdict.retry_after == 11.0
    assert monitor.get_response_for_loader("L-1") is resp
    assert len(failures_seen) == 1

    # Audit log sanitized URL path & query string
    events = policy.audit.events()
    assert len(events) == 1
    assert events[0]["origin"] == "https://example.com"
    assert events[0]["retry_after_seconds"] == 11.0
    assert "secret" not in str(events[0])

    with pytest.raises(ChallengeEncountered) as exc_info:
        monitor.inspect_challenge_markup(
            "<div>Verify you are human</div>",
            url="https://example.com/new",
            status=200,
        )
    assert exc_info.value.marker == "verify you are human"

    await monitor.close()
    await conn.close()
