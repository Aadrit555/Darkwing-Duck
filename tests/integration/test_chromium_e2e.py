"""Real Chromium end-to-end integration tests using native CDP (no Playwright)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.fixtures.http_server import LocalTestServer

from darkwing_duck import (
    AccessDenied,
    AsyncBrowser,
    Browser,
    ChallengeEncountered,
    HostNotAllowed,
    Policy,
    RateLimited,
    RobotsDenied,
    ServerFailure,
)
from darkwing_duck.cli import main as cli_main


def test_sync_chromium_navigation_dom_input_contexts_and_policy(
    chromium_executable: Path,
    local_server: LocalTestServer,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audit_file = tmp_path / "sync-e2e.jsonl"
    persistent_profile = tmp_path / "persistent-prof"
    policy = Policy(
        allowed_hosts=["127.0.0.1"],
        respect_robots=True,
        requests_per_second=50.0,
        audit_path=audit_file,
    )

    with Browser.launch(
        policy=policy,
        headless=True,
        executable_path=chromium_executable,
        user_data_dir=persistent_profile,
    ) as browser:
        ver = browser.version()
        assert "product" in ver

        page = browser.new_page()
        cdp_loads: list[Any] = []
        responses: list[Any] = []
        page.on("Page.loadEventFired", cdp_loads.append)
        page.on("response", responses.append)

        # Basic navigation, title, content, and redirect tracking
        resp = page.goto(f"{local_server.base_url}/")
        assert resp is not None and resp.status == 200
        assert page.title() == "Darkwing Integration Home"
        assert "Welcome" in page.content()
        assert len(cdp_loads) >= 1

        redir = page.goto(f"{local_server.base_url}/redirect-src")
        assert redir is not None and redir.status == 200
        assert page.title() == "Page Two"
        assert redir.request is not None
        assert len(redir.request.redirect_chain) == 1
        assert redir.request.redirect_chain[0].status == 302

        # History navigation + reload
        back_resp = page.go_back()
        assert back_resp is not None or page.title() == "Darkwing Integration Home"
        assert page.title() == "Darkwing Integration Home"
        fwd_resp = page.go_forward()
        assert fwd_resp is not None or page.title() == "Page Two"
        assert page.title() == "Page Two"
        page.reload()
        assert page.title() == "Page Two"

        # DOM selectors, form controls, physical mouse & keyboard
        page.goto(f"{local_server.base_url}/dom-lab")
        assert page.title() == "DOM & Input Lab"

        rows = page.locator("li.row")
        assert rows.count() == 3
        assert rows.first.text_content() == "Alpha"
        assert rows.nth(1).inner_text() == "Beta"
        assert rows.last.text_content() == "Gamma"

        assert page.locator("#hidden-box").is_visible() is False
        assert page.locator("#disabled-input").is_disabled() is True
        assert page.locator("#username").is_enabled() is True
        assert page.locator("#username").get_attribute("placeholder") == "Enter user"

        username = page.locator("#username")
        username.fill("developer")
        assert username.input_value() == "developer"
        username.clear()
        assert username.input_value() == ""

        username.click()
        page.keyboard.type_text("darkwing")
        assert username.input_value() == "darkwing"
        page.keyboard.press("Enter")
        assert page.locator("#key-log").text_content() == "Enter"

        assert page.locator("#role").select_option("admin") == ["admin"]
        page.locator("#agree").check()
        assert page.locator("#agree").is_checked() is True
        page.locator("#agree").uncheck()
        assert page.locator("#agree").is_checked() is False

        btn = page.locator("#btn")
        box = btn.bounding_box()
        assert box is not None and box["width"] > 0 and box["height"] > 0
        btn.click()
        assert page.locator("#click-log").text_content() == "clicked"
        btn.dblclick()
        assert page.locator("#dbl-log").text_content() == "1"

        page.mouse.wheel(delta_y=120)
        page.wait_for_timeout(100)
        assert page.locator("#wheel-log").text_content() == "120"
        assert page.evaluate("window.scrollY") > 0

        far_btn = page.locator("#far-btn")
        far_btn.scroll_into_view()
        assert far_btn.is_visible() is True

        # Context isolation & multi-tab management
        ctx_a = browser.new_context()
        ctx_b = browser.new_context()
        tab_a = ctx_a.new_page(f"{local_server.base_url}/storage")
        tab_b = ctx_b.new_page(f"{local_server.base_url}/storage")
        tab_a.evaluate("localStorage.setItem('token', 'alpha')")
        assert tab_a.evaluate("localStorage.getItem('token')") == "alpha"
        assert tab_b.evaluate("localStorage.getItem('token')") is None
        tab_a.bring_to_front()
        tab_a.close()
        assert tab_a.is_closed() is True
        ctx_a.close()
        ctx_b.close()

        # Policy enforcement & classification in real Chrome
        page.goto(f"{local_server.base_url}/")
        with pytest.raises(RateLimited) as rate_exc:
            page.locator("#rate-link").click()
        assert rate_exc.value.retry_after == 9.0

        with pytest.raises(HostNotAllowed):
            page.goto(f"{local_server.localhost_url}/")

        with pytest.raises(RobotsDenied):
            page.goto(f"{local_server.base_url}/private/secret")

        with pytest.raises(ChallengeEncountered):
            page.goto(f"{local_server.base_url}/cf-header")

        with pytest.raises(ChallengeEncountered) as markup_exc:
            page.goto(f"{local_server.base_url}/cf-markup")
        assert markup_exc.value.marker == "cf-chl-"

        with pytest.raises(AccessDenied):
            page.goto(f"{local_server.base_url}/denied")

        with pytest.raises(ServerFailure):
            page.goto(f"{local_server.base_url}/boom")

    # Persistent user_data_dir preserved across shutdown
    assert persistent_profile.exists()

    # CLI diagnostics summarize the live audit file
    assert cli_main(["report", str(audit_file)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["verdicts"]["rate_limited"] == 1
    assert report["verdicts"]["robots_denied"] == 1
    assert report["verdicts"]["host_not_allowed"] == 1
    assert report["verdicts"]["challenge"] == 2
    assert report["max_retry_after_seconds"] == 9.0


async def test_async_chromium_temp_profile_cleanup_and_policy(
    chromium_executable: Path,
    local_server: LocalTestServer,
) -> None:
    policy = Policy(
        allowed_hosts=["127.0.0.1"],
        respect_robots=True,
        requests_per_second=50.0,
    )
    browser = await AsyncBrowser.launch(
        policy=policy,
        headless=True,
        executable_path=chromium_executable,
    )
    assert browser._process_manager is not None
    temp_profile = browser._process_manager._launched.profile_dir
    assert temp_profile.exists()

    try:
        page = await browser.new_page()
        resp = await page.goto(f"{local_server.base_url}/", wait_until="domcontentloaded")
        assert resp is not None and resp.status == 200
        assert await page.title() == "Darkwing Integration Home"

        await page.locator("#next-link").click()
        assert await page.title() == "Page Two"

        with pytest.raises(HostNotAllowed):
            await page.goto(f"{local_server.localhost_url}/")

        with pytest.raises(ChallengeEncountered):
            await page.goto(f"{local_server.base_url}/cf-header")
    finally:
        await browser.close()

    # Temporary profile cleaned automatically on close
    assert not temp_profile.exists()
