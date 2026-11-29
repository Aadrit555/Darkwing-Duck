"""CDP Input.dispatchKeyEvent driver for key presses, chords, and text typing."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from ..cdp.connection import CDPSession


@dataclass(frozen=True)
class _KeyDescriptor:
    key: str
    code: str
    vk_code: int
    text: str = ""
    modifier_bit: int = 0


_NAMED_KEYS: dict[str, _KeyDescriptor] = {
    "Enter": _KeyDescriptor("Enter", "Enter", 13, "\r"),
    "Return": _KeyDescriptor("Enter", "Enter", 13, "\r"),
    "Tab": _KeyDescriptor("Tab", "Tab", 9),
    "Escape": _KeyDescriptor("Escape", "Escape", 27),
    "Esc": _KeyDescriptor("Escape", "Escape", 27),
    "Backspace": _KeyDescriptor("Backspace", "Backspace", 8),
    "Delete": _KeyDescriptor("Delete", "Delete", 46),
    "Insert": _KeyDescriptor("Insert", "Insert", 45),
    "Space": _KeyDescriptor(" ", "Space", 32, " "),
    " ": _KeyDescriptor(" ", "Space", 32, " "),
    "ArrowUp": _KeyDescriptor("ArrowUp", "ArrowUp", 38),
    "ArrowDown": _KeyDescriptor("ArrowDown", "ArrowDown", 40),
    "ArrowLeft": _KeyDescriptor("ArrowLeft", "ArrowLeft", 37),
    "ArrowRight": _KeyDescriptor("ArrowRight", "ArrowRight", 39),
    "Home": _KeyDescriptor("Home", "Home", 36),
    "End": _KeyDescriptor("End", "End", 35),
    "PageUp": _KeyDescriptor("PageUp", "PageUp", 33),
    "PageDown": _KeyDescriptor("PageDown", "PageDown", 34),
    "Alt": _KeyDescriptor("Alt", "AltLeft", 18, modifier_bit=1),
    "Control": _KeyDescriptor("Control", "ControlLeft", 17, modifier_bit=2),
    "Ctrl": _KeyDescriptor("Control", "ControlLeft", 17, modifier_bit=2),
    "Meta": _KeyDescriptor("Meta", "MetaLeft", 91, modifier_bit=4),
    "Shift": _KeyDescriptor("Shift", "ShiftLeft", 16, modifier_bit=8),
    **{f"F{n}": _KeyDescriptor(f"F{n}", f"F{n}", 111 + n) for n in range(1, 13)},
}


def _describe_key(key: str) -> _KeyDescriptor:
    if key in _NAMED_KEYS:
        return _NAMED_KEYS[key]
    if len(key) == 1:
        cp = ord(key)
        if "a" <= key <= "z":
            return _KeyDescriptor(key, f"Key{key.upper()}", ord(key.upper()), key)
        if "A" <= key <= "Z":
            return _KeyDescriptor(key, f"Key{key}", ord(key), key)
        if "0" <= key <= "9":
            return _KeyDescriptor(key, f"Digit{key}", cp, key)
        return _KeyDescriptor(key, "", cp if cp < 128 else 0, key)
    raise ValueError(f"Unknown key name: {key!r}")


def _split_chord(combo: str) -> list[str]:
    if not combo:
        raise ValueError("key must not be empty")
    if combo == "+":
        return ["+"]
    parts = combo.split("+")
    if combo.endswith("+") and len(parts) >= 2 and parts[-1] == "":
        parts = [*parts[:-2], "+"]
    if any(p == "" for p in parts):
        raise ValueError(f"Malformed key chord: {combo!r}")
    return parts


class AsyncKeyboard:
    """Dispatches keyboard events via CDP Input.dispatchKeyEvent."""

    def __init__(self, session: CDPSession, *, slow_mo_ms: float = 0.0) -> None:
        self._session = session
        self._slow_mo_ms = slow_mo_ms
        self._modifiers: int = 0

    async def down(self, key: str) -> None:
        """Dispatch keyDown / rawKeyDown for key."""
        desc = _describe_key(key)
        if desc.modifier_bit:
            self._modifiers |= desc.modifier_bit
        event_type = "keyDown" if desc.text else "rawKeyDown"
        payload: dict[str, object] = {
            "type": event_type,
            "key": desc.key,
            "modifiers": self._modifiers,
        }
        if desc.code:
            payload["code"] = desc.code
        if desc.vk_code:
            payload["windowsVirtualKeyCode"] = desc.vk_code
        if desc.text and not (self._modifiers & 6):  # omit text when Control/Meta chord held
            payload["text"] = desc.text
            payload["unmodifiedText"] = desc.text
        await self._session.send("Input.dispatchKeyEvent", payload)

    async def up(self, key: str) -> None:
        """Dispatch keyUp for key."""
        desc = _describe_key(key)
        if desc.modifier_bit:
            self._modifiers &= ~desc.modifier_bit
        payload: dict[str, object] = {
            "type": "keyUp",
            "key": desc.key,
            "modifiers": self._modifiers,
        }
        if desc.code:
            payload["code"] = desc.code
        if desc.vk_code:
            payload["windowsVirtualKeyCode"] = desc.vk_code
        await self._session.send("Input.dispatchKeyEvent", payload)

    async def press(self, key: str, *, delay_ms: float = 0.0) -> None:
        """Press and release a key or modifier chord (e.g. 'Enter', 'Control+a')."""
        parts = _split_chord(key)
        modifiers = parts[:-1]
        main_key = parts[-1]

        for mod in modifiers:
            await self.down(mod)
        await self.down(main_key)
        effective_delay = delay_ms if delay_ms > 0 else self._slow_mo_ms
        if effective_delay > 0:
            await asyncio.sleep(effective_delay / 1000.0)
        await self.up(main_key)
        for mod in reversed(modifiers):
            await self.up(mod)

    async def type_text(self, text: str, *, delay_ms: float = 0.0) -> None:
        """Type a string character-by-character using CDP key events."""
        effective_delay = delay_ms if delay_ms > 0 else self._slow_mo_ms
        for ch in text:
            if ch == "\n":
                await self.press("Enter")
            else:
                await self.down(ch)
                await self.up(ch)
            if effective_delay > 0:
                await asyncio.sleep(effective_delay / 1000.0)
