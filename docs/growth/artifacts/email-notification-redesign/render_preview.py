"""Render a local, fictional-only preview of the production notification email.

This script is deliberately offline and side-effect free:

* It calls the real ``app.email._render_notification_html`` renderer.
* It uses only invented project/title/token values.
* It never builds a Resend client, never sends, and never touches production.
* The logo request is fulfilled from the local ``static/logo.png`` via
  Playwright route interception, so the saved HTML is byte-for-byte what the
  renderer produces.

Usage (from the repository root)::

    python docs/growth/artifacts/email-notification-redesign/render_preview.py before
    python docs/growth/artifacts/email-notification-redesign/render_preview.py after

The first argument is an output label; files are written next to this script.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "backend"))

from app import email as email_module  # noqa: E402
from app.config import settings  # noqa: E402

# Fictional preview configuration. No real accounts, projects, or tokens.
settings.APP_URL = "https://critique.page"

PROJECT_TITLE = "My Japanese Learning App"
RESPONSE_COUNT = 3
RESULTS_URL = email_module._notification_results_url(4242)
PREFERENCES_URL = email_module._notification_preferences_url("fictional-preview-token-only")
KIND = "first_response"


def render() -> tuple[str, str]:
    """Return the production HTML and its plain-text fallback."""
    html = email_module._render_notification_html(
        project_title=PROJECT_TITLE,
        response_count=RESPONSE_COUNT,
        results_url=RESULTS_URL,
        preferences_url=PREFERENCES_URL,
        kind=KIND,
    )
    text = email_module._render_notification_text(
        project_title=PROJECT_TITLE,
        response_count=RESPONSE_COUNT,
        results_url=RESULTS_URL,
        preferences_url=PREFERENCES_URL,
        kind=KIND,
    )
    return html, text


def screenshot(html: str, label: str) -> None:
    """Capture cropped desktop, mobile and dark-mode shots of the exact HTML."""
    from PIL import Image
    from playwright.sync_api import sync_playwright

    logo = ROOT / "static" / "logo.png"

    def serve_logo(route):
        route.fulfill(path=str(logo), content_type="image/png")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        variants = [
            ("desktop", 1280, 900, "light"),
            ("mobile", 375, 812, "light"),
            ("desktop-dark", 1280, 900, "dark"),
        ]
        for name, width, height, scheme in variants:
            context = browser.new_context(
                viewport={"width": width, "height": height},
                device_scale_factor=2,
                color_scheme=scheme,
            )
            page = context.new_page()
            page.route("**/static/logo.png", serve_logo)
            page.set_content(html, wait_until="load")
            path = HERE / f"{label}-{name}.png"
            page.screenshot(path=str(path), full_page=True)
            card = page.locator(".critique-card").bounding_box()
            content_bottom = int((card["y"] + card["height"] + 24) * 2)
            image = Image.open(path)
            if content_bottom < image.height:
                image.crop((0, 0, image.width, content_bottom)).save(path)
            context.close()
        browser.close()


def main() -> None:
    label = sys.argv[1] if len(sys.argv) > 1 else "preview"
    html, text = render()
    (HERE / f"{label}-email.html").write_text(html, encoding="utf-8")
    (HERE / f"{label}-email.txt").write_text(text, encoding="utf-8")
    screenshot(html, label)
    print(f"Wrote {label}-email.html, {label}-email.txt and screenshots to {HERE}")


if __name__ == "__main__":
    main()
