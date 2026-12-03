"""Native multiplexed CDP connection and target session management."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..exceptions import (
    CDPError,
    ConnectionClosedError,
    DarkwingTimeoutError,
    ResourceLimitError,
)
from .events import EventDispatcher, EventHandler
from .protocol import (
    CDPEventMessage,
    CDPResponseMessage,
    RequestIdGenerator,
    decode_message,
    encode_command,
)
from .transport import WebsocketsAsyncTransport, WebSocketTransport


@dataclass
class _PendingCommand:
    method: str
    session_id: str | None
    future: asyncio.Future[dict[str, Any]]


class CDPSession:
    """Target-scoped CDP session multiplexed over a parent CDPConnection."""

    def __init__(
        self,
        connection: CDPConnection,
        session_id: str,
        *,
        max_event_listeners: int = 256,
    ) -> None:
        self._connection = connection
        self.session_id = session_id
        self._events = EventDispatcher(max_listeners=max_event_listeners)
        self._closed = False

    @property
    def is_closed(self) -> bool:
        return self._closed or self._connection.is_closed

    async def send(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if self._closed:
            raise ConnectionClosedError(f"CDP session {self.session_id!r} is closed")
        return await self._connection.send(
            method,
            params,
            session_id=self.session_id,
            timeout=timeout,
        )

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.on(event, handler)

    def once(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.once(event, handler)

    def off(self, event: str, handler: EventHandler) -> None:
        self._events.off(event, handler)

    async def wait_for(
        self,
        event: str,
        *,
        predicate: Callable[[Any], bool] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return await self._events.wait_for(event, predicate=predicate, timeout=timeout)

    def _emit_event(self, method: str, params: dict[str, Any]) -> None:
        self._events.emit(method, params)

    async def close(self, exc: BaseException | None = None) -> None:
        if self._closed:
            return
        self._closed = True
        await self._events.close(
            exc or ConnectionClosedError(f"CDP session {self.session_id!r} closed")
        )


class CDPConnection:
    """Async CDP WebSocket multiplexer correlating commands and routing target sessions."""

    def __init__(
        self,
        transport: WebSocketTransport,
        *,
        default_timeout: float | None = 30.0,
        max_pending_commands: int = 256,
        max_event_listeners: int = 256,
    ) -> None:
        if max_pending_commands < 1:
            raise ValueError("max_pending_commands must be >= 1")
        if max_event_listeners < 1:
            raise ValueError("max_event_listeners must be >= 1")
        self._transport = transport
        self._default_timeout: float | None = default_timeout
        self._max_pending_commands = max_pending_commands
        self._max_event_listeners = max_event_listeners
        self._id_gen = RequestIdGenerator()
        self._send_lock = asyncio.Lock()
        self._pending: dict[int, _PendingCommand] = {}
        self._sessions: dict[str, CDPSession] = {}
        self._events = EventDispatcher(max_listeners=max_event_listeners)
        self._malformed_frame_count = 0
        self._closed = False
        self._reader_task: asyncio.Task[None] | None = None

    @property
    def malformed_frame_count(self) -> int:
        return self._malformed_frame_count

    @property
    def pending_command_count(self) -> int:
        return len(self._pending)

    @classmethod
    async def connect(
        cls,
        ws_url: str,
        *,
        open_timeout: float = 10.0,
        default_timeout: float | None = 30.0,
        transport: WebSocketTransport | None = None,
        max_pending_commands: int = 256,
        max_event_listeners: int = 256,
    ) -> CDPConnection:
        """Open a CDP connection and start its background frame reader loop."""
        ws_transport = (
            transport
            if transport is not None
            else await WebsocketsAsyncTransport.connect(ws_url, open_timeout=open_timeout)
        )
        conn = cls(
            ws_transport,
            default_timeout=default_timeout,
            max_pending_commands=max_pending_commands,
            max_event_listeners=max_event_listeners,
        )
        conn.start()
        return conn

    def start(self) -> None:
        """Start the background reader loop if not already started."""
        if self._reader_task is None and not self._closed:
            self._reader_task = asyncio.create_task(
                self._reader_loop(),
                name="darkwing-cdp-reader",
            )

    @property
    def is_closed(self) -> bool:
        return self._closed or self._transport.is_closed

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.on(event, handler)

    def once(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.once(event, handler)

    def off(self, event: str, handler: EventHandler) -> None:
        self._events.off(event, handler)

    async def wait_for(
        self,
        event: str,
        *,
        predicate: Callable[[Any], bool] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return await self._events.wait_for(event, predicate=predicate, timeout=timeout)

    def create_session(self, session_id: str) -> CDPSession:
        """Register or return an existing CDPSession for session_id."""
        existing = self._sessions.get(session_id)
        if existing is not None:
            return existing
        session = CDPSession(self, session_id, max_event_listeners=self._max_event_listeners)
        self._sessions[session_id] = session
        return session

    def get_session(self, session_id: str) -> CDPSession | None:
        return self._sessions.get(session_id)

    async def remove_session(
        self,
        session_id: str,
        *,
        exc: BaseException | None = None,
    ) -> None:
        """Close and remove a target session, failing any pending commands bound to it."""
        session = self._sessions.pop(session_id, None)
        close_exc = exc or ConnectionClosedError(f"CDP session {session_id!r} detached")
        for cmd_id, pending in list(self._pending.items()):
            if pending.session_id == session_id:
                self._pending.pop(cmd_id, None)
                if not pending.future.done():
                    pending.future.set_exception(close_exc)
        if session is not None:
            await session.close(close_exc)

    async def send(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a CDP command and await its correlated result."""
        if self.is_closed:
            raise ConnectionClosedError("CDP connection is closed")
        if len(self._pending) >= self._max_pending_commands:
            raise ResourceLimitError(
                "Pending CDP command limit exceeded "
                f"(max_pending_commands={self._max_pending_commands})"
            )

        self.start()
        cmd_id = self._id_gen.next_id()
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[cmd_id] = _PendingCommand(
            method=method,
            session_id=session_id,
            future=future,
        )

        payload = encode_command(cmd_id, method, params, session_id=session_id)
        try:
            async with self._send_lock:
                await self._transport.send(payload)
        except Exception as exc:
            self._pending.pop(cmd_id, None)
            if not future.done():
                future.cancel()
            if isinstance(exc, ConnectionClosedError):
                raise
            raise ConnectionClosedError(f"Failed sending CDP command {method}: {exc}") from exc

        effective_timeout = self._default_timeout if timeout is None else timeout
        try:
            if effective_timeout is not None:
                return await asyncio.wait_for(future, timeout=effective_timeout)
            return await future
        except asyncio.TimeoutError as exc:
            self._pending.pop(cmd_id, None)
            raise DarkwingTimeoutError(
                f"CDP command {method} timed out after {effective_timeout}s"
            ) from exc
        except asyncio.CancelledError:
            self._pending.pop(cmd_id, None)
            raise

    async def _reader_loop(self) -> None:
        disconnect_exc: ConnectionClosedError | None = None
        try:
            while not self._closed:
                raw = await self._transport.recv()
                try:
                    msg = decode_message(raw)
                except CDPError:
                    self._malformed_frame_count += 1
                    continue
                if isinstance(msg, CDPResponseMessage):
                    self._handle_response(msg)
                elif isinstance(msg, CDPEventMessage):
                    await self._handle_event(msg)
        except asyncio.CancelledError:
            disconnect_exc = ConnectionClosedError("CDP reader cancelled")
            raise
        except ConnectionClosedError as exc:
            disconnect_exc = exc
        except Exception as exc:
            disconnect_exc = ConnectionClosedError(f"CDP reader error: {exc}")
        finally:
            if not self._closed:
                await self._shutdown_on_disconnect(
                    disconnect_exc or ConnectionClosedError("CDP connection closed")
                )

    def _handle_response(self, msg: CDPResponseMessage) -> None:
        pending = self._pending.pop(msg.id, None)
        if pending is None or pending.future.done():
            return
        if msg.error is not None:
            pending.future.set_exception(
                CDPError(
                    f"CDP error in {pending.method} ({msg.error.code}): {msg.error.message}",
                    code=msg.error.code,
                    method=pending.method,
                    data=msg.error.data,
                )
            )
        else:
            pending.future.set_result(msg.result)

    async def _handle_event(self, msg: CDPEventMessage) -> None:
        if msg.method == "Target.detachedFromTarget":
            detached_sid = msg.params.get("sessionId")
            if isinstance(detached_sid, str) and detached_sid:
                await self.remove_session(detached_sid)

        if msg.session_id is not None:
            session = self._sessions.get(msg.session_id)
            if session is not None:
                session._emit_event(msg.method, msg.params)
            return

        self._events.emit(msg.method, msg.params)

    async def _shutdown_on_disconnect(self, exc: ConnectionClosedError) -> None:
        self._closed = True
        self._fail_pending(exc)
        for sid in list(self._sessions):
            await self.remove_session(sid, exc=exc)
        self._events.emit("disconnect", exc)
        await self._events.close(exc)
        await self._transport.close()

    def _fail_pending(self, exc: BaseException) -> None:
        for cmd_id, pending in list(self._pending.items()):
            self._pending.pop(cmd_id, None)
            if not pending.future.done():
                pending.future.set_exception(exc)

    async def close(self) -> None:
        """Close transport, cancel reader loop, and fail all pending commands cleanly."""
        if self._closed:
            return
        self._closed = True
        close_exc = ConnectionClosedError("CDP connection closed")
        self._fail_pending(close_exc)

        await self._transport.close()
        reader = self._reader_task
        self._reader_task = None
        if reader is not None and not reader.done():
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader

        for sid in list(self._sessions):
            await self.remove_session(sid, exc=close_exc)
        await self._events.close(close_exc)
