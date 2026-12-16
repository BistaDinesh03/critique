"""Authoritative server-side authentication analytics.

The legacy client events (``login_success``, ``email_verification_success``)
only fire on draft-resume paths. These tests cover the server-side events that
record every completed authentication and every magic-link outcome without
storing a token, an email address, or any other authentication material.
"""

import hashlib
import hmac
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.analytics import VISITOR_COOKIE_NAME
from app.csrf import CSRF_COOKIE_NAME
from app.config import settings
from app.database import SessionLocal
from app.main import app
from app.models import AnalyticsEvent, EmailLoginToken, User


def _unique_email():
    return f"auth_analytics_{uuid.uuid4().hex[:12]}@example.com"


def _visitor():
    return uuid.uuid4().hex


def _synthetic_username(email):
    secret = (settings.SECRET_KEY or "fallback_secret").encode("utf-8")
    return "email_" + hmac.new(
        secret, email.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:16]


def _insert_token(email, minutes_valid=15, used=False):
    raw = "raw_" + uuid.uuid4().hex
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        db.add(
            EmailLoginToken(
                email=email,
                token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                created_at=now,
                expires_at=now + timedelta(minutes=minutes_valid),
                used_at=now if used else None,
                requester_ip_hash="0" * 64,
            )
        )
        db.commit()
    finally:
        db.close()
    return raw


def _cleanup(*emails, visitor=None):
    db = SessionLocal()
    try:
        if visitor:
            db.query(AnalyticsEvent).filter(
                AnalyticsEvent.visitor_id == visitor
            ).delete(synchronize_session=False)
        for email in emails:
            user = db.query(User).filter(User.email == email).first()
            if user:
                db.query(AnalyticsEvent).filter(
                    AnalyticsEvent.user_id == user.id
                ).delete(synchronize_session=False)
                db.delete(user)
            db.query(EmailLoginToken).filter(
                EmailLoginToken.email == email
            ).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _events_for(visitor):
    db = SessionLocal()
    try:
        return (
            db.query(AnalyticsEvent)
            .filter(AnalyticsEvent.visitor_id == visitor)
            .all()
        )
    finally:
        db.close()


def _csrf_from_page(page_response):
    """CSRF value set by a confirmation-page response (jar may hold duplicates)."""
    from http.cookies import SimpleCookie

    cookie = SimpleCookie()
    for header in page_response.headers.get_list("set-cookie"):
        cookie.load(header)
    return cookie[CSRF_COOKIE_NAME].value


def _verify(raw, visitor):
    """Full confirmation flow: GET renders the page, POST consumes + signs in."""
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(VISITOR_COOKIE_NAME, visitor)
    page = client.get(f"/auth/email/verify?token={raw}")
    if page.status_code != 200:
        return page
    csrf = _csrf_from_page(page)
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    return client.post(
        "/auth/email/verify",
        data={"token": raw, "csrf_token": csrf},
        follow_redirects=False,
    )


def test_email_verify_records_opened_login_and_account_created_without_pii():
    email = _unique_email()
    visitor = _visitor()
    _cleanup(email, visitor=visitor)
    raw = _insert_token(email)
    try:
        response = _verify(raw, visitor)
        assert response.status_code in (302, 303, 307)
        assert response.cookies.get(VISITOR_COOKIE_NAME) == visitor

        events = _events_for(visitor)
        names = [event.event_name for event in events]
        assert names.count("email_link_opened") == 1
        assert names.count("login_succeeded") == 1
        assert names.count("account_created") == 1

        for event in events:
            fields = vars(event)
            assert email not in repr(fields)
            assert raw not in repr(fields)
    finally:
        _cleanup(email, visitor=visitor)


def test_expired_email_link_is_recorded_as_expired_not_invalid():
    email = _unique_email()
    visitor = _visitor()
    _cleanup(email, visitor=visitor)
    raw = _insert_token(email, minutes_valid=-5)
    try:
        response = _verify(raw, visitor)
        assert response.status_code in (302, 303, 307)
        assert "error=email_link" in response.headers["location"]

        names = [event.event_name for event in _events_for(visitor)]
        assert names == ["email_link_expired"]
    finally:
        _cleanup(email, visitor=visitor)


@pytest.mark.parametrize("used", [False, True])
def test_unknown_or_replayed_email_link_is_invalid(used):
    email = _unique_email()
    raw = _insert_token(email, used=used) if used else "not_a_real_token"
    visitor = _visitor()
    _cleanup(email, visitor=visitor)
    try:
        response = _verify(raw, visitor)
        assert response.status_code in (302, 303, 307)
        assert "error=email_link" in response.headers["location"]

        names = [event.event_name for event in _events_for(visitor)]
        assert names == ["email_link_invalid"]
    finally:
        _cleanup(email, visitor=visitor)


def test_existing_email_user_logs_in_without_a_second_account_created_event():
    email = _unique_email()
    first_visitor = _visitor()
    second_visitor = _visitor()
    _cleanup(email, visitor=first_visitor)
    _cleanup(email, visitor=second_visitor)
    try:
        first = _verify(_insert_token(email), first_visitor)
        assert first.status_code in (302, 303, 307)

        second = _verify(_insert_token(email), second_visitor)
        assert second.status_code in (302, 303, 307)

        db = SessionLocal()
        try:
            user = db.query(User).filter(User.email == email).first()
            assert user is not None
            names = [
                row[0]
                for row in db.query(AnalyticsEvent.event_name)
                .filter(AnalyticsEvent.user_id == user.id)
                .all()
            ]
        finally:
            db.close()

        assert names.count("email_link_opened") == 2
        assert names.count("login_succeeded") == 2
        assert names.count("account_created") == 1
    finally:
        _cleanup(email, visitor=first_visitor)
        _cleanup(email, visitor=second_visitor)


def test_unexpected_verification_failure_is_recorded_as_failed():
    email = _unique_email()
    blocker_email = _unique_email()
    visitor = _visitor()
    _cleanup(email, blocker_email, visitor=visitor)

    # Occupy the synthetic username the email signup would derive, so the
    # insert fails for a reason that is not the link itself.
    db = SessionLocal()
    try:
        db.add(User(email=blocker_email, username=_synthetic_username(email)))
        db.commit()
    finally:
        db.close()

    raw = _insert_token(email)
    try:
        response = _verify(raw, visitor)
        assert response.status_code in (302, 303, 307)
        assert "error=email_link" in response.headers["location"]

        names = [event.event_name for event in _events_for(visitor)]
        assert names == ["email_link_failed"]
    finally:
        _cleanup(email, blocker_email, visitor=visitor)


def test_email_verify_user_creation_race_preserves_token_and_session(monkeypatch):
    """IntegrityError during user creation must not roll back token consumption.

    Simulates the concurrent race where another request created the account
    between our pre-check and nested-savepoint flush. The outer transaction
    (token consumption) must remain intact.
    """
    from sqlalchemy.orm import Session as SASession

    email = _unique_email()
    visitor = _visitor()
    _cleanup(email, visitor=visitor)
    raw = _insert_token(email)

    # Pre-create the "winning" user, but hide it from the first pre-check so the
    # route takes the create path and hits a real unique constraint on flush.
    db = SessionLocal()
    try:
        db.add(User(email=email, username=_synthetic_username(email)))
        db.commit()
        winner_id = db.query(User.id).filter(User.email == email).scalar()
    finally:
        db.close()

    real_query = SASession.query
    state = {"hidden": False}

    def racing_query(self, *entities, **kwargs):
        q = real_query(self, *entities, **kwargs)
        if len(entities) == 1 and entities[0] is User and not state["hidden"]:
            real_first = q.first

            def first_once(*a, **k):
                result = real_first(*a, **k)
                if result is not None and getattr(result, "email", None) == email:
                    state["hidden"] = True
                    return None
                return result

            q.first = first_once
        return q

    monkeypatch.setattr(SASession, "query", racing_query)
    try:
        response = _verify(raw, visitor)
        assert response.status_code in (302, 303, 307)
        assert "error=email_link" not in response.headers.get("location", "")

        db = SessionLocal()
        try:
            users = db.query(User).filter(User.email == email).all()
            assert len(users) == 1
            user = users[0]
            assert user.id == winner_id

            token_rows = db.query(EmailLoginToken).filter(
                EmailLoginToken.token_hash == hashlib.sha256(raw.encode()).hexdigest()
            ).all()
            assert len(token_rows) == 1
            assert token_rows[0].used_at is not None

            names = [
                row[0]
                for row in db.query(AnalyticsEvent.event_name)
                .filter(AnalyticsEvent.user_id == user.id)
                .all()
            ]
        finally:
            db.close()

        assert names.count("login_succeeded") == 1
        assert names.count("account_created") == 0
        assert [e.event_name for e in _events_for(visitor)].count("email_link_opened") == 1

        # Replaying the same token must fail.
        replay_visitor = _visitor()
        _cleanup(visitor=replay_visitor)
        try:
            replay = _verify(raw, replay_visitor)
            assert replay.status_code in (302, 303, 307)
            assert "error=email_link" in replay.headers.get("location", "")
            replay_names = [e.event_name for e in _events_for(replay_visitor)]
            assert replay_names == ["email_link_invalid"]
        finally:
            _cleanup(visitor=replay_visitor)
    finally:
        _cleanup(email, visitor=visitor)
