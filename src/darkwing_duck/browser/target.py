"""CDP Target domain management: discovery, contexts, tabs, switching, and attaching."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..cdp.connection import CDPConnection, CDPSession
from ..cdp.events import EventDispatcher, EventHandler
from ..exceptions import CDPError, ConnectionClosedError


@dataclass
class TargetInfo:
    """Metadata describing a Chromium target (page, worker, iframe, etc.)."""

    target_id: str
    type: str
    title: str = ""
    url: str = ""
    attached: bool = False
    opener_id: str | None = None
    browser_context_id: str | None = None

    @classmethod
    def from_cdp(cls, payload: dict[str, Any]) -> TargetInfo:
        return cls(
            target_id=str(payload["targetId"]),
            type=str(payload.get("type", "")),
            title=str(payload.get("title", "")),
            url=str(payload.get("url", "")),
            attached=bool(payload.get("attached", False)),
            opener_id=(
                str(payload["openerId"]) if isinstance(payload.get("openerId"), str) else None
            ),
            browser_context_id=(
                str(payload["browserContextId"])
                if isinstance(payload.get("browserContextId"), str)
                else None
            ),
        )


class TargetManager:
    """Tracks Chromium targets and manages attach/detach and browser contexts via CDP."""

    def __init__(self, connection: CDPConnection) -> None:
        self._conn = connection
        self._targets: dict[str, TargetInfo] = {}
        self._session_to_target: dict[str, str] = {}
        self._target_sessions: dict[str, CDPSession] = {}
        self._waiting_targets: dict[str, CDPSession] = {}
        self._pending_create_count = 0
        self._auto_attach_enabled = False
        self._events = EventDispatcher()
        self._enabled = False

        self._conn.on("Target.targetCreated", self._on_target_created)
        self._conn.on("Target.targetInfoChanged", self._on_target_info_changed)
        self._conn.on("Target.targetDestroyed", self._on_target_destroyed)
        self._conn.on("Target.attachedToTarget", self._on_attached)
        self._conn.on("Target.detachedFromTarget", self._on_detached)

    @property
    def auto_attach_enabled(self) -> bool:
        return self._auto_attach_enabled

    @property
    def has_pending_creates(self) -> bool:
        return self._pending_create_count > 0

    def get_session(self, target_id: str) -> CDPSession | None:
        return self._target_sessions.get(target_id)

    async def resume_if_waiting(self, target_id: str) -> None:
        """Resume execution for a target paused by Target.setAutoAttach."""
        session = self._waiting_targets.pop(target_id, None)
        if session is None:
            return
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await session.send("Runtime.runIfWaitingForDebugger")

    async def enable(self) -> None:
        """Enable Target domain discovery and pause-on-start auto-attach."""
        if self._enabled:
            return
        await self._conn.send("Target.setDiscoverTargets", {"discover": True})
        try:
            await self._conn.send(
                "Target.setAutoAttach",
                {
                    "autoAttach": True,
                    "waitForDebuggerOnStart": True,
                    "flatten": True,
                },
            )
            self._auto_attach_enabled = True
        except CDPError:
            self._auto_attach_enabled = False
        self._enabled = True

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.on(event, handler)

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

    def get_target(self, target_id: str) -> TargetInfo | None:
        return self._targets.get(target_id)

    def list_targets(
        self,
        *,
        target_type: str | None = None,
        browser_context_id: str | None = None,
    ) -> list[TargetInfo]:
        results: list[TargetInfo] = []
        for info in self._targets.values():
            if target_type is not None and info.type != target_type:
                continue
            if (
                browser_context_id is not None
                and info.browser_context_id != browser_context_id
            ):
                continue
            results.append(info)
        return results

    async def create_browser_context(self) -> str:
        """Create an isolated Chromium BrowserContext and return its browserContextId."""
        res = await self._conn.send(
            "Target.createBrowserContext",
            {"disposeOnDetach": True},
        )
        return str(res["browserContextId"])

    async def dispose_browser_context(self, browser_context_id: str) -> None:
        """Dispose a previously created Chromium BrowserContext and close its tabs."""
        await self._conn.send(
            "Target.disposeBrowserContext",
            {"browserContextId": browser_context_id},
        )

    async def create_target(
        self,
        url: str = "about:blank",
        *,
        browser_context_id: str | None = None,
        new_window: bool = False,
        width: int | None = None,
        height: int | None = None,
    ) -> str:
        """Open a new target tab/page and return its targetId."""
        params: dict[str, Any] = {"url": url}
        if browser_context_id is not None:
            params["browserContextId"] = browser_context_id
        if new_window:
            params["newWindow"] = True
            if width is not None:
                params["width"] = width
            if height is not None:
                params["height"] = height
        self._pending_create_count += 1
        try:
            res = await self._conn.send("Target.createTarget", params)
        finally:
            self._pending_create_count = max(0, self._pending_create_count - 1)
        target_id = str(res["targetId"])
        if target_id not in self._targets:
            self._targets[target_id] = TargetInfo(
                target_id=target_id,
                type="page",
                url=url,
                browser_context_id=browser_context_id,
            )
        return target_id

    async def attach_to_target(self, target_id: str) -> CDPSession:
        """Attach a flat CDP session to target_id and return the bound CDPSession."""
        existing = self._target_sessions.get(target_id)
        if existing is not None and not existing.is_closed:
            if target_id in self._targets:
                self._targets[target_id].attached = True
            return existing
        res = await self._conn.send(
            "Target.attachToTarget",
            {"targetId": target_id, "flatten": True},
        )
        session_id = str(res["sessionId"])
        self._session_to_target[session_id] = target_id
        session = self._conn.create_session(session_id)
        self._target_sessions[target_id] = session
        if target_id in self._targets:
            self._targets[target_id].attached = True
        return session

    async def activate_target(self, target_id: str) -> None:
        """Focus / switch to target_id."""
        await self._conn.send("Target.activateTarget", {"targetId": target_id})

    async def close_target(self, target_id: str) -> bool:
        """Close a page/tab target by targetId."""
        res = await self._conn.send("Target.closeTarget", {"targetId": target_id})
        return bool(res.get("success", True))

    def _on_target_created(self, params: dict[str, Any]) -> None:
        raw_info = params.get("targetInfo")
        if not isinstance(raw_info, dict) or "targetId" not in raw_info:
            return
        info = TargetInfo.from_cdp(raw_info)
        self._targets[info.target_id] = info
        self._events.emit("target_created", info)

    def _on_target_info_changed(self, params: dict[str, Any]) -> None:
        raw_info = params.get("targetInfo")
        if not isinstance(raw_info, dict) or "targetId" not in raw_info:
            return
        info = TargetInfo.from_cdp(raw_info)
        self._targets[info.target_id] = info
        self._events.emit("target_changed", info)

    def _on_target_destroyed(self, params: dict[str, Any]) -> None:
        target_id = params.get("targetId")
        if not isinstance(target_id, str):
            return
        self._target_sessions.pop(target_id, None)
        self._waiting_targets.pop(target_id, None)
        removed = self._targets.pop(target_id, None)
        self._events.emit("target_destroyed", target_id if removed is None else removed)

    def _on_attached(self, params: dict[str, Any]) -> None:
        session_id = params.get("sessionId")
        raw_info = params.get("targetInfo")
        waiting = bool(params.get("waitingForDebugger", False))
        if isinstance(session_id, str) and isinstance(raw_info, dict) and "targetId" in raw_info:
            info = TargetInfo.from_cdp(raw_info)
            info.attached = True
            self._targets[info.target_id] = info
            self._session_to_target[session_id] = info.target_id
            session = self._conn.create_session(session_id)
            self._target_sessions[info.target_id] = session
            if waiting:
                self._waiting_targets[info.target_id] = session
            self._events.emit("attached", (session, info))
            self._events.emit("auto_attached", (session, info, waiting))

    def _on_detached(self, params: dict[str, Any]) -> None:
        session_id = params.get("sessionId")
        if not isinstance(session_id, str):
            return
        target_id = self._session_to_target.pop(session_id, None)
        if target_id and target_id in self._targets:
            self._targets[target_id].attached = False
        if target_id:
            session = self._target_sessions.get(target_id)
            if session is not None and session.session_id == session_id:
                self._target_sessions.pop(target_id, None)
            waiting_session = self._waiting_targets.get(target_id)
            if waiting_session is not None and waiting_session.session_id == session_id:
                self._waiting_targets.pop(target_id, None)
        self._events.emit("detached", (session_id, target_id))

    async def close(self) -> None:
        self._conn.off("Target.targetCreated", self._on_target_created)
        self._conn.off("Target.targetInfoChanged", self._on_target_info_changed)
        self._conn.off("Target.targetDestroyed", self._on_target_destroyed)
        self._conn.off("Target.attachedToTarget", self._on_attached)
        self._conn.off("Target.detachedFromTarget", self._on_detached)
        await self._events.close()
