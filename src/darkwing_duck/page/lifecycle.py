"""CDP Page and Runtime execution-context lifecycle tracking."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from ..cdp.connection import CDPSession
from ..cdp.events import EventDispatcher
from ..exceptions import DarkwingTimeoutError, NavigationError


@dataclass
class FrameInfo:
    """Metadata and execution context ID for an active page or child frame."""

    frame_id: str
    parent_frame_id: str | None = None
    url: str = "about:blank"
    name: str = ""
    execution_context_id: int | None = None
    detached: bool = False


class PageLifecycle:
    """Tracks DOMContentLoaded, Load, frame navigation, and execution contexts via CDP."""

    def __init__(self, session: CDPSession, dispatcher: EventDispatcher) -> None:
        self._session = session
        self._events = dispatcher
        self.main_frame_id: str | None = None
        self.frames: dict[str, FrameInfo] = {}
        self._loading_frames: set[str] = set()
        self.navigation_count: int = 0

        self._dcl_epoch: int = 0
        self._load_epoch: int = 0
        self._dcl_waiters: list[asyncio.Future[None]] = []
        self._load_waiters: list[asyncio.Future[None]] = []
        self._fail_waiters: list[asyncio.Future[str]] = []

        self._session.on("Page.domContentEventFired", self._on_dom_content_loaded)
        self._session.on("Page.loadEventFired", self._on_load_event_fired)
        self._session.on("Page.frameStartedLoading", self._on_frame_started_loading)
        self._session.on("Page.frameStoppedLoading", self._on_frame_stopped_loading)
        self._session.on("Page.frameNavigated", self._on_frame_navigated)
        self._session.on("Page.navigatedWithinDocument", self._on_navigated_within_document)
        self._session.on("Page.frameAttached", self._on_frame_attached)
        self._session.on("Page.frameDetached", self._on_frame_detached)
        self._session.on("Runtime.executionContextCreated", self._on_exec_ctx_created)
        self._session.on("Runtime.executionContextDestroyed", self._on_exec_ctx_destroyed)
        self._session.on("Runtime.executionContextsCleared", self._on_exec_ctx_cleared)

    @property
    def is_loading(self) -> bool:
        return bool(self._loading_frames)

    def sync_frame_tree(self, frame_tree: dict[str, Any]) -> None:
        """Populate frame metadata from CDP Page.getFrameTree result."""
        frame = frame_tree.get("frame")
        if isinstance(frame, dict) and "id" in frame:
            fid = str(frame["id"])
            if self.main_frame_id is None:
                self.main_frame_id = fid
            existing = self.frames.get(fid)
            self.frames[fid] = FrameInfo(
                frame_id=fid,
                parent_frame_id=(
                    str(frame["parentId"]) if isinstance(frame.get("parentId"), str) else None
                ),
                url=str(frame.get("url", "about:blank")),
                name=str(frame.get("name", "")),
                execution_context_id=existing.execution_context_id if existing else None,
            )
        for child in frame_tree.get("childFrames", []) or []:
            if isinstance(child, dict):
                self.sync_frame_tree(child)

    def current_epochs(self) -> tuple[int, int]:
        return (self._dcl_epoch, self._load_epoch)

    def notify_navigation_failed(self, error_text: str) -> None:
        """Wake active lifecycle waiters when a navigation document load fails."""
        for fut in list(self._fail_waiters):
            if not fut.done():
                fut.set_result(error_text)

    async def wait_for_state(
        self,
        state: str = "load",
        *,
        since_epochs: tuple[int, int] | None = None,
        timeout: float = 30.0,
    ) -> None:
        """Wait until 'domcontentloaded' or 'load' completes after since_epochs."""
        if state not in ("load", "domcontentloaded"):
            raise ValueError(f"Unsupported load state: {state!r}")

        if since_epochs is not None:
            dcl_before, load_before = since_epochs
            if state == "domcontentloaded" and self._dcl_epoch > dcl_before:
                return
            if state == "load" and self._load_epoch > load_before:
                return

        loop = asyncio.get_running_loop()
        target_fut: asyncio.Future[None] = loop.create_future()
        fail_fut: asyncio.Future[str] = loop.create_future()
        waiter_list = self._dcl_waiters if state == "domcontentloaded" else self._load_waiters
        waiter_list.append(target_fut)
        self._fail_waiters.append(fail_fut)

        try:
            futures: set[asyncio.Future[Any]] = {target_fut, fail_fut}
            done, _ = await asyncio.wait(
                futures,
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise DarkwingTimeoutError(
                    f"Timed out after {timeout}s waiting for page {state!r}"
                )
            if fail_fut in done and not target_fut.done():
                err_text = fail_fut.result()
                raise NavigationError(f"Navigation failed: {err_text}", error_text=err_text)
            await target_fut
        finally:
            if target_fut in waiter_list:
                waiter_list.remove(target_fut)
            if fail_fut in self._fail_waiters:
                self._fail_waiters.remove(fail_fut)

    def _on_dom_content_loaded(self, params: dict[str, Any]) -> None:
        self._dcl_epoch += 1
        for fut in list(self._dcl_waiters):
            if not fut.done():
                fut.set_result(None)
        self._events.emit("domcontentloaded", params)

    def _on_load_event_fired(self, params: dict[str, Any]) -> None:
        self._load_epoch += 1
        for fut in list(self._load_waiters):
            if not fut.done():
                fut.set_result(None)
        self._events.emit("load", params)

    def _on_frame_started_loading(self, params: dict[str, Any]) -> None:
        fid = params.get("frameId")
        if isinstance(fid, str):
            self._loading_frames.add(fid)
            if fid == self.main_frame_id or self.main_frame_id is None:
                self.navigation_count += 1

    def _on_frame_stopped_loading(self, params: dict[str, Any]) -> None:
        fid = params.get("frameId")
        if isinstance(fid, str):
            self._loading_frames.discard(fid)

    def _on_frame_navigated(self, params: dict[str, Any]) -> None:
        frame = params.get("frame")
        if not isinstance(frame, dict) or "id" not in frame:
            return
        fid = str(frame["id"])
        if self.main_frame_id is None and not frame.get("parentId"):
            self.main_frame_id = fid
        existing = self.frames.get(fid)
        info = FrameInfo(
            frame_id=fid,
            parent_frame_id=(
                str(frame["parentId"]) if isinstance(frame.get("parentId"), str) else None
            ),
            url=str(frame.get("url", "about:blank")),
            name=str(frame.get("name", "")),
            execution_context_id=existing.execution_context_id if existing else None,
        )
        self.frames[fid] = info
        self._events.emit("framenavigated", info)
        if fid == self.main_frame_id:
            self._events.emit("url", info.url)

        if params.get("type") == "BackForwardCacheRestore" and fid == self.main_frame_id:
            self._on_dom_content_loaded(params)
            self._on_load_event_fired(params)

    def _on_navigated_within_document(self, params: dict[str, Any]) -> None:
        fid = params.get("frameId")
        raw_url = params.get("url")
        if not isinstance(fid, str) or not isinstance(raw_url, str):
            return
        info = self.frames.get(fid)
        if info is None:
            info = FrameInfo(frame_id=fid, url=raw_url)
            self.frames[fid] = info
        else:
            info.url = raw_url
        self._events.emit("framenavigated", info)
        if fid == self.main_frame_id:
            self._events.emit("url", raw_url)

    def _on_frame_attached(self, params: dict[str, Any]) -> None:
        fid = params.get("frameId")
        parent_id = params.get("parentFrameId")
        if isinstance(fid, str) and fid not in self.frames:
            self.frames[fid] = FrameInfo(
                frame_id=fid,
                parent_frame_id=str(parent_id) if isinstance(parent_id, str) else None,
            )

    def _on_frame_detached(self, params: dict[str, Any]) -> None:
        fid = params.get("frameId")
        if isinstance(fid, str):
            self._loading_frames.discard(fid)
            info = self.frames.pop(fid, None)
            if info is not None:
                info.detached = True

    def _on_exec_ctx_created(self, params: dict[str, Any]) -> None:
        ctx = params.get("context")
        if not isinstance(ctx, dict):
            return
        aux = ctx.get("auxData")
        if not isinstance(aux, dict):
            return
        fid = aux.get("frameId")
        is_default = bool(aux.get("isDefault", True))
        ctx_id = ctx.get("id")
        if isinstance(fid, str) and isinstance(ctx_id, int) and is_default:
            info = self.frames.get(fid)
            if info is None:
                info = FrameInfo(frame_id=fid)
                self.frames[fid] = info
            info.execution_context_id = ctx_id

    def _on_exec_ctx_destroyed(self, params: dict[str, Any]) -> None:
        ctx_id = params.get("executionContextId")
        if isinstance(ctx_id, int):
            for info in self.frames.values():
                if info.execution_context_id == ctx_id:
                    info.execution_context_id = None

    def _on_exec_ctx_cleared(self, params: dict[str, Any]) -> None:
        for info in self.frames.values():
            info.execution_context_id = None

    def close(self) -> None:
        self._session.off("Page.domContentEventFired", self._on_dom_content_loaded)
        self._session.off("Page.loadEventFired", self._on_load_event_fired)
        self._session.off("Page.frameStartedLoading", self._on_frame_started_loading)
        self._session.off("Page.frameStoppedLoading", self._on_frame_stopped_loading)
        self._session.off("Page.frameNavigated", self._on_frame_navigated)
        self._session.off("Page.navigatedWithinDocument", self._on_navigated_within_document)
        self._session.off("Page.frameAttached", self._on_frame_attached)
        self._session.off("Page.frameDetached", self._on_frame_detached)
        self._session.off("Runtime.executionContextCreated", self._on_exec_ctx_created)
        self._session.off("Runtime.executionContextDestroyed", self._on_exec_ctx_destroyed)
        self._session.off("Runtime.executionContextsCleared", self._on_exec_ctx_cleared)
        pending_futs: list[asyncio.Future[Any]] = [
            *self._dcl_waiters,
            *self._load_waiters,
            *self._fail_waiters,
        ]
        for fut in pending_futs:
            if not fut.done():
                fut.cancel()
        self._dcl_waiters.clear()
        self._load_waiters.clear()
        self._fail_waiters.clear()
