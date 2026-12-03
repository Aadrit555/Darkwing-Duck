"""Unit tests for Policy configuration, allowlists, robots.txt compliance, and pacing."""

from __future__ import annotations

import io
import threading
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from darkwing_duck.exceptions import (
    ActionNotAllowed,
    ApprovalRequiredError,
    HostNotAllowed,
    PolicyConfigurationError,
    PrivateNetworkBlocked,
    RobotsDenied,
    RobotsUnavailable,
    SensitiveDataBlockedError,
    UnsupportedScheme,
)
from darkwing_duck.policy import Policy


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_policy_validation_rejects_invalid_configs() -> None:
    with pytest.raises(ValueError, match="requests_per_second"):
        Policy(requests_per_second=0)
    with pytest.raises(ValueError, match="requests_per_second"):
        Policy(requests_per_second=-1)
    with pytest.raises(ValueError, match="requests_per_second"):
        Policy(requests_per_second=float("nan"))
    with pytest.raises(ValueError, match="requests_per_second"):
        Policy(requests_per_second=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="robots_error_mode"):
        Policy(robots_error_mode="ignore")
    with pytest.raises(ValueError, match="user_agent"):
        Policy(user_agent="   ")
    with pytest.raises(ValueError, match="allowed_hosts"):
        Policy(allowed_hosts="example.com")
    with pytest.raises(ValueError, match="non-empty"):
        Policy(allowed_hosts=["example.com", "  "])
    with pytest.raises(ValueError, match="robots_timeout_seconds"):
        Policy(robots_timeout_seconds=0)
    with pytest.raises(ValueError, match="robots_cache_seconds"):
        Policy(robots_cache_seconds=-0.5)


def test_policy_rejects_non_http_schemes() -> None:
    policy = Policy(respect_robots=False)
    for bad_url in (
        "file:///etc/passwd",
        "data:text/html,<h1>hi</h1>",
        "javascript:alert(1)",
        "/relative/path",
        "http://",
        "http://example.com:badport/",
    ):
        with pytest.raises(UnsupportedScheme):
            policy.before_navigation(bad_url)

    assert policy.audit.summary()["verdicts"]["unsupported_scheme"] == 6


def test_policy_host_allowlist_exact_wildcard_and_ports() -> None:
    policy = Policy(
        allowed_hosts=["Exact.COM", "*.sub.example.org"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    policy.before_navigation("https://exact.com:8443/docs?token=secret")
    policy.before_navigation("https://sub.example.org/apex")
    policy.before_navigation("https://api.sub.example.org/v1")

    for disallowed in (
        "https://other.exact.com/",
        "https://badsub.example.org/",
        "https://example.org/",
    ):
        with pytest.raises(HostNotAllowed):
            policy.before_navigation(disallowed)

    events = policy.audit.events()
    assert all("token=secret" not in str(e) for e in events)
    assert all("/docs" not in str(e) for e in events)
    assert policy.audit.summary()["verdicts"] == {"allowed": 3, "host_not_allowed": 3}


def test_policy_robots_allow_and_disallow(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_user_agents: list[str | None] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 5.0) -> _FakeHTTPResponse:
        seen_user_agents.append(req.get_header("User-agent"))
        return _FakeHTTPResponse(b"User-agent: *\nDisallow: /private/\nAllow: /\n")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=True,
        requests_per_second=100.0,
        user_agent="TestBot/1.0",
    )
    policy.before_navigation("https://example.com/public")
    with pytest.raises(RobotsDenied):
        policy.before_navigation("https://example.com/private/secret")

    # Cached robots parser avoids a second fetch
    assert len(seen_user_agents) == 1
    assert seen_user_agents[0] == "TestBot/1.0"


def test_policy_robots_404_and_error_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_404(req: urllib.request.Request, timeout: float = 5.0) -> Any:
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), io.BytesIO(b""))

    monkeypatch.setattr(urllib.request, "urlopen", raise_404)
    p_404 = Policy(respect_robots=True, requests_per_second=100.0)
    p_404.before_navigation("https://example.com/anything")
    assert p_404.audit.summary()["verdicts"] == {"allowed": 1}

    def raise_503(req: urllib.request.Request, timeout: float = 5.0) -> Any:
        raise urllib.error.HTTPError(req.full_url, 503, "Unavailable", Message(), io.BytesIO(b""))

    monkeypatch.setattr(urllib.request, "urlopen", raise_503)
    p_deny = Policy(respect_robots=True, robots_error_mode="deny")
    with pytest.raises(RobotsUnavailable):
        p_deny.before_navigation("https://example.com/")

    p_allow = Policy(respect_robots=True, robots_error_mode="allow", requests_per_second=100.0)
    p_allow.before_navigation("https://example.com/")
    assert p_allow.audit.summary()["verdicts"] == {"allowed": 1}


def test_policy_robots_cache_is_thread_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    fetch_count = 0
    count_lock = threading.Lock()

    def slow_urlopen(req: urllib.request.Request, timeout: float = 5.0) -> _FakeHTTPResponse:
        nonlocal fetch_count
        time.sleep(0.05)
        with count_lock:
            fetch_count += 1
        return _FakeHTTPResponse(b"User-agent: *\nAllow: /\n")

    monkeypatch.setattr(urllib.request, "urlopen", slow_urlopen)
    policy = Policy(respect_robots=True, requests_per_second=100.0)
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait()
        policy.before_navigation("https://concurrent.example.com/home")

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert fetch_count == 1
    assert policy.audit.summary()["total_events"] == 4


def test_policy_per_host_pacing(tmp_path: Path) -> None:
    audit_file = tmp_path / "pacing.jsonl"
    policy = Policy(
        respect_robots=False,
        requests_per_second=4.0,  # 0.25s interval per host
        audit_path=audit_file,
    )
    start = time.monotonic()
    policy.before_navigation("https://alpha.example.com/1")
    # Different host proceeds without waiting on alpha's cooldown
    policy.before_navigation("https://beta.example.com/1")
    after_distinct = time.monotonic() - start
    assert after_distinct < 0.2

    # Second navigation to alpha must wait for alpha's 0.25s pacing slot
    policy.before_navigation("https://alpha.example.com/2")
    elapsed_same_host = time.monotonic() - start
    assert elapsed_same_host >= 0.22
    assert policy.audit.summary()["total_events"] == 3
    assert audit_file.exists()


def test_policy_robots_https_uses_certifi_context(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_contexts: list[Any] = []

    def fake_urlopen(
        req: urllib.request.Request,
        timeout: float = 5.0,
        context: Any = None,
    ) -> _FakeHTTPResponse:
        seen_contexts.append(context)
        return _FakeHTTPResponse(b"User-agent: *\nAllow: /\n")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    policy = Policy(respect_robots=True, requests_per_second=100.0)
    policy.before_navigation("https://secure.example.com/")
    assert len(seen_contexts) == 1
    assert seen_contexts[0] is not None


def test_policy_robots_loopback_bypasses_http_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.fixtures.http_server import LocalTestServer

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    with LocalTestServer() as srv:
        policy = Policy(respect_robots=True, requests_per_second=100.0)
        policy.before_navigation(f"{srv.base_url}/")
        assert policy.audit.summary()["verdicts"] == {"allowed": 1}


def test_restricted_profile_requires_allowlist_and_blocks_private_networks() -> None:
    with pytest.raises(PolicyConfigurationError):
        Policy(profile="restricted")
    with pytest.raises(PolicyConfigurationError):
        Policy(profile="restricted", allowed_hosts=[])

    restricted = Policy(profile="restricted", allowed_hosts=["example.com", "*.example.org"])
    assert restricted.allow_private_networks_effective is False
    assert restricted.enforce_subresources is True

    with pytest.raises(PrivateNetworkBlocked):
        restricted.before_navigation("http://169.254.169.254/latest/meta-data/")

    narrowed = restricted.narrow_hosts(["sub.example.org", "evil.net"])
    assert narrowed is not None
    assert [r.host_pattern for r in narrowed] == ["sub.example.org"]

    with pytest.raises(ActionNotAllowed):
        restricted.enforce_action("fill_ordinary", origin="https://example.com")
    with pytest.raises(ApprovalRequiredError):
        restricted.enforce_action("submit_consequential", origin="https://example.com")
    with pytest.raises(SensitiveDataBlockedError):
        restricted.enforce_action(
            "fill_ordinary",
            origin="https://example.com",
            field_metadata={"type": "password"},
        )

    with pytest.warns(UserWarning, match="Development policy profile"):
        dev_policy = Policy(profile="development")
    assert dev_policy.allow_private_networks_effective is True


def test_policy_evaluate_dry_run_is_side_effect_free() -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=True,
        requests_per_second=1.0,
    )
    ok = policy.evaluate("navigate", "https://example.com/home?secret=123")
    assert ok.verdict == "allowed"
    assert ok.evaluated_destination == "https://example.com"
    assert "ACTION_PERMITTED" in ok.reason_codes

    denied = policy.evaluate("navigate", "https://blocked.test/path")
    assert denied.verdict == "denied"
    assert denied.reason_codes == ("HOST_NOT_ALLOWED",)

    pw = policy.evaluate("fill_ordinary", selector="input[type='password']")
    assert pw.verdict == "denied"
    assert pw.reason_codes == ("SENSITIVE_DATA_BLOCKED",)
    # Side-effect free: dry-run wrote zero audit events
    assert policy.audit.summary()["total_events"] == 0


def test_policy_dry_run_and_live_execution_parity() -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=True,
        requests_per_second=50.0,
    )
    events_before = len(policy.audit.events())

    # Pre-seed robots parser cache to verify cached robots denial parity without network I/O
    import time
    from urllib.robotparser import RobotFileParser

    rp = RobotFileParser()
    rp.parse(["User-agent: *", "Disallow: /private/"])
    policy._robots_cache["https://example.com"] = (time.monotonic() + 60.0, rp)

    cases: list[tuple[Any, str | None, str, type[Exception] | None]] = [
        ("navigate", "https://example.com/public", "", None),
        ("navigate", "https://example.com/private/secret", "", RobotsDenied),
        ("navigate", "https://other.test/page", "", HostNotAllowed),
        ("navigate", "http://127.0.0.1:8000/", "", PrivateNetworkBlocked),
        ("navigate", "javascript:alert(1)", "", UnsupportedScheme),
        ("fill_ordinary", None, "input[type='text']", ActionNotAllowed),
        ("fill_ordinary", None, "input[type='password']", SensitiveDataBlockedError),
        ("submit_consequential", None, "#checkout", ApprovalRequiredError),
    ]

    for action, dest, selector, expected_exc in cases:
        decision = policy.evaluate(action, dest, selector=selector)
        # Dry-run MUST NOT append audit events
        assert len(policy.audit.events()) == events_before

        if expected_exc is None:
            assert decision.verdict == "allowed"
            assert dest is not None
            policy.before_navigation(dest, pace=False)
            events_before += 1
        else:
            assert decision.verdict in ("denied", "approval_required")
            with pytest.raises(expected_exc) as exc_info:
                if dest is not None:
                    policy.before_navigation(dest, pace=False)
                else:
                    policy.enforce_action(action, origin="https://example.com", selector=selector)
            assert exc_info.value.error_code == decision.reason_codes[0]
            events_before += 1
    assert len(policy.audit.events()) == events_before
