"""CDP Input.dispatchMouseEvent driver for pointer movement, clicks, and scrolling."""

from __future__ import annotations

import asyncio

from ..cdp.connection import CDPSession

_BUTTON_MASKS: dict[str, int] = {
    "left": 1,
    "right": 2,
    "middle": 4,
    "back": 8,
    "forward": 16,
}


class AsyncMouse:
    """Dispatches physical mouse operations via CDP Input.dispatchMouseEvent."""

    def __init__(self, session: CDPSession, *, slow_mo_ms: float = 0.0) -> None:
        self._session = session
        self._slow_mo_ms = slow_mo_ms
        self._x: float = 0.0
        self._y: float = 0.0
        self._pressed: set[str] = set()

    @property
    def position(self) -> tuple[float, float]:
        return (self._x, self._y)

    def _buttons_mask(self) -> int:
        mask = 0
        for btn in self._pressed:
            mask |= _BUTTON_MASKS.get(btn, 0)
        return mask

    def _validate_button(self, button: str) -> str:
        if button not in _BUTTON_MASKS:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        return button

    async def move(self, x: float, y: float, *, steps: int = 1) -> None:
        """Move pointer from current coordinates to (x, y) across deterministic linear steps."""
        if steps < 1:
            raise ValueError("steps must be >= 1")
        start_x, start_y = self._x, self._y
        for step in range(1, steps + 1):
            frac = step / steps
            cur_x = start_x + (x - start_x) * frac
            cur_y = start_y + (y - start_y) * frac
            await self._session.send(
                "Input.dispatchMouseEvent",
                {
                    "type": "mouseMoved",
                    "x": cur_x,
                    "y": cur_y,
                    "buttons": self._buttons_mask(),
                },
            )
            self._x = cur_x
            self._y = cur_y

    async def down(self, *, button: str = "left", click_count: int = 1) -> None:
        """Press a mouse button at the current pointer coordinates."""
        btn = self._validate_button(button)
        self._pressed.add(btn)
        await self._session.send(
            "Input.dispatchMouseEvent",
            {
                "type": "mousePressed",
                "x": self._x,
                "y": self._y,
                "button": btn,
                "buttons": self._buttons_mask(),
                "clickCount": click_count,
            },
        )

    async def up(self, *, button: str = "left", click_count: int = 1) -> None:
        """Release a mouse button at the current pointer coordinates."""
        btn = self._validate_button(button)
        self._pressed.discard(btn)
        await self._session.send(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseReleased",
                "x": self._x,
                "y": self._y,
                "button": btn,
                "buttons": self._buttons_mask(),
                "clickCount": click_count,
            },
        )

    async def click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delay_ms: float = 0.0,
    ) -> None:
        """Move to (x, y) and perform a mouse press and release."""
        await self.move(x, y)
        await self.down(button=button, click_count=click_count)
        effective_delay = delay_ms if delay_ms > 0 else self._slow_mo_ms
        if effective_delay > 0:
            await asyncio.sleep(effective_delay / 1000.0)
        await self.up(button=button, click_count=click_count)

    async def dblclick(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        delay_ms: float = 0.0,
    ) -> None:
        """Move to (x, y) and dispatch a double-click sequence."""
        await self.move(x, y)
        await self.down(button=button, click_count=1)
        await self.up(button=button, click_count=1)
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000.0)
        await self.down(button=button, click_count=2)
        await self.up(button=button, click_count=2)

    async def wheel(self, delta_x: float = 0.0, delta_y: float = 0.0) -> None:
        """Dispatch a mouse wheel scroll event at the current pointer position."""
        await self._session.send(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": self._x,
                "y": self._y,
                "deltaX": delta_x,
                "deltaY": delta_y,
            },
        )
