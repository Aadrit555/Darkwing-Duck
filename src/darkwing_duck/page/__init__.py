"""Native CDP page lifecycle, frame tree, navigation, and AsyncPage."""

from __future__ import annotations

from .accessibility import build_accessibility_tree, capture_accessibility_snapshot
from .frame import AsyncFrame
from .lifecycle import FrameInfo, PageLifecycle
from .navigation import NavigationController
from .page import AsyncPage
from .screenshot import capture_screenshot, resolve_safe_screenshot_path

__all__ = [
    "AsyncFrame",
    "AsyncPage",
    "FrameInfo",
    "NavigationController",
    "PageLifecycle",
    "build_accessibility_tree",
    "capture_accessibility_snapshot",
    "capture_screenshot",
    "resolve_safe_screenshot_path",
]
