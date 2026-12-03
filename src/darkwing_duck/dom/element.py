"""CDP-backed DOM ElementHandle separating DOM operations from physical Input actions."""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..cdp.connection import CDPSession
from ..exceptions import (
    CDPError,
    ConnectionClosedError,
    ElementNotFoundError,
    SensitiveDataBlockedError,
)
from ..input.keyboard import AsyncKeyboard
from ..input.mouse import AsyncMouse
from ..security.redaction import is_sensitive_field
from .selectors import check_runtime_exception

if TYPE_CHECKING:
    from ..policy import Policy

_FIELD_META_FUNCTION = """
function() {
    const getAttr = (n) => (this.getAttribute ? (this.getAttribute(n) || "") : "");
    return {
        tag: String(this.tagName || "").toLowerCase(),
        type: String(this.type || getAttr("type") || ""),
        name: String(this.name || getAttr("name") || ""),
        id: String(this.id || getAttr("id") || ""),
        autocomplete: String(this.autocomplete || getAttr("autocomplete") || ""),
        "aria-label": String(getAttr("aria-label") || "")
    };
}
"""

_FILL_FUNCTION = """
function(value) {
    if (!this.isConnected) {
        throw new Error("Element is detached");
    }
    if (this.isContentEditable) {
        this.textContent = value;
        this.dispatchEvent(new Event("input", { bubbles: true }));
        this.dispatchEvent(new Event("change", { bubbles: true }));
        return;
    }
    const tag = (this.tagName || "").toUpperCase();
    const proto = tag === "TEXTAREA"
        ? window.HTMLTextAreaElement.prototype
        : tag === "SELECT"
            ? window.HTMLSelectElement.prototype
            : window.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, "value");
    if (desc && typeof desc.set === "function") {
        desc.set.call(this, value);
    } else {
        this.value = value;
    }
    this.dispatchEvent(new Event("input", { bubbles: true }));
    this.dispatchEvent(new Event("change", { bubbles: true }));
}
"""

_SELECT_OPTION_FUNCTION = """
function(values) {
    if (!this.isConnected || (this.tagName || "").toUpperCase() !== "SELECT") {
        throw new Error("Element is not a connected <select>");
    }
    const targets = Array.isArray(values) ? values.map(String) : [String(values)];
    let pickedSingle = false;
    for (const opt of Array.from(this.options)) {
        const label = (opt.textContent || "").trim();
        const match = targets.includes(opt.value) || targets.includes(label);
        if (this.multiple) {
            opt.selected = match;
        } else if (match && !pickedSingle) {
            opt.selected = true;
            pickedSingle = true;
        }
    }
    if (!this.multiple && !pickedSingle) {
        this.selectedIndex = -1;
    }
    this.dispatchEvent(new Event("input", { bubbles: true }));
    this.dispatchEvent(new Event("change", { bubbles: true }));
    return Array.from(this.selectedOptions).map((opt) => opt.value);
}
"""


class AsyncElementHandle:
    """Handle to a concrete DOM node via CDP Runtime RemoteObject ID."""

    def __init__(
        self,
        session: CDPSession,
        object_id: str,
        *,
        mouse: AsyncMouse,
        keyboard: AsyncKeyboard,
    ) -> None:
        self._session = session
        self._object_id = object_id
        self._mouse = mouse
        self._keyboard = keyboard
        self._disposed = False

    @property
    def object_id(self) -> str:
        return self._object_id

    async def _call(self, fn_declaration: str, *args: Any) -> Any:
        if self._disposed:
            raise ElementNotFoundError("ElementHandle has already been disposed")
        res = await self._session.send(
            "Runtime.callFunctionOn",
            {
                "objectId": self._object_id,
                "functionDeclaration": fn_declaration,
                "arguments": [{"value": a} for a in args],
                "returnByValue": True,
            },
        )
        check_runtime_exception(res)
        return res.get("result", {}).get("value")

    # ---- DOM-backed inspection & mutation operations ----

    async def text_content(self) -> str | None:
        val = await self._call("function() { return this.textContent; }")
        return str(val) if val is not None else None

    async def inner_text(self) -> str:
        val = await self._call('function() { return this.innerText ?? ""; }')
        return str(val or "")

    async def inner_html(self) -> str:
        val = await self._call('function() { return this.innerHTML ?? ""; }')
        return str(val or "")

    async def get_attribute(self, name: str) -> str | None:
        val = await self._call("function(n) { return this.getAttribute(n); }", name)
        return str(val) if val is not None else None

    async def field_metadata(self) -> dict[str, str]:
        """Return safe structural metadata (no element value) for sensitivity checks."""
        raw = await self._call(_FIELD_META_FUNCTION)
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v or "") for k, v in raw.items()}

    async def input_value(
        self,
        *,
        allow_sensitive: bool = False,
        custom_patterns: Sequence[str] = (),
    ) -> str:
        if not allow_sensitive:
            meta = await self.field_metadata()
            if is_sensitive_field(
                input_type=meta.get("type", ""),
                name=meta.get("name", ""),
                field_id=meta.get("id", ""),
                autocomplete=meta.get("autocomplete", ""),
                aria_label=meta.get("aria-label", ""),
                custom_patterns=custom_patterns,
            ):
                raise SensitiveDataBlockedError(
                    "Refusing to read value from sensitive input field",
                    reason_code="SENSITIVE_DATA_BLOCKED",
                )
        val = await self._call(
            'function() { return typeof this.value === "string" ? this.value : ""; }'
        )
        return str(val or "")

    async def is_visible(self) -> bool:
        val = await self._call(
            """
            function() {
                if (!this.isConnected) return false;
                const style = window.getComputedStyle(this);
                if (!style || style.display === "none" || style.visibility === "hidden") {
                    return false;
                }
                if (parseFloat(style.opacity || "1") === 0) return false;
                const rect = this.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
            }
            """
        )
        return bool(val)

    async def is_enabled(self) -> bool:
        val = await self._call(
            """
            function() {
                if (this.disabled === true) return false;
                if (this.matches && this.matches(":disabled")) return false;
                if (this.getAttribute && this.getAttribute("aria-disabled") === "true") {
                    return false;
                }
                return true;
            }
            """
        )
        return bool(val)

    async def is_checked(self) -> bool:
        return bool(await self._call("function() { return Boolean(this.checked); }"))

    async def bounding_box(self) -> dict[str, float] | None:
        """Compute viewport bounding box using CDP DOM.getBoxModel with rect fallback."""
        if self._disposed:
            raise ElementNotFoundError("ElementHandle has already been disposed")
        try:
            box_res = await self._session.send(
                "DOM.getBoxModel",
                {"objectId": self._object_id},
            )
            model = box_res.get("model", {})
            quad = model.get("border") or model.get("content")
            if isinstance(quad, list) and len(quad) >= 8:
                xs = [float(quad[i]) for i in range(0, 8, 2)]
                ys = [float(quad[i]) for i in range(1, 8, 2)]
                min_x, max_x = min(xs), max(xs)
                min_y, max_y = min(ys), max(ys)
                width, height = max_x - min_x, max_y - min_y
                if width > 0 and height > 0:
                    return {"x": min_x, "y": min_y, "width": width, "height": height}
        except CDPError:
            pass

        rect = await self._call(
            """
            function() {
                const r = this.getBoundingClientRect();
                if (!r || r.width <= 0 || r.height <= 0) return null;
                return { x: r.x, y: r.y, width: r.width, height: r.height };
            }
            """
        )
        if isinstance(rect, dict):
            return {
                "x": float(rect["x"]),
                "y": float(rect["y"]),
                "width": float(rect["width"]),
                "height": float(rect["height"]),
            }
        return None

    async def scroll_into_view(self) -> None:
        """Scroll element into view via CDP DOM.scrollIntoViewIfNeeded."""
        try:
            await self._session.send(
                "DOM.scrollIntoViewIfNeeded",
                {"objectId": self._object_id},
            )
        except CDPError:
            await self._call(
                'function() { this.scrollIntoView({ block: "center", inline: "center" }); }'
            )

    async def focus(self) -> None:
        """Focus the element via CDP DOM.focus."""
        try:
            await self._session.send("DOM.focus", {"objectId": self._object_id})
        except CDPError:
            await self._call("function() { if (typeof this.focus === 'function') this.focus(); }")

    async def clear(self) -> None:
        """DOM-backed input clearing firing input/change events."""
        await self.focus()
        await self._call(_FILL_FUNCTION, "")

    async def fill(
        self,
        value: str,
        *,
        policy: Policy | None = None,
        selector: str = "",
        origin: str = "",
    ) -> None:
        """DOM-backed input/textarea filling firing input/change events (never echoes)."""
        if policy is not None:
            meta = await self.field_metadata()
            action = policy.enforce_action(
                "fill_ordinary",
                origin=origin,
                selector=selector,
                field_metadata=meta,
            )
            if action == "fill_sensitive":
                policy.redactor.register_secret(str(value))
        await self.scroll_into_view()
        await self.focus()
        await self._call(_FILL_FUNCTION, str(value))

    async def select_option(self, value: str | Sequence[str]) -> list[str]:
        """Select option(s) by value or label on a <select> element."""
        values = [value] if isinstance(value, str) else list(value)
        res = await self._call(_SELECT_OPTION_FUNCTION, values)
        return [str(item) for item in res] if isinstance(res, list) else []

    # ---- Physical CDP Input operations ----

    async def _center_point(self) -> tuple[float, float]:
        await self.scroll_into_view()
        box = await self.bounding_box()
        if box is None:
            raise ElementNotFoundError("Element is not visible or has zero bounding box")
        return box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0

    async def click(self, *, button: str = "left", delay_ms: float = 0.0) -> None:
        """Scroll into view and dispatch a physical CDP mouse click at element center."""
        cx, cy = await self._center_point()
        await self._mouse.click(cx, cy, button=button, delay_ms=delay_ms)

    async def dblclick(self, *, button: str = "left", delay_ms: float = 0.0) -> None:
        """Scroll into view and dispatch a physical CDP mouse double-click."""
        cx, cy = await self._center_point()
        await self._mouse.dblclick(cx, cy, button=button, delay_ms=delay_ms)

    async def hover(self) -> None:
        """Scroll into view and move the CDP mouse pointer to element center."""
        cx, cy = await self._center_point()
        await self._mouse.move(cx, cy)

    async def type_text(
        self,
        text: str,
        *,
        delay_ms: float = 0.0,
        policy: Policy | None = None,
        selector: str = "",
        origin: str = "",
    ) -> None:
        """Focus the element and dispatch physical CDP key events for text."""
        if policy is not None:
            meta = await self.field_metadata()
            action = policy.enforce_action(
                "fill_ordinary",
                origin=origin,
                selector=selector,
                field_metadata=meta,
            )
            if action == "fill_sensitive":
                policy.redactor.register_secret(text)
        await self.scroll_into_view()
        await self.focus()
        await self._keyboard.type_text(text, delay_ms=delay_ms)

    async def press(self, key: str, *, delay_ms: float = 0.0) -> None:
        """Focus the element and press a key or chord via CDP Input."""
        await self.scroll_into_view()
        await self.focus()
        await self._keyboard.press(key, delay_ms=delay_ms)

    async def dispose(self) -> None:
        """Release the underlying Runtime RemoteObject handle."""
        if self._disposed:
            return
        self._disposed = True
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await self._session.send("Runtime.releaseObject", {"objectId": self._object_id})
