"""Minimal asynchronous example using Darkwing-Duck's native CDP AsyncBrowser API."""

from __future__ import annotations

import asyncio

from darkwing_duck import (
    AccessDenied,
    ChallengeEncountered,
    HostNotAllowed,
    Policy,
    RateLimited,
    RobotsDenied,
)
from darkwing_duck.async_api import AsyncBrowser


async def main() -> None:
    policy = Policy(
        allowed_hosts=["example.com", "*.example.com"],
        requests_per_second=0.5,
        respect_robots=True,
        audit_path="artifacts/darkwing-duck-async.jsonl",
    )

    async with await AsyncBrowser.launch(policy=policy, headless=False) as browser:
        page = await browser.new_page()
        try:
            await page.goto("https://example.com")
            print(await page.title())
        except HostNotAllowed as exc:
            print(f"Navigation blocked by allowlist: {exc}")
        except RobotsDenied as exc:
            print(f"Navigation disallowed by robots.txt: {exc}")
        except RateLimited as exc:
            print(f"Server rate limited; retry-after={exc.retry_after}")
        except ChallengeEncountered as exc:
            print(f"Challenge encountered ({exc.marker or 'header'}). Stopping automation.")
        except AccessDenied as exc:
            print(f"Access denied: {exc}")
        finally:
            print(policy.audit.summary())


if __name__ == "__main__":
    asyncio.run(main())
