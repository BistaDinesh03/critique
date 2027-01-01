"""Tests for the public /privacy page and footer links across all pages."""

from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"

PAGES_WITH_FOOTER = [
    "index.html",
    "discover.html",
    "my_projects.html",
    "project_detail.html",
    "project_results.html",
    "email_preferences.html",
    "404.html",
    "privacy.html",
]


class _FooterPrivacyLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._footer_depth = 0
        self._current_link = None
        self.privacy_links = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        classes = attr_map.get("class", "").split()

        if tag == "footer":
            if self._footer_depth > 0 or "site-footer" in classes:
                self._footer_depth += 1
            return

        if self._footer_depth == 0:
            return

        if tag == "a" and attr_map.get("href") == "/privacy":
            self._current_link = {"attrs": attr_map, "text_parts": []}

    def handle_data(self, data):
        if self._current_link is not None:
            self._current_link["text_parts"].append(data)

    def handle_endtag(self, tag):
        if self._footer_depth == 0:
            return

        if tag == "a" and self._current_link is not None:
            self._current_link["text"] = "".join(
                self._current_link.pop("text_parts")
            ).strip()
            self.privacy_links.append(self._current_link)
            self._current_link = None
            return

        if tag == "footer":
            self._footer_depth -= 1


def test_privacy_page_returns_200_with_metadata():
    client = TestClient(app)
    response = client.get("/privacy")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "Cookie"

    body = response.text
    assert "<title>Privacy &amp; Data — Critique</title>" in body
    assert '<meta name="description"' in body
    assert '<link rel="canonical" href="http://127.0.0.1:8000/privacy">' in body
    assert '<link rel="stylesheet" href="/static/shared.css">' in body
    assert '<script src="/static/ui.js"></script>' in body


def test_privacy_page_contains_accurate_sections():
    client = TestClient(app)
    body = client.get("/privacy").text

    # Public vs private
    assert "What is public" in body
    assert "What stays private" in body
    assert "Written suggestions are owner-only." in body

    # Stored models and fields
    for term in (
        "User",
        "UserSession",
        "Project",
        "Response",
        "ProjectView",
        "AnalyticsEvent",
        "EmailLoginToken",
        "MakerNotificationPreference",
        "MakerNotification",
        "MakerFeedbackEvent",
        "MakerNotificationAttempt",
        "DigestDeliveredResponse",
        "token_nonce",
        "unsubscribe_token_hash",
        "question_id",
        "ip_hash",
        "requester_ip_hash",
    ):
        assert term in body, f"Missing expected data term: {term}"

    # Accurate unsubscribe token wording (raw nonce vs hashed token)
    assert "raw random nonce" in body
    assert "hashed unsubscribe token nonce" not in body

    # Public responses endpoint includes id
    assert "each response's <code>id</code>, <code>clarity</code>" in body

    # Browser storage disclosures (stay in the browser)
    for key in (
        "critique-theme",
        "critique_feedback_*",
        "critique_feedback_&lt;projectId&gt;_email_fallback",
        "60-minute TTL",
        "critique_project_draft",
        "critique_project_idempotency_key",
        "critique_responded_*",
        "critique_session_retry",
        "critique_discover_scroll",
        "critique_discover_page",
    ):
        assert key in body, f"Missing expected browser storage term: {key}"

    # Cookies and no third-party trackers
    assert "critique_session" in body
    assert "critique_csrf" in body
    assert "critique_visitor" in body
    assert "no third-party analytics scripts" in body.lower()

    # Honest account deletion disclosure (no fake delete button)
    assert "Account deletion is not available yet." in body
    assert "issues/179" in body
    assert "Delete my account" not in body

    # Reporting links and last updated
    assert "SECURITY.md" in body
    assert "/.well-known/security.txt" in body
    assert "https://github.com/BistaDinesh03/critique/issues" in body
    assert "Last updated:" in body


def test_privacy_page_has_no_external_scripts_or_stylesheets():
    html = (FRONTEND_DIR / "privacy.html").read_text(encoding="utf-8")
    assert 'src="http://' not in html
    assert 'src="https://' not in html
    assert 'rel="stylesheet" href="http' not in html


def test_sitemap_includes_privacy():
    client = TestClient(app)
    response = client.get("/sitemap.xml")
    assert response.status_code == 200
    assert "/privacy</loc>" in response.text


@pytest.mark.parametrize("page", PAGES_WITH_FOOTER)
def test_footer_privacy_link_present_on_every_page(page):
    html = (FRONTEND_DIR / page).read_text(encoding="utf-8")
    parser = _FooterPrivacyLinkParser()
    parser.feed(html)

    assert len(parser.privacy_links) == 1, (
        f"{page}: expected exactly 1 footer link to /privacy, "
        f"found {len(parser.privacy_links)}"
    )
    assert parser.privacy_links[0]["text"] == "Privacy"
