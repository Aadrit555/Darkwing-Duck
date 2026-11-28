"""Async WebSocket transport abstraction and websockets-backed implementation."""

from __future__ import annotations

import contextlib
from typing import Any, Protocol

from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from ..exceptions import ConnectionClosedError

_DEFAULT_MAX_FRAME_SIZE = 64 * 1024 * 1024  # 64 MiB for large DOM/page responses


class WebSocketTransport(Protocol):
    """Minimal async WebSocket transport interface required by CDPConnection."""

    async def send(self, payload: str) -> None:
        """Send a single text frame."""

    async def recv(self) -> str | bytes:
        """Receive the next WebSocket frame."""

    async def close(self) -> None:
        """Close the WebSocket connection cleanly."""

    @property
    def is_closed(self) -> bool:
        """Return True once the transport has been closed."""


class WebsocketsAsyncTransport:
    """WebSocketTransport backed by websockets.asyncio.client."""

    def __init__(self, ws: ClientConnection) -> None:
        self._ws = ws
        self._closed = False

    @classmethod
    async def connect(
        cls,
        ws_url: str,
        *,
        open_timeout: float = 10.0,
        max_size: int | None = _DEFAULT_MAX_FRAME_SIZE,
    ) -> WebsocketsAsyncTransport:
        """Connect to a Chromium CDP WebSocket endpoint."""
        try:
            ws = await ws_connect(
                ws_url,
                open_timeout=open_timeout,
                max_size=max_size,
            )
        except (OSError, TimeoutError, WebSocketException) as exc:
            raise ConnectionClosedError(
                f"Failed to connect to CDP WebSocket {ws_url}: {exc}"
            ) from exc
        return cls(ws)

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def send(self, payload: str) -> None:
        if self._closed:
            raise ConnectionClosedError("CDP WebSocket transport is closed")
        try:
            await self._ws.send(payload)
        except (ConnectionClosed, OSError, WebSocketException) as exc:
            self._closed = True
            raise ConnectionClosedError(f"CDP WebSocket send failed: {exc}") from exc

    async def recv(self) -> str | bytes:
        if self._closed:
            raise ConnectionClosedError("CDP WebSocket transport is closed")
        try:
            data: Any = await self._ws.recv()
        except (ConnectionClosed, OSError, WebSocketException) as exc:
            self._closed = True
            raise ConnectionClosedError(f"CDP WebSocket closed: {exc}") from exc
        if isinstance(data, (str, bytes)):
            return data
        return bytes(data)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(ConnectionClosed, OSError, WebSocketException):
            await self._ws.close()
