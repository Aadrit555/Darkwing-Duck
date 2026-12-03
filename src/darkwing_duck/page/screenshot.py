"""Bounded viewport and full-page CDP screenshot capture with path confinement."""

from __future__ import annotations

import base64
import contextlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from ..cdp.connection import CDPSession
from ..exceptions import ActionNotAllowed, CDPError, ResourceLimitError

ImageFormat = Literal["png", "jpeg", "webp"]

_DEFAULT_SENSITIVE_MASK_SELECTORS: tuple[str, ...] = (
    'input[type="password"]',
    'input[autocomplete="current-password"]',
    'input[autocomplete="new-password"]',
    'input[autocomplete="one-time-code"]',
)

_MASK_JS = """
((selectors) => {
  const saved = [];
  for (const sel of selectors) {
    let nodes = [];
    try { nodes = Array.from(document.querySelectorAll(sel)); } catch (_) { continue; }
    for (const el of nodes) {
      if (el.dataset && el.dataset.dwMasked === "1") continue;
      saved.push({
        el,
        color: el.style.color || "",
        bg: el.style.backgroundColor || "",
        shadow: el.style.textShadow || ""
      });
      if (el.dataset) el.dataset.dwMasked = "1";
      el.style.color = "transparent";
      el.style.backgroundColor = "#111111";
      el.style.textShadow = "none";
    }
  }
  window.__darkwingMaskedElements = saved;
  return saved.length;
})(%SELECTORS%)
"""

_UNMASK_JS = """
(() => {
  const saved = window.__darkwingMaskedElements || [];
  for (const item of saved) {
    try {
      if (item.el.dataset) delete item.el.dataset.dwMasked;
      item.el.style.color = item.color;
      item.el.style.backgroundColor = item.bg;
      item.el.style.textShadow = item.shadow;
    } catch (_) {}
  }
  delete window.__darkwingMaskedElements;
})()
"""


def resolve_safe_screenshot_path(
    target_path: str | Path,
    *,
    screenshot_dir: str | Path | None = None,
    overwrite: bool = False,
) -> Path:
    """Validate screenshot output path against scoping rules and unsafe overwrites."""
    raw = Path(target_path)
    if raw.is_symlink():
        raise ActionNotAllowed(
            "Refusing to write screenshot to symbolic link",
            reason_code="ACTION_NOT_ALLOWED",
        )

    if screenshot_dir is not None:
        base = Path(screenshot_dir).resolve()
        candidate = (base / raw).resolve() if not raw.is_absolute() else raw.resolve()
        if not candidate.is_relative_to(base):
            raise ActionNotAllowed(
                f"Screenshot path escapes configured screenshot_dir: {target_path!s}",
                reason_code="ACTION_NOT_ALLOWED",
            )
    else:
        if ".." in raw.parts:
            raise ActionNotAllowed(
                "Relative parent traversal ('..') is not allowed in screenshot paths",
                reason_code="ACTION_NOT_ALLOWED",
            )
        candidate = raw.resolve()

    if candidate.exists():
        if candidate.is_dir():
            raise ValueError(f"Screenshot path points to a directory: {candidate}")
        if not overwrite:
            raise ActionNotAllowed(
                f"Refusing to overwrite existing file without overwrite=True: {candidate}",
                reason_code="ACTION_NOT_ALLOWED",
            )
    return candidate


async def capture_screenshot(
    session: CDPSession,
    *,
    image_format: ImageFormat = "png",
    quality: int | None = None,
    full_page: bool = False,
    path: str | Path | None = None,
    screenshot_dir: str | Path | None = None,
    overwrite: bool = False,
    max_bytes: int = 5 * 1024 * 1024,
    max_dimension: int = 16_384,
    mask_sensitive: bool = True,
    sensitive_selectors: Sequence[str] = (),
) -> bytes:
    """Capture a bounded PNG/JPEG/WEBP viewport or full-page screenshot via CDP."""
    if image_format not in ("png", "jpeg", "webp"):
        raise ValueError(f"Unsupported screenshot format: {image_format!r}")
    if quality is not None and (
        isinstance(quality, bool) or not isinstance(quality, int) or not (0 <= quality <= 100)
    ):
        raise ValueError("quality must be an integer between 0 and 100")
    if max_bytes < 1:
        raise ValueError("max_bytes must be >= 1")
    if max_dimension < 1:
        raise ValueError("max_dimension must be >= 1")

    resolved_path: Path | None = (
        resolve_safe_screenshot_path(
            path,
            screenshot_dir=screenshot_dir,
            overwrite=overwrite,
        )
        if path is not None
        else None
    )

    params: dict[str, Any] = {"format": image_format}
    if quality is not None and image_format in ("jpeg", "webp"):
        params["quality"] = quality

    if full_page:
        metrics = await session.send("Page.getLayoutMetrics")
        size = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
        width = float(size.get("width", 0))
        height = float(size.get("height", 0))
        if width <= 0 or height <= 0:
            raise CDPError(
                "Full-page layout metrics reported invalid dimensions",
                method="Page.getLayoutMetrics",
            )
        if width > max_dimension or height > max_dimension:
            raise ResourceLimitError(
                f"Full-page dimensions ({width}x{height}) exceed limit ({max_dimension}px)"
            )
        params["captureBeyondViewport"] = True
        params["clip"] = {
            "x": 0,
            "y": 0,
            "width": width,
            "height": height,
            "scale": 1,
        }

    masked = False
    if mask_sensitive:
        selectors = [*_DEFAULT_SENSITIVE_MASK_SELECTORS, *sensitive_selectors]
        with contextlib.suppress(CDPError):
            await session.send(
                "Runtime.evaluate",
                {
                    "expression": _MASK_JS.replace("%SELECTORS%", json.dumps(selectors)),
                    "returnByValue": True,
                },
            )
            masked = True

    try:
        res = await session.send("Page.captureScreenshot", params)
    finally:
        if masked:
            with contextlib.suppress(CDPError, Exception):
                await session.send(
                    "Runtime.evaluate",
                    {"expression": _UNMASK_JS, "returnByValue": True},
                )

    raw_b64 = res.get("data")
    if not isinstance(raw_b64, str) or not raw_b64:
        raise CDPError(
            "Page.captureScreenshot returned empty image payload",
            method="Page.captureScreenshot",
        )
    try:
        data = base64.b64decode(raw_b64, validate=True)
    except ValueError as exc:
        raise CDPError(
            f"Invalid base64 screenshot payload: {exc}",
            method="Page.captureScreenshot",
        ) from exc

    if len(data) > max_bytes:
        raise ResourceLimitError(
            f"Screenshot size ({len(data)} bytes) exceeds limit ({max_bytes} bytes)"
        )

    if resolved_path is not None:
        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        resolved_path.write_bytes(data)

    return data
