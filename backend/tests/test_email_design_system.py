"""Focused tests for the shared Critique email design system."""

from app import email as email_module


def test_all_email_templates_share_branding_and_plain_text():
    login_html = email_module._render_email_html("https://critique.page/auth/email/verify?token=tok")
    login_text = email_module._render_email_text("https://critique.page/auth/email/verify?token=tok")

    digest = [{"project_id": 1, "project_title": "Alpha", "total": 2, "clarity": {"very_clear": 50, "mostly_clear": 50, "confusing": 0}}]
    digest_html = email_module._render_digest_html(digest, "https://critique.page/email-preferences?token=pref")
    digest_text = email_module._render_digest_text(digest, "https://critique.page/email-preferences?token=pref")

    notif_html = email_module._render_notification_html(
        project_title="Alpha",
        response_count=2,
        results_url="https://critique.page/project/1/results",
        preferences_url="https://critique.page/email-preferences?token=pref",
        kind="first_response",
    )
    notif_text = email_module._render_notification_text(
        project_title="Alpha",
        response_count=2,
        results_url="https://critique.page/project/1/results",
        preferences_url="https://critique.page/email-preferences?token=pref",
        kind="first_response",
    )

    for html in (login_html, digest_html, notif_html):
        assert "<!DOCTYPE html>" in html
        assert "Critique" in html
        assert "color-scheme:light only" in html
        assert "mso-hide:all" in html  # preheader
        assert "critique.page" in html or "127.0.0.1:8000" in html

    for text in (login_text, digest_text, notif_text):
        assert "Critique" in text
        assert text.strip()

    # Weekly digest wording is weekly/accurate, not "daily digest".
    assert "weekly critique digest" in digest_html.lower()  # title keeps weekly label
    assert "WEEKLY DIGEST" in digest_html
    assert "weekly" in digest_text.lower()
    assert "Your latest feedback summary" in digest_html
    assert "Your latest feedback summary" in digest_text
    assert "daily digest" not in digest_html.lower()
    assert "daily digest" not in digest_text.lower()

    # Preferences/controls present where applicable.
    assert "Notification preferences" in digest_html
    assert "Turn off digest emails" in digest_html
    assert "Notification preferences" in notif_html
    assert "Turn off notifications" in notif_html

    # Digest keeps a clear results CTA and plain-text link.
    assert "View results" in digest_html
    assert "View results: https://critique.page/project/1/results" in digest_text or "View results: http://127.0.0.1:8000/project/1/results" in digest_text
