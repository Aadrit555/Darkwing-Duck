"""Example: Accessibility snapshot, semantic locators, and scoped screenshot capture."""

from __future__ import annotations

from pathlib import Path

from darkwing_duck import Browser, LaunchConfig, Policy


def main() -> None:
    shot_dir = Path("artifacts/example-shots")
    shot_dir.mkdir(parents=True, exist_ok=True)

    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        requests_per_second=1.0,
    )
    config = LaunchConfig(headless=True, screenshot_dir=shot_dir)

    with Browser.launch(policy=policy, config=config) as browser:
        page = browser.new_page("https://example.com/")
        snap = page.accessibility_snapshot(max_nodes=100)
        print("Accessibility node count:", snap["node_count"])

        more_info = page.get_by_role("link", name="More information").first
        print("Link visible:", more_info.is_visible())

        img_bytes = page.screenshot(
            path="example-home.png",
            full_page=True,
            overwrite=True,
        )
        print("Saved screenshot bytes:", len(img_bytes))


if __name__ == "__main__":
    main()
