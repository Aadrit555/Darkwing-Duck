"""Sensitive field detection, secret tracking, and pre-serialization redaction."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

REDACTED = "[REDACTED]"

_SENSITIVE_INPUT_TYPES = frozenset({"password", "hidden"})
_SENSITIVE_AUTOCOMPLETE = frozenset(
    {
        "current-password",
        "new-password",
        "one-time-code",
        "cc-number",
        "cc-csc",
        "cc-exp",
        "cc-exp-month",
        "cc-exp-year",
    }
)
_SENSITIVE_KEY_TOKENS = re.compile(
    r"(?:^|[_\-.\s\[\]\"'=:#])"
    r"(?:password|passwd|pwd|passcode|secret|token|otp|totp|mfa|pin|cvv|cvc|csc|"
    r"api[_\-\s]?key|access[_\-\s]?key|private[_\-\s]?key|auth(?:orization)?|bearer|cookie|"
    r"set-cookie|session[_\-\s]?id|csrf|xsrf|ssn|credit[_\-\s]?card|card[_\-\s]?number|"
    r"credential)"
    r"(?:$|[_\-.\s\[\]\"'=:#])",
    re.IGNORECASE,
)
_BEARER_OR_JWT_RE = re.compile(
    r"(?i)(?:bearer\s+[a-z0-9._\-~+/]+=*|basic\s+[a-z0-9+/=]{8,}|"
    r"eyJ[a-zA-Z0-9_-]{8,}\.[a-zA-Z0-9_-]{8,}\.[a-zA-Z0-9_-]{6,}|"
    r"\b(?:ghp|gho|github_pat|sk|rk|pk)_[a-zA-Z0-9_-]{12,}\b)"
)
_URL_QUERY_RE = re.compile(r"(https?://[^\s?#'\"]+)\?([^\s#'\"]+)")
_SENSITIVE_DICT_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "apikey",
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "otp",
        "pin",
        "cvv",
        "cvc",
        "credentials",
        "private_key",
    }
)


def is_sensitive_field(
    *,
    selector: str = "",
    input_type: str = "",
    name: str = "",
    field_id: str = "",
    autocomplete: str = "",
    aria_label: str = "",
    custom_patterns: Sequence[str] = (),
) -> bool:
    """Return True if field metadata or selector matches sensitive-data heuristics."""
    norm_type = input_type.strip().lower()
    if norm_type in _SENSITIVE_INPUT_TYPES:
        return True

    norm_auto = autocomplete.strip().lower()
    if norm_auto in _SENSITIVE_AUTOCOMPLETE:
        return True

    for pattern in custom_patterns:
        cleaned = pattern.strip().lower()
        if cleaned and cleaned in selector.lower():
            return True

    for sample in (selector, name, field_id, aria_label):
        if sample and _SENSITIVE_KEY_TOKENS.search(sample):
            return True

    return False


def bound_text(text: str, *, max_chars: int = 8000) -> tuple[str, bool]:
    """Clamp text to max_chars and report whether truncation occurred."""
    if max_chars <= 0:
        return "", bool(text)
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


def sanitize_url_summary(url: str) -> str:
    """Strip credentials, query parameters, and fragments from HTTP(S) URLs."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    if not scheme:
        return ""
    try:
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return f"{scheme}://"
    if not host:
        return f"{scheme}://"
    norm_host = f"[{host.lower()}]" if ":" in host and not host.startswith("[") else host.lower()
    base = f"{scheme}://{norm_host}:{port}" if port is not None else f"{scheme}://{norm_host}"
    return base


@dataclass
class Redactor:
    """Redacts known secrets, token patterns, URL queries, and sensitive mapping fields."""

    known_secrets: set[str] = field(default_factory=set)
    custom_sensitive_patterns: tuple[str, ...] = ()

    def register_secret(self, value: str) -> None:
        """Track a secret literal so any subsequent output/log scrubbing masks it."""
        if len(value) >= 4:
            self.known_secrets.add(value)

    def register_secrets(self, values: Iterable[str]) -> None:
        for val in values:
            self.register_secret(val)

    def redact_text(self, text: str) -> tuple[str, bool]:
        """Scrub known secrets, auth tokens, and URL query strings from text."""
        if not text:
            return text, False
        result = text
        changed = False

        # Scrub longest secrets first so substrings do not leave fragments
        for secret in sorted(self.known_secrets, key=len, reverse=True):
            if secret in result:
                result = result.replace(secret, REDACTED)
                changed = True

        new_result, n_auth = _BEARER_OR_JWT_RE.subn(REDACTED, result)
        if n_auth:
            result = new_result
            changed = True

        new_result, n_qs = _URL_QUERY_RE.subn(rf"\1?{REDACTED}", result)
        if n_qs:
            result = new_result
            changed = True

        return result, changed

    def redact_data(self, value: Any, *, _depth: int = 0) -> tuple[Any, bool]:
        """Recursively redact mappings, sequences, and strings prior to serialization."""
        if _depth > 16:
            return REDACTED, True

        if isinstance(value, str):
            return self.redact_text(value)

        if isinstance(value, Mapping):
            out: dict[str, Any] = {}
            any_redacted = False
            for k, v in value.items():
                key_str = str(k)
                lower_key = key_str.lower()
                if lower_key in _SENSITIVE_DICT_KEYS or bool(
                    _SENSITIVE_KEY_TOKENS.search(key_str)
                ):
                    out[key_str] = REDACTED
                    if v not in (None, "", REDACTED):
                        any_redacted = True
                    continue
                red_v, sub_changed = self.redact_data(v, _depth=_depth + 1)
                out[key_str] = red_v
                any_redacted = any_redacted or sub_changed
            return out, any_redacted

        if isinstance(value, (list, tuple)):
            items: list[Any] = []
            any_redacted = False
            for item in value:
                red_i, sub_changed = self.redact_data(item, _depth=_depth + 1)
                items.append(red_i)
                any_redacted = any_redacted or sub_changed
            return (tuple(items) if isinstance(value, tuple) else items), any_redacted

        return value, False
