"""Unit tests verifying external egress proxy isolation against unapproved sockets."""

from __future__ import annotations

import asyncio
import urllib.error
import urllib.request

import pytest
from tests.fixtures.http_server import LocalTestServer

from darkwing_duck.policy import Policy
from darkwing_duck.security import EgressAllowlistProxy


async def test_egress_proxy_permits_allowlisted_and_blocks_disallowed() -> None:
    with LocalTestServer() as allowed_srv, LocalTestServer() as blocked_srv:
        allowed_port = int(allowed_srv.base_url.rsplit(":", 1)[1])
        policy = Policy(
            profile="restricted",
            allowed_hosts=[f"127.0.0.1:{allowed_port}"],
            allow_private_networks=True,
            respect_robots=False,
        )
        async with EgressAllowlistProxy(policy) as proxy:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy.url, "https": proxy.url})
            )

            def _fetch(url: str) -> bytes:
                with opener.open(url, timeout=3.0) as resp:
                    return bytes(resp.read())

            ok_body = await asyncio.to_thread(_fetch, f"{allowed_srv.base_url}/")
            assert b"Darkwing Integration Home" in ok_body

            with pytest.raises(urllib.error.HTTPError) as exc_info:
                await asyncio.to_thread(_fetch, f"{blocked_srv.base_url}/")
            assert exc_info.value.code == 403
            assert any("127.0.0.1" in target for target in proxy.blocked_targets)

        blocked_events = policy.audit.events(verdict="host_not_allowed")
        assert len(blocked_events) == 1
        assert blocked_events[0]["source"] == "proxy"


async def test_egress_proxy_blocks_connect_private_ips_under_restricted() -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        allow_private_networks=False,
        respect_robots=False,
    )
    async with EgressAllowlistProxy(policy) as proxy:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy._bound_port)
        writer.write(b"CONNECT 169.254.169.254:443 HTTP/1.1\r\nHost: 169.254.169.254:443\r\n\r\n")
        await writer.drain()
        status_line = await reader.readline()
        assert b"403 Forbidden" in status_line
        writer.close()
