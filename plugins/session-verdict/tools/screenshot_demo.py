#!/usr/bin/env python3
"""Dev-only: render demo pages in a browser and write the pictures in docs/demo/img/: guide-light.png and guide-dark.png
(the whole guide page) and report.png (the first screen of one fixture report, dark, at double density: the README's).

    python3 plugins/session-verdict/tools/screenshot_demo.py

Needs Playwright with Chromium; the tool itself and the tests do not. Set CHROMIUM_PATH to use an installed
Chromium binary instead of the one Playwright downloads. docs/demo/README.md embeds the two pictures
(GitHub shows an HTML file as source, so the pictures are how the styled page is seen there). They are committed
as ordinary files, and the determinism test does not cover them.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent.parent.parent / "docs" / "demo"
WIDTH = 1280
README_REPORT = "corners"  # a fixture session, not a synthetic variant
README_VIEW = {"width": 1280, "height": 800}


def main() -> None:
    from playwright.sync_api import sync_playwright

    (DEMO / "img").mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        for scheme in ("light", "dark"):
            page = browser.new_page(viewport={"width": WIDTH, "height": 900}, color_scheme=scheme)
            page.goto((DEMO / "guide.html").as_uri())
            page.screenshot(path=str(DEMO / "img" / f"guide-{scheme}.png"), full_page=True)
            page.close()
        page = browser.new_page(viewport=README_VIEW, device_scale_factor=2, color_scheme="dark")
        page.goto((DEMO / f"{README_REPORT}.html").as_uri())
        page.screenshot(path=str(DEMO / "img" / "report.png"))
        page.close()
        browser.close()


if __name__ == "__main__":
    sys.exit(main())
