"""Local allowlisting HTTP/CONNECT egress proxy for external network isolation."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .network_rules import (
    check_destination_network,
    is_blocked_ip,
    normalize_host,
    parse_ip_literal,
)

if TYPE_CHECKING:
    from ..policy import Policy

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        with contextlib.suppress(OSError):
            writer.close()


@dataclass
class EgressAllowlistProxy:
    """Asyncio HTTP + CONNECT proxy enforcing Policy rules before opening upstream sockets."""

    policy: Policy
    host: str = "127.0.0.1"
    port: int = 0

    _server: asyncio.Server | None = field(default=None, init=False, repr=False)
    _bound_port: int = field(default=0, init=False, repr=False)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set, init=False, repr=False)
    blocked_targets: list[str] = field(default_factory=list, init=False, repr=False)

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self._bound_port}"

    async def start(self) -> str:
        """Start listening for local proxy connections and return `http://host:port`."""
        if self._server is not None:
            return self.url
        self._server = await asyncio.start_server(
            self._handle_client_wrapper,
            host=self.host,
            port=self.port,
        )
        sock = self._server.sockets[0]
        self._bound_port = int(sock.getsockname()[1])
        return self.url

    async def stop(self) -> None:
        """Stop accepting connections and close active proxy tunnels."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def __aenter__(self) -> EgressAllowlistProxy:
        await self.start()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.stop()

    def _handle_client_wrapper(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.create_task(self._handle_client(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send_error(
        self, writer: asyncio.StreamWriter, status: int, reason: str, detail: str
    ) -> None:
        body = detail.encode("utf-8", errors="replace")
        head = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(head + body)
        await writer.drain()

    async def _dial_checked(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        literal = parse_ip_literal(host)
        if literal is not None:
            if not self.policy.allow_private_networks_effective and is_blocked_ip(literal):
                raise PermissionError(f"Blocked private IP {literal}")
            return await asyncio.open_connection(str(literal), port)

        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
        chosen_ip: str | None = None
        for family, _socktype, _proto, _canon, sockaddr in infos:
            raw_addr = sockaddr[0]
            if not isinstance(raw_addr, str):
                continue
            parsed = ipaddress.ip_address(raw_addr.split("%", 1)[0])
            if not self.policy.allow_private_networks_effective and is_blocked_ip(parsed):
                raise PermissionError(f"Host {host!r} resolved to blocked IP {parsed}")
            if chosen_ip is None and family in (socket.AF_INET, socket.AF_INET6):
                chosen_ip = str(parsed)
        if chosen_ip is None:
            raise OSError(f"Unable to resolve host {host!r}")
        return await asyncio.open_connection(chosen_ip, port)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if not raw_line:
                return
            parts = raw_line.decode("latin-1").strip().split()
            if len(parts) != 3:
                await self._send_error(writer, 400, "Bad Request", "Malformed request line")
                return
            method, target, version = parts
            headers: list[tuple[str, str]] = []
            while True:
                hline = await asyncio.wait_for(reader.readline(), timeout=10.0)
                if not hline or hline in (b"\r\n", b"\n"):
                    break
                decoded = hline.decode("latin-1").rstrip("\r\n")
                name, sep, val = decoded.partition(":")
                if sep:
                    headers.append((name.strip(), val.strip()))

            if method.upper() == "CONNECT":
                await self._handle_connect(target, reader, writer)
            else:
                await self._handle_http(method, target, version, headers, reader, writer)
        except (OSError, asyncio.TimeoutError, asyncio.CancelledError):
            pass
        finally:
            with contextlib.suppress(OSError):
                writer.close()

    async def _handle_connect(
        self,
        authority: str,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        if authority.startswith("["):
            end = authority.find("]")
            host_part = authority[1:end] if end != -1 else authority
            tail = authority[end + 1 :] if end != -1 else ""
            port = int(tail[1:]) if tail.startswith(":") and tail[1:].isdigit() else 443
        elif ":" in authority:
            host_part, _, pstr = authority.rpartition(":")
            port = int(pstr) if pstr.isdigit() else 443
        else:
            host_part, port = authority, 443

        synthetic_url = (
            f"https://[{host_part}]:{port}/"
            if ":" in host_part
            else f"https://{host_part}:{port}/"
        )
        net = check_destination_network(
            synthetic_url,
            allowed_rules=self.policy._host_rules,
            allowed_schemes=("https",),
            allow_private_networks=self.policy.allow_private_networks_effective,
            check_dns=self.policy.check_dns,
            fail_on_dns_error=self.policy.fail_on_dns_error,
        )
        if not net.allowed:
            self.blocked_targets.append(authority)
            self.policy.audit.record(
                "egress_blocked",
                origin=synthetic_url,
                verdict="host_not_allowed",
                detail=net.reason,
                action="navigate",
                source="proxy",
                reason_codes=[net.reason_code],
                outcome="denied",
                error_code=net.reason_code,
            )
            await self._send_error(
                client_writer, 403, "Forbidden", f"Blocked by egress proxy: {net.reason}"
            )
            return

        try:
            up_reader, up_writer = await self._dial_checked(net.host, port)
        except PermissionError as exc:
            self.blocked_targets.append(authority)
            await self._send_error(client_writer, 403, "Forbidden", str(exc))
            return
        except OSError as exc:
            await self._send_error(client_writer, 502, "Bad Gateway", str(exc))
            return

        self.policy.audit.record(
            "egress_allowed",
            origin=synthetic_url,
            verdict="allowed",
            action="navigate",
            source="proxy",
            reason_codes=["DESTINATION_ALLOWED"],
            outcome="success",
        )
        client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await client_writer.drain()
        await asyncio.gather(
            _pipe(client_reader, up_writer),
            _pipe(up_reader, client_writer),
            return_exceptions=True,
        )

    async def _handle_http(
        self,
        method: str,
        target: str,
        version: str,
        headers: list[tuple[str, str]],
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        parsed = urlsplit(target)
        url = target
        if not parsed.scheme:
            host_hdr = next((v for k, v in headers if k.lower() == "host"), "")
            url = f"http://{host_hdr}{target}"
            parsed = urlsplit(url)

        net = check_destination_network(
            url,
            allowed_rules=self.policy._host_rules,
            allowed_schemes=("http",),
            allow_private_networks=self.policy.allow_private_networks_effective,
            check_dns=self.policy.check_dns,
            fail_on_dns_error=self.policy.fail_on_dns_error,
        )
        if not net.allowed:
            self.blocked_targets.append(target)
            self.policy.audit.record(
                "egress_blocked",
                origin=url,
                verdict="host_not_allowed",
                detail=net.reason,
                action="navigate",
                source="proxy",
                reason_codes=[net.reason_code],
                outcome="denied",
                error_code=net.reason_code,
            )
            await self._send_error(
                client_writer, 403, "Forbidden", f"Blocked by egress proxy: {net.reason}"
            )
            return

        port = parsed.port or 80
        norm_host = normalize_host(parsed.hostname or net.host)
        try:
            up_reader, up_writer = await self._dial_checked(norm_host, port)
        except PermissionError as exc:
            self.blocked_targets.append(target)
            await self._send_error(client_writer, 403, "Forbidden", str(exc))
            return
        except OSError as exc:
            await self._send_error(client_writer, 502, "Bad Gateway", str(exc))
            return

        self.policy.audit.record(
            "egress_allowed",
            origin=url,
            verdict="allowed",
            action="navigate",
            source="proxy",
            reason_codes=["DESTINATION_ALLOWED"],
            outcome="success",
        )
        rel_path = parsed.path or "/"
        if parsed.query:
            rel_path = f"{rel_path}?{parsed.query}"

        out_lines = [f"{method} {rel_path} {version}"]
        for name, val in headers:
            if name.lower() in _HOP_BY_HOP_HEADERS:
                continue
            out_lines.append(f"{name}: {val}")
        out_lines.append("Connection: close")
        up_writer.write(("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1"))

        content_len = 0
        for name, val in headers:
            if name.lower() == "content-length" and val.isdigit():
                content_len = int(val)
                break
        if content_len > 0:
            body = await client_reader.readexactly(content_len)
            up_writer.write(body)
        await up_writer.drain()

        while True:
            chunk = await up_reader.read(65536)
            if not chunk:
                break
            client_writer.write(chunk)
            await client_writer.drain()
        up_writer.close()
