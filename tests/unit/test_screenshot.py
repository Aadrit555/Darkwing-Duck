"""Unit tests for viewport/full-page screenshots, limits, masking, and path confinement."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from darkwing_duck.cdp.connection import CDPConnection
from darkwing_duck.config import LaunchConfig
from darkwing_duck.exceptions import ActionNotAllowed, ResourceLimitError
from darkwing_duck.page import AsyncPage
from darkwing_duck.policy import Policy

_TINY_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nFAKEPNG").decode("ascii")


class _FakeScreenshotTransport:
    def __init__(self, *, width: int = 1280, height: int = 2400) -> None:
        self.width = width
        self.height = height
        self.payload_b64 = _TINY_PNG
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _push(self, msg: dict[str, Any]) -> None:
        self._queue.put_nowait(json.dumps(msg))

    async def send(self, payload: str) -> None:
        req = json.loads(payload)
        self.sent.append(req)
        cid = req["id"]
        sid = req.get("sessionId")
        method = req["method"]

        if method == "Page.getFrameTree":
            self._push(
                {
                    "id": cid,
                    "sessionId": sid,
                    "result": {
                        "frameTree": {"frame": {"id": "F-1", "url": "https://example.com"}}
                    },
                }
            )
            return
        if method == "Page.getLayoutMetrics":
            self._push(
                {
                    "id": cid,
                    "sessionId": sid,
                    "result": {"cssContentSize": {"width": self.width, "height": self.height}},
                }
            )
            return
        if method == "Page.captureScreenshot":
            self._push({"id": cid, "sessionId": sid, "result": {"data": self.payload_b64}})
            return
        if method == "Runtime.evaluate":
            self._push({"id": cid, "sessionId": sid, "result": {"result": {"value": 1}}})
            return
        self._push({"id": cid, "sessionId": sid, "result": {}})

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__EOF__":
            self._closed = True
            raise RuntimeError("EOF")
        return item

    async def close(self) -> None:
        self._closed = True
        self._queue.put_nowait("__EOF__")


async def test_viewport_and_full_page_screenshots_and_sensitive_masking(tmp_path: Path) -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
    )
    shot_dir = tmp_path / "shots"
    shot_dir.mkdir()
    transport = _FakeScreenshotTransport(width=1440, height=3200)
    conn = CDPConnection(transport, default_timeout=2.0)
    conn.start()
    page = AsyncPage(
        "T-SHOT",
        conn.create_session("S-SHOT"),
        policy,
        config=LaunchConfig(screenshot_dir=shot_dir),
    )
    await page.initialize()

    viewport_bytes = await page.screenshot()
    assert viewport_bytes.startswith(b"\x89PNG")
    cap_cmds = [c for c in transport.sent if c["method"] == "Page.captureScreenshot"]
    assert cap_cmds[-1]["params"] == {"format": "png"}

    # Mask + unmask JS evaluated cleanly around captureScreenshot
    eval_exprs = [
        c["params"]["expression"] for c in transport.sent if c["method"] == "Runtime.evaluate"
    ]
    assert any("dwMasked" in expr for expr in eval_exprs)
    assert any("__darkwingMaskedElements" in expr for expr in eval_exprs)

    # Full-page capture saves inside scoped directory and refuses overwrite by default
    saved = await page.screenshot(
        path="sub/full.jpg",
        full_page=True,
        format="jpeg",
        quality=85,
    )
    assert saved.startswith(b"\x89PNG")
    assert (shot_dir / "sub" / "full.jpg").read_bytes() == saved
    cap_cmds_full = [c for c in transport.sent if c["method"] == "Page.captureScreenshot"]
    assert cap_cmds_full[-1]["params"] == {
        "format": "jpeg",
        "quality": 85,
        "captureBeyondViewport": True,
        "clip": {"x": 0, "y": 0, "width": 1440.0, "height": 3200.0, "scale": 1},
    }

    with pytest.raises(ActionNotAllowed, match="overwrite"):
        await page.screenshot(path="sub/full.jpg")
    await page.screenshot(path="sub/full.jpg", overwrite=True)

    await page.close()
    await conn.close()


async def test_screenshot_bounds_traversal_and_policy_denial(tmp_path: Path) -> None:
    shot_dir = tmp_path / "scoped"
    shot_dir.mkdir()
    outside = tmp_path / "outside.png"

    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
    )
    transport = _FakeScreenshotTransport(width=1280, height=720)
    conn = CDPConnection(transport, default_timeout=2.0)
    conn.start()
    page = AsyncPage(
        "T-SHOT-2",
        conn.create_session("S-SHOT-2"),
        policy,
        config=LaunchConfig(screenshot_dir=shot_dir, max_screenshot_bytes=8),
    )
    await page.initialize()

    with pytest.raises(ActionNotAllowed, match="escapes"):
        await page.screenshot(path="../outside.png")
    with pytest.raises(ActionNotAllowed, match="escapes"):
        await page.screenshot(path=outside)

    with pytest.raises(ResourceLimitError, match="exceeds limit"):
        await page.screenshot()

    transport.height = 30_000
    with pytest.raises(ResourceLimitError, match="exceed limit"):
        await page.screenshot(full_page=True, max_bytes=1024 * 1024)

    page._policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
        action_permissions={"inspect": "deny"},
    )
    with pytest.raises(ActionNotAllowed):
        await page.screenshot(max_bytes=1024 * 1024)

    await page.close()
    await conn.close()
