"""Async-safe CDP and browser event dispatching."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..exceptions import ConnectionClosedError, DarkwingTimeoutError, ResourceLimitError

EventHandler = Callable[[Any], Any]


@dataclass
class _Waiter:
    future: asyncio.Future[Any]
    predicate: Callable[[Any], bool] | None


class EventDispatcher:
    """Supports synchronous/asynchronous callbacks and awaitable one-shot event waiters."""

    def __init__(self, *, max_listeners: int = 256) -> None:
        if max_listeners < 1:
            raise ValueError("max_listeners must be >= 1")
        self._max_listeners = max_listeners
        self._listeners: dict[str, list[tuple[EventHandler, bool]]] = defaultdict(list)
        self._waiters: dict[str, list[_Waiter]] = defaultdict(list)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    def _listener_count(self) -> int:
        return sum(len(entries) for entries in self._listeners.values())

    def _waiter_count(self) -> int:
        return sum(len(waiters) for waiters in self._waiters.values())

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        """Register a persistent callback for event name (or '*' wildcard)."""
        if self._listener_count() >= self._max_listeners:
            raise ResourceLimitError(
                f"Event listener limit exceeded (max_event_listeners={self._max_listeners})"
            )
        self._listeners[event].append((handler, False))
        return handler

    def once(self, event: str, handler: EventHandler) -> EventHandler:
        """Register a callback invoked at most once for the next matching event."""
        if self._listener_count() >= self._max_listeners:
            raise ResourceLimitError(
                f"Event listener limit exceeded (max_event_listeners={self._max_listeners})"
            )
        self._listeners[event].append((handler, True))
        return handler

    def off(self, event: str, handler: EventHandler) -> None:
        """Remove a previously registered callback for event."""
        entries = self._listeners.get(event)
        if not entries:
            return
        self._listeners[event] = [(cb, once) for cb, once in entries if cb is not handler]
        if not self._listeners[event]:
            self._listeners.pop(event, None)

    async def wait_for(
        self,
        event: str,
        *,
        predicate: Callable[[Any], bool] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """Wait until event fires and satisfies optional predicate."""
        if self._closed:
            raise ConnectionClosedError("Event dispatcher is closed")
        if self._waiter_count() >= self._max_listeners:
            raise ResourceLimitError(
                f"Event waiter limit exceeded (max_event_listeners={self._max_listeners})"
            )
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        waiter = _Waiter(future=future, predicate=predicate)
        self._waiters[event].append(waiter)
        try:
            if timeout is not None:
                return await asyncio.wait_for(future, timeout=timeout)
            return await future
        except asyncio.TimeoutError as exc:
            raise DarkwingTimeoutError(
                f"Timed out after {timeout}s waiting for event {event!r}"
            ) from exc
        finally:
            waiters = self._waiters.get(event)
            if waiters and waiter in waiters:
                waiters.remove(waiter)
                if not waiters:
                    self._waiters.pop(event, None)

    def emit(self, event: str, payload: Any = None) -> None:
        """Dispatch event synchronously to matching waiters and registered listeners."""
        if self._closed:
            return

        self._resolve_waiters(event, payload)
        self._invoke_listeners(event, payload)
        if event != "*":
            self._invoke_listeners("*", (event, payload))

    def _resolve_waiters(self, event: str, payload: Any) -> None:
        waiters = self._waiters.get(event)
        if not waiters:
            return
        remaining: list[_Waiter] = []
        for waiter in waiters:
            if waiter.future.done():
                continue
            matched = True
            if waiter.predicate is not None:
                try:
                    matched = bool(waiter.predicate(payload))
                except Exception as exc:
                    waiter.future.set_exception(exc)
                    continue
            if matched:
                waiter.future.set_result(payload)
            else:
                remaining.append(waiter)
        if remaining:
            self._waiters[event] = remaining
        else:
            self._waiters.pop(event, None)

    def _invoke_listeners(self, event: str, payload: Any) -> None:
        entries = self._listeners.get(event)
        if not entries:
            return
        snapshot = list(entries)
        kept: list[tuple[EventHandler, bool]] = [
            (cb, bool(once)) for cb, once in entries if not once
        ]
        if kept:
            self._listeners[event] = kept
        else:
            self._listeners.pop(event, None)

        for handler, _ in snapshot:
            try:
                result = handler(payload)
            except Exception:
                continue
            if inspect.isawaitable(result):
                self._track_awaitable(result)

    def _track_awaitable(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task: asyncio.Task[Any] = loop.create_task(coro)
        self._tasks.add(task)

        def _cleanup(done: asyncio.Task[Any]) -> None:
            self._tasks.discard(done)
            if not done.cancelled():
                with contextlib.suppress(Exception):
                    done.exception()

        task.add_done_callback(_cleanup)

    async def close(self, exc: BaseException | None = None) -> None:
        """Fail pending waiters and cancel any in-flight async listener tasks."""
        self._closed = True
        close_exc = exc or ConnectionClosedError("Event dispatcher closed")
        for waiters in self._waiters.values():
            for waiter in waiters:
                if not waiter.future.done():
                    waiter.future.set_exception(close_exc)
        self._waiters.clear()
        self._listeners.clear()

        if self._tasks:
            pending = list(self._tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            self._tasks.clear()
