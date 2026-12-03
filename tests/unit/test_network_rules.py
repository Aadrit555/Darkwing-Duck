"""Unit tests for hostname normalization, IDNA, wildcards, SSRF IPs, and DNS rules."""

from __future__ import annotations

import socket
from typing import Any

import pytest

from darkwing_duck.security import (
    check_destination_network,
    is_loopback_host,
    normalize_host,
    parse_host_rule,
)


def test_idna_normalization_and_strict_wildcard_boundaries() -> None:
    assert normalize_host("Bücher.EXAMPLE.") == "xn--bcher-kva.example"
    assert normalize_host("[::1]") == "::1"
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("::ffff:127.0.0.1")
    assert not is_loopback_host("8.8.8.8")

    wildcard = parse_host_rule("*.example.com")
    assert wildcard.matches("example.com", 443)
    assert wildcard.matches("api.example.com", 443)
    assert not wildcard.matches("example.com.evil.test", 443)
    assert not wildcard.matches("notexample.com", 443)

    port_rule = parse_host_rule("api.example.com:8443")
    assert port_rule.matches("api.example.com", 8443)
    assert not port_rule.matches("api.example.com", 443)

    with pytest.raises(ValueError, match="not a URL"):
        parse_host_rule("https://example.com/path")
    with pytest.raises(ValueError, match="Port out of range"):
        parse_host_rule("example.com:99999")


def test_private_loopback_metadata_and_obfuscated_ip_blocking() -> None:
    rules = (parse_host_rule("127.0.0.1"), parse_host_rule("169.254.169.254"))

    for dangerous_url in (
        "http://127.0.0.1:8080/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://2130706433/",  # decimal 127.0.0.1
        "http://10.0.0.5/",
        "http://192.168.1.10/",
        "http://100.64.0.1/",
        "http://[fd00:ec2::254]/",
    ):
        res = check_destination_network(
            dangerous_url,
            allowed_rules=None,
            allow_private_networks=False,
        )
        assert not res.allowed
        assert res.reason_code == "PRIVATE_NETWORK_BLOCKED"

    explicit = check_destination_network(
        "http://127.0.0.1:8080/health",
        allowed_rules=rules,
        allow_private_networks=True,
    )
    assert explicit.allowed


def test_dns_rebinding_check_and_credentialed_url_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules = (parse_host_rule("rebind.example.com"),)

    cred = check_destination_network(
        "https://user:pass@rebind.example.com/",
        allowed_rules=rules,
    )
    assert not cred.allowed
    assert cred.reason_code == "UNSUPPORTED_SCHEME"

    def fake_getaddrinfo(
        host: str, port: int, type: int = 0
    ) -> list[tuple[Any, Any, Any, str, tuple[Any, ...]]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    blocked = check_destination_network(
        "https://rebind.example.com/",
        allowed_rules=rules,
        allow_private_networks=False,
        check_dns=True,
    )
    assert not blocked.allowed
    assert blocked.reason_code == "PRIVATE_NETWORK_BLOCKED"

    def fail_getaddrinfo(host: str, port: int, type: int = 0) -> list[Any]:
        raise socket.gaierror("NXDOMAIN")

    monkeypatch.setattr(socket, "getaddrinfo", fail_getaddrinfo)
    dns_err = check_destination_network(
        "https://rebind.example.com/",
        allowed_rules=rules,
        allow_private_networks=False,
        check_dns=True,
        fail_on_dns_error=True,
    )
    assert not dns_err.allowed
    assert dns_err.reason_code == "DNS_RESOLUTION_FAILED"
