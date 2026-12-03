"""CSS selector validation and CDP Runtime/DOM element lookup helpers."""

from __future__ import annotations

import contextlib
import json
from typing import Any, Protocol

from ..cdp.connection import CDPSession
from ..exceptions import CDPError, SelectorError


def validate_css_selector(selector: str) -> str:
    """Validate and normalize a CSS selector string."""
    if not isinstance(selector, str) or not selector.strip():
        raise SelectorError("CSS selector must be a non-empty string")
    return selector


def check_runtime_exception(response: dict[str, Any], *, selector: str | None = None) -> None:
    """Raise SelectorError or CDPError if a CDP Runtime response contains exceptionDetails."""
    exc_details = response.get("exceptionDetails")
    if not isinstance(exc_details, dict):
        return
    exc_obj = exc_details.get("exception", {})
    desc = str(exc_obj.get("description") or exc_details.get("text") or "JS evaluation error")
    if selector is not None and ("SyntaxError" in desc or "not a valid selector" in desc):
        raise SelectorError(f"Invalid CSS selector {selector!r}: {desc}")
    raise CDPError(desc, method="Runtime.evaluate")


class DOMQueryContext(Protocol):
    """Execution-context provider for querying DOM elements in a page or frame."""

    @property
    def session(self) -> CDPSession:
        """Underlying CDP session."""

    @property
    def execution_context_id(self) -> int | None:
        """Optional isolated frame execution context ID."""


async def evaluate_js(
    session: CDPSession,
    expression: str,
    *,
    context_id: int | None = None,
    return_by_value: bool = True,
    await_promise: bool = True,
    selector: str | None = None,
) -> Any:
    """Evaluate JS via CDP Runtime.evaluate and return the value or RemoteObject dict."""
    params: dict[str, Any] = {
        "expression": expression,
        "returnByValue": return_by_value,
        "awaitPromise": await_promise,
    }
    if context_id is not None:
        params["contextId"] = context_id

    res = await session.send("Runtime.evaluate", params)
    check_runtime_exception(res, selector=selector)
    result_obj = res.get("result", {})
    if return_by_value:
        return result_obj.get("value")
    return result_obj


async def query_selector_count(
    session: CDPSession,
    selector: str,
    *,
    context_id: int | None = None,
) -> int:
    """Return the count of DOM elements matching CSS selector."""
    clean = validate_css_selector(selector)
    expr = f"document.querySelectorAll({json.dumps(clean)}).length"
    val = await evaluate_js(
        session,
        expr,
        context_id=context_id,
        return_by_value=True,
        selector=clean,
    )
    return int(val or 0)


async def evaluate_object_ids(
    session: CDPSession,
    expression: str,
    *,
    context_id: int | None = None,
    selector: str | None = None,
) -> list[str]:
    """Evaluate a JS expression returning an array of DOM nodes into RemoteObject IDs."""
    arr_obj = await evaluate_js(
        session,
        expression,
        context_id=context_id,
        return_by_value=False,
        selector=selector,
    )
    array_id = arr_obj.get("objectId") if isinstance(arr_obj, dict) else None
    if not isinstance(array_id, str) or not array_id:
        return []

    try:
        props_res = await session.send(
            "Runtime.getProperties",
            {"objectId": array_id, "ownProperties": True},
        )
        items: list[tuple[int, str]] = []
        for prop in props_res.get("result", []):
            name = prop.get("name", "")
            if not isinstance(name, str) or not name.isdigit():
                continue
            val = prop.get("value")
            if isinstance(val, dict) and isinstance(val.get("objectId"), str):
                items.append((int(name), val["objectId"]))
        items.sort(key=lambda pair: pair[0])
        return [obj_id for _, obj_id in items]
    finally:
        with contextlib.suppress(Exception):
            await session.send("Runtime.releaseObject", {"objectId": array_id})


async def query_selector_object_ids(
    session: CDPSession,
    selector: str,
    *,
    context_id: int | None = None,
) -> list[str]:
    """Resolve all matching DOM nodes into Runtime RemoteObject IDs."""
    clean = validate_css_selector(selector)
    expr = f"Array.from(document.querySelectorAll({json.dumps(clean)}))"
    return await evaluate_object_ids(
        session,
        expr,
        context_id=context_id,
        selector=clean,
    )
