"""Tests for passwordless email authentication.

Covers /auth/email/start and /auth/email/verify.

Design notes:
- No real Resend calls. _build_client is monkeypatched at the service seam.
- No real API key. settings.RESEND_API_KEY is temporarily set to a dummy value.
- Uses follow_redirects=False so cookies and Location headers are inspectable.
"""
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.database import init_db, SessionLocal
from app.models import AnalyticsEvent, User, EmailLoginToken
from app.config import settings
from app.csrf import generate_csrf_token, CSRF_COOKIE_NAME
from app import auth as auth_module
from app.rate_limit import reset_rate_limits


def _unique_email():
    return f"email_test_{uuid.uuid4().hex[:12]}@example.com"


@pytest.fixture
def client():
    """Plain test client with a CSRF cookie set."""
    init_db()
    c = TestClient(app, follow_redirects=False)
    token = generate_csrf_token()
    c.cookies.set(CSRF_COOKIE_NAME, token)
    c.headers["X-CSRF-Token"] = token
    return c


@pytest.fixture
def fake_email(monkeypatch):
    """Monkeypatch the Resend seam and set config values for the test."""
    sent = []
    class FakeEmails:
        @staticmethod
        def send(payload):
            sent.append(payload)
    monkeypatch.setattr("app.email._build_client", lambda: FakeEmails)
    monkeypatch.setattr(settings, "RESEND_API_KEY", "test_key_not_real")
    monkeypatch.setattr(settings, "EMAIL_FROM", "Critique <login@example.com>")
    return sent


@pytest.fixture(autouse=True)
def reset_cooldown():
    """Clear the per-email cooldown between tests."""
    auth_module._EMAIL_COOLDOWN.clear()
    yield
    auth_module._EMAIL_COOLDOWN.clear()


def _cleanup_user_by_email(email):
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.email == email).first()
        if u:
            # Verification now records server-side analytics with a user FK.
            db.query(AnalyticsEvent).filter(AnalyticsEvent.user_id == u.id).delete(
                synchronize_session=False
            )
            db.delete(u)
            db.commit()
    finally:
        db.close()


def _cleanup_tokens_by_email(email):
    db = SessionLocal()
    try:
        for row in db.query(EmailLoginToken).filter(EmailLoginToken.email == email).all():
            db.delete(row)
        db.commit()
    finally:
        db.close()


# ---------------- /auth/email/start ----------------

def test_start_valid_email_returns_ok_and_creates_token(client, fake_email):
    email = _unique_email()
    try:
        r = client.post("/auth/email/start", json={"email": email, "return_to": "/project/1?resume=feedback"})
        assert r.status_code == 200
        assert r.json() == {"ok": True, "sent": True}
        assert len(fake_email) == 1
        assert fake_email[0]["to"] == [email]

        db = SessionLocal()
        try:
            row = db.query(EmailLoginToken).filter(EmailLoginToken.email == email).first()
            assert row is not None
            assert len(row.token_hash) == 64
            assert row.used_at is None
            assert row.return_to == "/project/1?resume=feedback"
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email)


def test_start_malformed_email_returns_ok_but_no_token(client, fake_email):
    email = "not an email"
    try:
        r = client.post("/auth/email/start", json={"email": email})
        assert r.status_code == 200
        assert r.json() == {"ok": True, "sent": False}
        assert len(fake_email) == 0

        db = SessionLocal()
        try:
            row = db.query(EmailLoginToken).filter(EmailLoginToken.email == email.strip().lower()).first()
            assert row is None
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email.strip().lower())


def test_start_requires_csrf(fake_email):
    init_db()
    c = TestClient(app, follow_redirects=False)
    # No CSRF cookie, no CSRF header.
    r = c.post("/auth/email/start", json={"email": _unique_email()})
    assert r.status_code == 403


@pytest.mark.parametrize("return_to", [
    "https://evil.com", "/\t/evil.com", "/\n/evil.com", "/\r\n/evil.com",
])
def test_start_unsafe_return_to_is_dropped(client, fake_email, return_to):
    email = _unique_email()
    try:
        r = client.post("/auth/email/start", json={"email": email, "return_to": return_to})
        assert r.status_code == 200
        assert r.json() == {"ok": True, "sent": True}

        db = SessionLocal()
        try:
            row = db.query(EmailLoginToken).filter(EmailLoginToken.email == email).first()
            assert row is not None
            assert row.return_to is None
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email)


def test_start_control_character_return_to_is_dropped(client, fake_email):
    """CR/LF and other controls cannot survive into the stored redirect."""
    email = _unique_email()
    try:
        r = client.post(
            "/auth/email/start",
            json={
                "email": email,
                "return_to": "/project/1\r\nLocation: https://evil.com",
            },
        )
        assert r.status_code == 200

        db = SessionLocal()
        try:
            row = db.query(EmailLoginToken).filter(EmailLoginToken.email == email).first()
            assert row is not None
            assert row.return_to is None
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email)


def test_start_anti_enumeration_existing_vs_new(client, fake_email):
    """Two calls â€” one for an email that has a user, one for an email that doesn't â€” return identical responses."""
    init_db()
    existing_email = _unique_email()
    new_email = _unique_email()

    db = SessionLocal()
    try:
        u = User(email=existing_email, username="email_" + uuid.uuid4().hex[:16])
        db.add(u)
        db.commit()
    finally:
        db.close()

    try:
        r1 = client.post("/auth/email/start", json={"email": existing_email})
        r2 = client.post("/auth/email/start", json={"email": new_email})
        assert r1.status_code == r2.status_code == 200
        assert r1.json() == r2.json() == {"ok": True, "sent": True}
    finally:
        _cleanup_tokens_by_email(existing_email)
        _cleanup_tokens_by_email(new_email)
        _cleanup_user_by_email(existing_email)


def test_start_raw_token_never_stored(client, fake_email):
    """Every token_hash in the DB is 64 hex chars, and none of them equal any raw token shape."""
    email = _unique_email()
    try:
        r = client.post("/auth/email/start", json={"email": email})
        assert r.status_code == 200

        db = SessionLocal()
        try:
            row = db.query(EmailLoginToken).filter(EmailLoginToken.email == email).first()
            assert row is not None
            # Hash length is fixed at 64 (sha256 hex digest)
            assert len(row.token_hash) == 64
            # Every char is hex
            int(row.token_hash, 16)
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email)


def test_start_cooldown_blocks_second_request_within_window(client, fake_email):
    email = _unique_email()
    try:
        r1 = client.post("/auth/email/start", json={"email": email})
        assert r1.status_code == 200
        assert len(fake_email) == 1

        r2 = client.post("/auth/email/start", json={"email": email})
        assert r2.status_code == 200
        assert r2.json() == {"ok": True, "sent": False}
        # Second request returned ok but did not send.
        assert len(fake_email) == 1

        db = SessionLocal()
        try:
            count = db.query(EmailLoginToken).filter(EmailLoginToken.email == email).count()
            # Only one token was created
            assert count == 1
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email)


def test_start_cooldown_anti_enumeration_existing_vs_new(client, fake_email):
    """Known and unknown addresses look identical when the cooldown blocks a send."""
    init_db()
    existing_email = _unique_email()
    new_email = _unique_email()

    db = SessionLocal()
    try:
        db.add(User(email=existing_email, username="email_" + uuid.uuid4().hex[:16]))
        db.commit()
    finally:
        db.close()

    try:
        assert client.post("/auth/email/start", json={"email": existing_email}).json() == {
            "ok": True, "sent": True,
        }
        assert client.post("/auth/email/start", json={"email": new_email}).json() == {
            "ok": True, "sent": True,
        }

        reset_rate_limits()
        existing_again = client.post("/auth/email/start", json={"email": existing_email})
        new_again = client.post("/auth/email/start", json={"email": new_email})

        assert existing_again.status_code == new_again.status_code == 200
        assert existing_again.json() == new_again.json() == {"ok": True, "sent": False}
        assert len(fake_email) == 2
    finally:
        _cleanup_tokens_by_email(existing_email)
        _cleanup_tokens_by_email(new_email)
        _cleanup_user_by_email(existing_email)


def test_start_survives_email_send_failure(client, monkeypatch):
    """If the send helper raises, /start still returns ok."""
    email = _unique_email()

    def boom(*args, **kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr("app.auth.send_login_link", boom)
    monkeypatch.setattr(settings, "RESEND_API_KEY", "test_key_not_real")
    monkeypatch.setattr(settings, "EMAIL_FROM", "Critique <login@example.com>")

    try:
        r = client.post("/auth/email/start", json={"email": email})
        assert r.status_code == 200
        assert r.json() == {"ok": True, "sent": False}
    finally:
        _cleanup_tokens_by_email(email)


def test_start_send_failure_clears_cooldown_for_immediate_retry(client, monkeypatch):
    """If send_login_link fails, cooldown is cleared so user can retry immediately (fixes #314)."""
    email = _unique_email()
    call_count = 0

    def fail_first_then_succeed(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("provider timeout")
        return {"id": "resend_123"}

    monkeypatch.setattr("app.auth.send_login_link", fail_first_then_succeed)
    monkeypatch.setattr(settings, "RESEND_API_KEY", "test_key_not_real")
    monkeypatch.setattr(settings, "EMAIL_FROM", "Critique <login@example.com>")

    try:
        # First attempt fails provider send
        r1 = client.post("/auth/email/start", json={"email": email})
        assert r1.status_code == 200
        assert r1.json() == {"ok": True, "sent": False}
        assert call_count == 1

        # Second attempt immediately after MUST call send_login_link again (cooldown cleared)
        r2 = client.post("/auth/email/start", json={"email": email})
        assert r2.status_code == 200
        assert r2.json() == {"ok": True, "sent": True}
        assert call_count == 2

        # Third attempt immediately after SHOULD be blocked by cooldown (successful send initiated cooldown)
        r3 = client.post("/auth/email/start", json={"email": email})
        assert r3.status_code == 200
        assert r3.json() == {"ok": True, "sent": False}
        assert call_count == 2  # Not called because cooldown is now active
    finally:
        _cleanup_tokens_by_email(email)



def test_start_no_token_in_response(client, fake_email):
    email = _unique_email()
    try:
        r = client.post("/auth/email/start", json={"email": email})
        assert r.status_code == 200
        body = r.text
        # The response must not contain a token_urlsafe-ish string
        assert "token" not in body.lower()
        assert len(body) < 100  # "{\"ok\":true}"
    finally:
        _cleanup_tokens_by_email(email)


# ---------------- /auth/email/verify ----------------

def _insert_token(email, minutes_valid=15, return_to=None, used=False):
    raw = "raw_" + uuid.uuid4().hex
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        row = EmailLoginToken(
            email=email,
            token_hash=hashlib.sha256(raw.encode()).hexdigest(),
            created_at=now,
            expires_at=now + timedelta(minutes=minutes_valid),
            used_at=now if used else None,
            requester_ip_hash="0" * 64,
            return_to=return_to,
        )
        db.add(row)
        db.commit()
    finally:
        db.close()
    return raw


def _csrf_from_page(page_response):
    """CSRF value set by a confirmation-page response (jar may hold duplicates)."""
    from http.cookies import SimpleCookie

    cookie = SimpleCookie()
    for header in page_response.headers.get_list("set-cookie"):
        cookie.load(header)
    return cookie[CSRF_COOKIE_NAME].value


def _confirm(client, raw):
    """Open the confirmation page (no consumption), then POST to consume.

    Returns the GET response directly when the link is already invalid
    (redirect), otherwise returns the POST response.
    """
    page = client.get(f"/auth/email/verify?token={raw}")
    if page.status_code != 200:
        return page
    csrf = _csrf_from_page(page)
    # Re-set without Secure/domain restrictions so httpx sends it over the
    # http test transport even when SESSION_COOKIE_SECURE is enabled; the
    # value is identical to the server-issued cookie either way.
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    return client.post(
        "/auth/email/verify",
        data={"token": raw, "csrf_token": csrf},
        follow_redirects=False,
    )


def test_verify_valid_token_creates_user_and_session(client):
    email = _unique_email()
    raw = _insert_token(email)
    try:
        r = _confirm(client, raw)
        assert r.status_code in (302, 303, 307)
        # Session cookie set
        assert any(c.startswith("critique_session") or "critique_session" in c for c in r.headers.get_list("set-cookie"))
        # CSRF cookie set
        set_cookie = "; ".join(r.headers.get_list("set-cookie"))
        assert "critique_session" in set_cookie
        assert "critique_csrf" in set_cookie

        # User exists with synthetic username
        db = SessionLocal()
        try:
            u = db.query(User).filter(User.email == email).first()
            assert u is not None
            assert u.username.startswith("email_")
            assert len(u.username) == 22  # "email_" (6) + 16 hex
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email)
        _cleanup_user_by_email(email)


def test_verify_token_is_single_use(client):
    email = _unique_email()
    raw = _insert_token(email)
    try:
        r1 = _confirm(client, raw)
        assert r1.status_code in (302, 303, 307)

        r2 = client.get(f"/auth/email/verify?token={raw}")
        # Second use redirects to the error path, not the resume path
        assert r2.status_code in (302, 303, 307)
        assert "error=email_link" in r2.headers["location"]
    finally:
        _cleanup_tokens_by_email(email)
        _cleanup_user_by_email(email)


def test_verify_expired_token_rejected(client):
    email = _unique_email()
    raw = _insert_token(email, minutes_valid=-5)  # expired 5 minutes ago
    try:
        r = client.get(f"/auth/email/verify?token={raw}")
        assert r.status_code in (302, 303, 307)
        assert "error=email_link" in r.headers["location"]

        db = SessionLocal()
        try:
            u = db.query(User).filter(User.email == email).first()
            assert u is None
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email)


@pytest.mark.parametrize("verify_path", [
    "/auth/email/verify",
    "/auth/email/verify?token=",
    "/auth/email/verify?token=this_is_not_a_valid_token",
])
def test_verify_missing_empty_or_invalid_token_redirects(client, verify_path):
    """Missing or empty token returns the designed friendly redirect instead of 422 JSON."""
    r = client.get(verify_path)
    assert r.status_code in (302, 303, 307)
    assert "error=email_link" in r.headers["location"]


def test_verify_invalid_token_rejected(client):
    r = client.get("/auth/email/verify?token=this_is_not_a_valid_token")
    assert r.status_code in (302, 303, 307)
    assert "error=email_link" in r.headers["location"]


def test_verify_same_email_returns_same_user(client):
    email = _unique_email()
    raw1 = _insert_token(email)
    try:
        r1 = _confirm(client, raw1)
        assert r1.status_code in (302, 303, 307)

        db = SessionLocal()
        try:
            u1 = db.query(User).filter(User.email == email).first()
            assert u1 is not None
            uid = u1.id
        finally:
            db.close()

        # Second verification with a different raw token for the same email
        raw2 = _insert_token(email)
        c2 = TestClient(app, follow_redirects=False)
        r2 = _confirm(c2, raw2)
        assert r2.status_code in (302, 303, 307)

        db = SessionLocal()
        try:
            u2 = db.query(User).filter(User.email == email).first()
            assert u2 is not None
            assert u2.id == uid  # same user
            # Only one user with this email
            count = db.query(User).filter(User.email == email).count()
            assert count == 1
        finally:
            db.close()
    finally:
        _cleanup_tokens_by_email(email)
        _cleanup_user_by_email(email)


def test_verify_respects_safe_return_to(client):
    email = _unique_email()
    raw = _insert_token(email, return_to="/project/42?resume=feedback")
    try:
        r = _confirm(client, raw)
        assert r.status_code in (302, 303, 307)
        assert r.headers["location"] == "/project/42?resume=feedback"
    finally:
        _cleanup_tokens_by_email(email)
        _cleanup_user_by_email(email)


@pytest.mark.parametrize("return_to", [
    "https://evil.com", "/\t/evil.com", "/\n/evil.com", "/\r\n/evil.com",
])
def test_verify_drops_unsafe_return_to_at_insert(client, return_to):
    """If the stored return_to is somehow unsafe, verify falls back to '/'."""
    email = _unique_email()
    raw = _insert_token(email, return_to=return_to)
    try:
        r = _confirm(client, raw)
        assert r.status_code in (302, 303, 307)
        assert r.headers["location"] == "/"
    finally:
        _cleanup_tokens_by_email(email)
        _cleanup_user_by_email(email)


def test_email_signup_username_is_keyed_not_unsalted_oracle(client):
    """Email signups derive usernames using a keyed HMAC to prevent public /api/stats existence checks (fixes #199)."""
    import hashlib
    email = _unique_email()
    raw = _insert_token(email)
    try:
        r = _confirm(client, raw)
        assert r.status_code in (302, 303, 307)

        # Attacker computes unsalted digest per issue description
        unsalted_oracle = "email_" + hashlib.sha256(email.encode("utf-8")).hexdigest()[:16]

        db = SessionLocal()
        try:
            u = db.query(User).filter(User.email == email).first()
            assert u is not None
            assert u.username != unsalted_oracle
            assert u.username.startswith("email_")
            assert len(u.username) == 22
        finally:
            db.close()

        # Check /api/stats does not leak unsalted_oracle
        r_stats = client.get("/api/stats")
        assert r_stats.status_code == 200
        assert unsalted_oracle not in r_stats.text
    finally:
        _cleanup_tokens_by_email(email)
        _cleanup_user_by_email(email)


@pytest.mark.parametrize("secure", [False, True])
def test_email_verify_session_cookie_attributes(client, monkeypatch, secure):
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", secure)
    email = _unique_email()
    raw = _insert_token(email)
    try:
        r = _confirm(client, raw)
        assert r.status_code in (302, 303, 307)
        cookie = SimpleCookie()
        for header in r.headers.get_list("set-cookie"):
            cookie.load(header)
        assert auth_module.SESSION_COOKIE_NAME in cookie
        session_cookie = cookie[auth_module.SESSION_COOKIE_NAME]
        assert session_cookie["httponly"]
        assert session_cookie["samesite"] == "lax"
        assert bool(session_cookie["secure"]) is secure
        assert session_cookie["path"] == "/"
    finally:
        _cleanup_tokens_by_email(email)
        _cleanup_user_by_email(email)


def test_verify_failure_before_commit_preserves_token(client, monkeypatch):
    """If an error occurs before the atomic commit finishes, the token is not consumed."""
    email = _unique_email()
    raw = _insert_token(email)
    try:
        def fail_session(*args, **kwargs):
            raise RuntimeError("Simulated failure before session establishment")

        monkeypatch.setattr("app.auth.create_session_token", fail_session)
        with pytest.raises(RuntimeError, match="Simulated failure"):
            _confirm(client, raw)

        # Invariant: token's used_at was rolled back and is STILL NULL
        db = SessionLocal()
        try:
            tok = db.query(EmailLoginToken).filter(EmailLoginToken.email == email).first()
            assert tok is not None
            assert tok.used_at is None
        finally:
            db.close()

        # Retrying with the same token now succeeds cleanly
        monkeypatch.undo()
        r = _confirm(client, raw)
        assert r.status_code in (302, 303, 307)
        set_cookie = "; ".join(r.headers.get_list("set-cookie"))
        assert "critique_session" in set_cookie
    finally:
        _cleanup_tokens_by_email(email)
        _cleanup_user_by_email(email)
def test_send_login_link_handles_resend_exception(monkeypatch):
    """When the underlying provider raises an exception, send_login_link returns False."""
    from app.email import send_login_link

    class FailingEmails:
        @staticmethod
        def send(payload):
            raise RuntimeError("Simulated Resend API connection timeout")

    monkeypatch.setattr("app.email._build_client", lambda: FailingEmails)
    monkeypatch.setattr(settings, "RESEND_API_KEY", "dummy_key")
    monkeypatch.setattr(settings, "EMAIL_FROM", "Critique <login@example.com>")

    success = send_login_link("user@example.com", "dummy_token_abc123")
    assert success is False


def test_send_login_link_missing_api_key_returns_false(monkeypatch):
    """When RESEND_API_KEY is not configured, send_login_link returns False without raising."""
    from app.email import send_login_link

    monkeypatch.setattr(settings, "RESEND_API_KEY", "")
    monkeypatch.setattr(settings, "EMAIL_FROM", "Critique <login@example.com>")

    success = send_login_link("user@example.com", "dummy_token_abc123")
    assert success is False


def test_send_login_link_missing_email_from_returns_false(monkeypatch):
    """When EMAIL_FROM is not configured, send_login_link returns False without raising."""
    from app.email import send_login_link

    monkeypatch.setattr(settings, "RESEND_API_KEY", "dummy_key")
    monkeypatch.setattr(settings, "EMAIL_FROM", "")

    success = send_login_link("user@example.com", "dummy_token_abc123")
    assert success is False
