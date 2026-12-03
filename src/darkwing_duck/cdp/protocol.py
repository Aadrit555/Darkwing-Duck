"""CDP JSON-RPC message encoding, decoding, and thread-safe request ID allocation."""

from __future__ import annotations

import itertools
import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..exceptions import CDPError


class RequestIdGenerator:
    """Thread-safe sequential generator for unique CDP command request IDs."""

    def __init__(self, start: int = 1) -> None:
        self._counter = itertools.count(start)
        self._lock = threading.Lock()

    def next_id(self) -> int:
        with self._lock:
            return next(self._counter)


@dataclass(frozen=True)
class CDPErrorPayload:
    """Error payload returned by Chromium for a failed CDP command."""

    code: int
    message: str
    data: str | None = None


@dataclass(frozen=True)
class CDPResponseMessage:
    """Decoded CDP command response frame."""

    id: int
    session_id: str | None
    result: dict[str, Any]
    error: CDPErrorPayload | None = None


@dataclass(frozen=True)
class CDPEventMessage:
    """Decoded CDP asynchronous event frame."""

    method: str
    params: dict[str, Any]
    session_id: str | None = None


def encode_command(
    cmd_id: int,
    method: str,
    params: Mapping[str, Any] | None = None,
    *,
    session_id: str | None = None,
) -> str:
    """Serialize a CDP command envelope as a JSON string."""
    if not method or not isinstance(method, str):
        raise ValueError("CDP method name must be a non-empty string")
    payload: dict[str, Any] = {
        "id": cmd_id,
        "method": method,
    }
    if params is not None:
        payload["params"] = dict(params)
    if session_id is not None:
        payload["sessionId"] = session_id
    return json.dumps(payload, separators=(",", ":"))


def decode_message(raw: str | bytes) -> CDPResponseMessage | CDPEventMessage:
    """Decode a raw JSON CDP message into a response or event object."""
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as exc:
        raise CDPError(f"Malformed CDP JSON frame: {exc}") from exc

    if not isinstance(parsed, dict):
        raise CDPError("CDP message frame must be a JSON object")

    if "sessionId" in parsed and parsed["sessionId"] is not None:
        raw_session_id = parsed["sessionId"]
        if not isinstance(raw_session_id, str) or not raw_session_id:
            raise CDPError("CDP sessionId must be a non-empty string")
        session_id: str | None = raw_session_id
    else:
        session_id = None

    if "id" in parsed:
        cmd_id = parsed["id"]
        if isinstance(cmd_id, bool) or not isinstance(cmd_id, int):
            raise CDPError("CDP response id must be an integer")
        raw_error = parsed.get("error")
        if raw_error is not None:
            if not isinstance(raw_error, dict):
                raise CDPError("CDP response error must be a JSON object")
            code = raw_error.get("code", -1)
            msg = str(raw_error.get("message", "Unknown CDP error"))
            data = raw_error.get("data")
            err = CDPErrorPayload(
                code=int(code) if isinstance(code, int) and not isinstance(code, bool) else -1,
                message=msg,
                data=str(data) if data is not None else None,
            )
            return CDPResponseMessage(id=cmd_id, session_id=session_id, result={}, error=err)

        raw_result = parsed.get("result", {})
        if not isinstance(raw_result, dict):
            raise CDPError("CDP response result must be a JSON object")
        return CDPResponseMessage(id=cmd_id, session_id=session_id, result=raw_result, error=None)

    method = parsed.get("method")
    if isinstance(method, str) and method:
        raw_params = parsed.get("params", {})
        if not isinstance(raw_params, dict):
            raise CDPError("CDP event params must be a JSON object")
        return CDPEventMessage(method=method, params=raw_params, session_id=session_id)

    raise CDPError("CDP frame contains neither a response id nor an event method")
