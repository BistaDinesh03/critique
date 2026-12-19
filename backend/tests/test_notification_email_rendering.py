"""Notification email rendering and sender-separation tests."""
import asyncio
import html
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

from app import email as email_module
from app.models import (
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationAttempt,
    MakerNotificationPreference,
)

ROOT = Path(__file__).resolve().parents[2]


def test_notification_html_escapes_project_title_and_urls():
    malicious_title = '<script>alert("x")</script> "Quoted"'
    results_url = 'https://critique.page/project/1/results?x="onmouseover"'
    preferences_url = 'https://critique.page/email-preferences?token=abc"onclick="bad()'
    html = email_module._render_notification_html(
        project_title=malicious_title,
        response_count=3,
        results_url=results_url,
        preferences_url=preferences_url,
        kind="digest",
    )
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "&quot;Quoted&quot;" in html
    assert 'onmouseover="' not in html
    assert 'onclick="bad()' not in html
    assert "3 new responses" in html
    assert "Read your feedback" in html
    assert "Notification preferences" in html
    assert "Turn off notifications" in html
    assert "New responses since your last update." in html
    assert "No marketing, ever." in html


def test_notification_html_editorial_structure_and_links():
    results_url = "https://critique.page/project/4242/results"
    preferences_url = "https://critique.page/email-preferences?token=fictional"
    html = email_module._render_notification_html(
        project_title="My Japanese Learning App",
        response_count=3,
        results_url=results_url,
        preferences_url=preferences_url,
        kind="first_response",
    )

    # Editorial hierarchy.
    for copy in (
        "NEW FEEDBACK",
        "Your project has new responses.",
        "People have taken a look at your project. See what they thought.",
        "PROJECT",
        "My Japanese Learning App",
        "3 new responses",
        "Read your feedback",
        "Your written feedback is private &mdash; only you can read it on your results page.",
    ):
        assert copy in html

    # Correct destinations; the same preferences token powers both options.
    assert f'href="{results_url}"' in html
    assert html.count(f'href="{preferences_url}"') == 2
    assert "javascript:" not in html.lower()
    assert "onclick=" not in html

    # Conservative HTML email: tables, inline styles, one media query.
    assert html.startswith("<!DOCTYPE html>")
    assert html.count('role="presentation"') >= 4
    assert "@media only screen and (max-width:620px)" in html
    assert 'bgcolor="#2563eb"' in html
    assert (
        ".critique-button-inner a{display:block!important;width:auto!important;"
        "text-align:center!important;}" in html
    )
    assert ".critique-button a{display:block!important;width:100%!important;}" not in html
    assert "background:#f6f6f3" in html
    assert "background:#fbfbf9" in html

    # Privacy-safe preview text and explicit light-mode intent.
    assert "Written feedback stays private." in html
    assert "3 new responses on your project." in html
    assert "My Japanese Learning App" not in html.split("mso-hide:all;\">")[1].split("</div>")[0]
    assert "color-scheme:light only" in html
    assert "-webkit-text-size-adjust:100%" in html


@pytest.mark.parametrize(
    "count, kind, expected_headline, expected_count",
    [
        (1, "first_response", "Your project has a new response.", "1 new response"),
        (1, "digest", "One more response since your last update.", "1 new response"),
        (2, "digest", "New responses since your last update.", "2 new responses"),
        (0, "first_response", "Nothing new on your project right now.", "No new responses"),
        (-3, "first_response", "Nothing new on your project right now.", "No new responses"),
    ],
)
def test_notification_copy_singular_plural_and_edges(count, kind, expected_headline, expected_count):
    html = email_module._render_notification_html(
        project_title="My project",
        response_count=count,
        results_url="https://critique.page/project/7/results",
        preferences_url="https://critique.page/email-preferences?token=opaque",
        kind=kind,
    )
    text = email_module._render_notification_text(
        project_title="My project",
        response_count=count,
        results_url="https://critique.page/project/7/results",
        preferences_url="https://critique.page/email-preferences?token=opaque",
        kind=kind,
    )
    assert expected_headline in html
    assert expected_headline in text
    assert f"<strong style=\"color:#16181a;font-weight:600;\">{expected_count}</strong>" in html
    assert expected_count in text
    assert " new responseses" not in html


def test_long_project_title_is_escaped_and_wraps_safely():
    title = "A " + "very long Japanese vocabulary and kanji " * 6 + "project"
    rendered = email_module._render_notification_html(
        project_title=title,
        response_count=1,
        results_url="https://critique.page/project/9/results",
        preferences_url="https://critique.page/email-preferences?token=opaque",
        kind="first_response",
    )
    assert html.escape(title, quote=True) in rendered
    assert "word-wrap:break-word" in rendered
    assert title in email_module._render_notification_text(
        project_title=title,
        response_count=1,
        results_url="https://critique.page/project/9/results",
        preferences_url="https://critique.page/email-preferences?token=opaque",
        kind="first_response",
    )


def test_notification_text_has_facts_only_privacy_and_singular_plural():
    text = email_module._render_notification_text(
        project_title="My project",
        response_count=1,
        results_url="https://critique.page/project/7/results",
        preferences_url="https://critique.page/email-preferences?token=opaque",
        kind="first_response",
    )
    assert "My project\n1 new response" in text
    assert "https://critique.page/project/7/results" in text
    assert text.count("https://critique.page/email-preferences?token=opaque") == 2
    assert "Your project has a new response." in text
    assert "People have taken a look" in text
    assert "only you can read it on your results page." in text
    assert "Read your feedback: https://critique.page/project/7/results" in text
    assert "suggestion" not in text
    assert "reviewer" not in text


def test_send_feedback_notification_uses_dedicated_sender_and_idempotency(monkeypatch):
    captured = {}

    class FakeNotificationEmails:
        @classmethod
        async def send_async(cls, payload, options=None):
            captured["payload"] = payload
            captured["options"] = options

    monkeypatch.setattr(email_module.settings, "RESEND_API_KEY", "re_test_not_real")
    monkeypatch.setattr(email_module.settings, "NOTIFICATIONS_EMAIL_FROM", "notifications@critique.page")
    monkeypatch.setattr(email_module, "_build_notification_client", lambda: FakeNotificationEmails)

    delivered, error = asyncio.run(email_module.send_feedback_notification(
        to_email="maker@example.com",
        project_id=42,
        project_title="Private project",
        response_count=2,
        preferences_token="opaque-token",
        kind="digest",
        idempotency_key="stable-idempotency-key",
    ))

    assert delivered is True and error is None
    assert captured["payload"]["from"] == "notifications@critique.page"
    assert captured["payload"]["to"] == ["maker@example.com"]
    assert captured["payload"]["subject"].startswith("New feedback for Private project")
    assert "suggestion" not in repr(captured["payload"])
    assert "reviewer" not in repr(captured["payload"])
    assert captured["options"] == {"idempotency_key": "stable-idempotency-key"}
    assert "/project/42/results" in captured["payload"]["html"]
    assert "token=opaque-token" in captured["payload"]["html"]


def test_magic_link_email_keeps_its_original_sender_and_client(monkeypatch):
    login_calls = []

    class FakeLoginEmails:
        @classmethod
        def send(cls, payload):
            login_calls.append(payload)

    def unexpected_notification_client():
        raise AssertionError("magic link must not use the notification client")

    monkeypatch.setattr(email_module.settings, "RESEND_API_KEY", "re_test_not_real")
    monkeypatch.setattr(email_module.settings, "EMAIL_FROM", "login@critique.page")
    monkeypatch.setattr(email_module.settings, "NOTIFICATIONS_EMAIL_FROM", "notifications@critique.page")
    monkeypatch.setattr(email_module, "_build_client", lambda: FakeLoginEmails)
    monkeypatch.setattr(email_module, "_build_notification_client", unexpected_notification_client)

    assert email_module.send_login_link("reviewer@example.com", "raw-magic-token") is True
    assert len(login_calls) == 1
    payload = login_calls[0]
    assert payload["from"] == "login@critique.page"
    assert payload["reply_to"] == "login@critique.page"
    assert payload["subject"] == "Your Critique sign-in link"
    assert "notifications@critique.page" not in repr(payload)
    assert payload["text"].count("raw-magic-token") == 1


def test_new_tables_compile_on_sqlite_and_postgresql():
    tables = [
        MakerNotificationPreference.__table__,
        MakerNotification.__table__,
        MakerFeedbackEvent.__table__,
        MakerNotificationAttempt.__table__,
    ]
    for table in tables:
        sqlite_ddl = str(CreateTable(table).compile(dialect=sqlite.dialect()))
        postgres_ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        assert table.name in sqlite_ddl
        assert table.name in postgres_ddl
        assert "FOREIGN KEY" in sqlite_ddl


def test_new_ui_is_responsive_accessible_and_discloses_notifications():
    my_projects = (ROOT / "frontend/my_projects.html").read_text(encoding="utf-8")
    preferences = (ROOT / "frontend/email_preferences.html").read_text(encoding="utf-8")
    results = (ROOT / "frontend/project_results.html").read_text(encoding="utf-8")

    for source in (my_projects, preferences, results):
        assert 'name="viewport"' in source

    assert "Manage preferences" in my_projects
    assert 'href="/email-preferences"' in my_projects
    assert "Feedback text is never included" in my_projects
    assert "notification-status" in my_projects
    assert "unread-pill" in my_projects
    assert "You are all caught up" in my_projects

    assert "role=\"status\"" in preferences
    assert "role=\"alert\"" in preferences
    assert 'for="feedback-emails-enabled"' in preferences
    assert 'id="feedback-emails-enabled"' in preferences
    assert 'for="digest-enabled"' in preferences
    assert 'id="email-address-section"' in preferences
    assert "Notification email address" in preferences
    assert "@media (max-width: 520px)" in preferences
    assert "No marketing" in preferences
    assert "Sign in" in preferences
    assert "token" in preferences

    assert "/feedback/mark-read" in results
    assert "marked as read" in results
