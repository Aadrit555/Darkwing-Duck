"""Minimal synchronous example demonstrating Darkwing-Duck policy enforcement."""

from __future__ import annotations

from darkwing_duck import (
    AccessDenied,
    ChallengeEncountered,
    HostNotAllowed,
    Policy,
    RateLimited,
    RobotsDenied,
)
from darkwing_duck.sync_api import sync_playwright


def main() -> None:
    policy = Policy(
        allowed_hosts=["example.com", "*.example.com"],
        requests_per_second=0.5,
        respect_robots=True,
        audit_path="artifacts/darkwing-duck-sync.jsonl",
    )

    with sync_playwright(policy=policy) as p:
        browser = p.chromium.launch(headless=False, slow_mo=100)
        page = browser.new_page()
        try:
            page.goto("https://example.com")
            print(page.title())
            page.get_by_role("link", name="More information").click()
        except HostNotAllowed as exc:
            print(f"Navigation blocked by allowlist: {exc}")
        except RobotsDenied as exc:
            print(f"Navigation disallowed by robots.txt: {exc}")
        except RateLimited as exc:
            print(f"Server asked us to slow down; retry-after={exc.retry_after}")
        except ChallengeEncountered:
            # Stop automation; an authorized operator may inspect manually.
            page.pause()
        except AccessDenied as exc:
            print(f"Access denied: {exc}")
        finally:
            print(policy.audit.summary())
            browser.close()


if __name__ == "__main__":
    main()
