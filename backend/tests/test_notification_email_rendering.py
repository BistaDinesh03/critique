"""Notification email rendering and sender-separation tests."""
import asyncio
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
    assert "3 responses" in html
    assert "View Feedback" in html
    assert "Change notification preferences" in html
    assert "New feedback since your last digest" in html
    assert "No marketing" in html


def test_notification_html_mobile_button_preheader_and_contrast():
    html = email_module._render_notification_html(
        project_title="My Japanese Learning App",
        response_count=3,
        results_url="https://critique.page/project/4242/results",
        preferences_url="https://critique.page/email-preferences?token=fictional",
        kind="first_response",
    )

    # Mobile CTA fills the cell without content-box padding overflow.
    assert ".critique-button a{display:block!important;width:auto!important;}" in html
    assert ".critique-button a{display:block!important;width:100%!important;}" not in html

    # Privacy-safe hidden preview text; no project title or reviewer content.
    assert "New feedback is waiting on your results page" in html
    assert "This email never includes what people wrote." in html

    # Footer text and preference link meet WCAG AA on white (>= 4.5:1).
    assert "line-height:20px;color:#6b7280;" in html
    assert "#9ca3af" not in html
    assert "color:#6b7280;text-decoration:underline;" in html

    # Explicit light-mode intent and iOS text-size control.
    assert "color-scheme:light only" in html
    assert "-webkit-text-size-adjust:100%" in html


def test_notification_text_has_facts_only_and_singular_plural():
    text = email_module._render_notification_text(
        project_title="My project",
        response_count=1,
        results_url="https://critique.page/project/7/results",
        preferences_url="https://critique.page/email-preferences?token=opaque",
        kind="first_response",
    )
    assert "My project has 1 response." in text
    assert "https://critique.page/project/7/results" in text
    assert "https://critique.page/email-preferences?token=opaque" in text
    assert "New feedback for your project" in text
    assert "never includes what people wrote" in text

    digest_text = email_module._render_notification_text(
        project_title="My project",
        response_count=2,
        results_url="https://critique.page/project/7/results",
        preferences_url="https://critique.page/email-preferences?token=opaque",
        kind="digest",
    )
    assert "2 responses" in digest_text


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

    assert "Change email preferences" in my_projects
    assert "never include feedback text" in my_projects
    assert "unread-pill" in my_projects
    assert "You are all caught up" in my_projects

    assert "role=\"status\"" in preferences
    assert "role=\"alert\"" in preferences
    assert "<label for=\"feedback-emails-enabled\">" in preferences
    assert "@media (max-width: 520px)" in preferences
    assert "No marketing" in preferences
    assert "Sign in" in preferences
    assert "token" in preferences

    assert "/feedback/mark-read" in results
    assert "marked as read" in results
