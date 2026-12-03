"""Native CDP DOM element handles, CSS selector querying, and lazy locators."""

from __future__ import annotations

from .element import AsyncElementHandle
from .locator import AsyncLocator
from .selectors import DOMQueryContext, validate_css_selector
from .semantic import (
    format_semantic_selector,
    resolve_by_label_object_ids,
    resolve_by_role_object_ids,
    resolve_by_text_object_ids,
    validate_semantic_arg,
)

__all__ = [
    "AsyncElementHandle",
    "AsyncLocator",
    "DOMQueryContext",
    "format_semantic_selector",
    "resolve_by_label_object_ids",
    "resolve_by_role_object_ids",
    "resolve_by_text_object_ids",
    "validate_css_selector",
    "validate_semantic_arg",
]
