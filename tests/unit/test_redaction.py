"""Unit tests for sensitive-field detection and recursive secret redaction."""

from __future__ import annotations

from darkwing_duck.security import (
    REDACTED,
    Redactor,
    bound_text,
    is_sensitive_field,
    sanitize_url_summary,
)


def test_sensitive_field_detection_covers_passwords_otps_tokens_and_ordinary_fields() -> None:
    assert is_sensitive_field(input_type="password", selector="#login")
    assert is_sensitive_field(input_type="hidden", selector="input[name=state]")
    assert is_sensitive_field(autocomplete="one-time-code", selector="#code")
    assert is_sensitive_field(selector="input[name='csrf_token']")
    assert is_sensitive_field(aria_label="Credit Card Number")
    assert is_sensitive_field(selector="#custom-secret-box", custom_patterns=("custom-secret-box",))

    assert not is_sensitive_field(input_type="text", selector="#search-query", name="q")
    assert not is_sensitive_field(input_type="email", selector="#username", name="username")


def test_redactor_scrubs_known_secrets_tokens_queries_and_mappings() -> None:
    redactor = Redactor()
    redactor.register_secret("SuperSecretPass123!")

    clean_text, changed = redactor.redact_text(
        "Failed auth with SuperSecretPass123!, Bearer abc.def.ghi, "
        "and https://example.com/cb?code=secret99"
    )
    assert changed is True
    assert "SuperSecretPass123!" not in clean_text
    assert "abc.def.ghi" not in clean_text
    assert "code=secret99" not in clean_text
    assert REDACTED in clean_text

    payload, map_changed = redactor.redact_data(
        {
            "origin": "https://example.com",
            "password": "my-pw",
            "headers": {"Authorization": "Bearer topsecret123", "Accept": "text/html"},
            "items": ["value with SuperSecretPass123!"],
        }
    )
    assert map_changed is True
    assert payload["password"] == REDACTED
    assert payload["headers"]["Authorization"] == REDACTED
    assert payload["headers"]["Accept"] == "text/html"
    assert "SuperSecretPass123!" not in payload["items"][0]

    bounded, trunc = bound_text("abcdef", max_chars=4)
    assert (bounded, trunc) == ("abcd", True)
    assert sanitize_url_summary("https://u:p@Example.COM:8443/a?b=c") == "https://example.com:8443"
