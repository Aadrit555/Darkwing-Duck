"""Structured HTTP Request, Response, and RedirectHop models for CDP network events."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..audit import origin_from_url
from ..classify import Verdict


def normalize_headers(headers: Mapping[str, Any] | None) -> dict[str, str]:
    """Return a copy of HTTP headers with lowercased string keys."""
    if not headers:
        return {}
    return {str(k).lower(): str(v) for k, v in headers.items()}


@dataclass(frozen=True)
class RedirectHop:
    """Single redirect hop recorded before a final request URL."""

    url: str
    status: int
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Request:
    """HTTP request tracked through CDP Network events."""

    request_id: str
    url: str
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)
    resource_type: str = "Other"
    frame_id: str | None = None
    loader_id: str | None = None
    timestamp: float | None = None
    redirect_chain: tuple[RedirectHop, ...] = ()
    failure_text: str | None = None

    def is_navigation_request(self) -> bool:
        """Return True when this request fetches a frame or page Document."""
        return self.resource_type == "Document"

    @property
    def origin(self) -> str:
        return origin_from_url(self.url)


@dataclass
class Response:
    """HTTP response received from CDP Network.responseReceived."""

    url: str
    status: int
    status_text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    mime_type: str = ""
    request: Request | None = None
    frame_id: str | None = None
    loader_id: str | None = None
    timing: dict[str, Any] | None = None
    verdict: Verdict | None = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def origin(self) -> str:
        return origin_from_url(self.url)
