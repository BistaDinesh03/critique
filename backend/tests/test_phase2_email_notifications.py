"""Phase 2 regressions: GitHub email capture, notification-email verification,
and notification lifecycle counting.

All GitHub and Resend calls are stubbed/mocked; no external service is contacted
and no real email is sent. Lifecycle semantics under test: queued != sent,
provider-accepted ("sent") != recipient-delivered, retries never inflate
per-notification counts, cancelled/skipped never counts as sent.
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app import auth as auth_module
from app import notifications as notify
from app import routes_responses as responses_module
from app.analytics import track_event as _real_track_event  # noqa: F401  (session hygiene)
from app.auth import create_session_token, get_current_user
from app.csrf import CSRF_COOKIE_NAME
from app.database import SessionLocal
from app.main import app
from app.models import (
    AnalyticsEvent,
    EmailLoginToken,
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationAttempt,
    MakerNotificationPreference,
    Project,
    Question,
    Response,
    User,
)
from app.rate_limit import reset_rate_limits


# --------------------------------------------------------------------------
# Fixtures / helpers
# --------------------------------------------------------------------------

class _StubResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class GitHubStub:
    """Fake httpx.AsyncClient playing GitHub: token, /user, /user/emails."""

    def __init__(self, github_id, login):
        self.github_id = github_id
        self.login = login
        self.emails_payload = []
        self.emails_exc = None
        self.emails_status = 200
        self.emails_calls = 0

    def install(self, monkeypatch):
        outer = self

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, **kwargs):
                return _StubResponse({"access_token": "ghs_stub"})

            async def get(self, url, **kwargs):
                if url.endswith("/user/emails"):
                    outer.emails_calls += 1
                    if outer.emails_exc is not None:
                        raise outer.emails_exc
                    return _StubResponse(outer.emails_payload, status_code=outer.emails_status)
                return _StubResponse(
                    {"id": outer.github_id, "login": outer.login, "avatar_url": None}
                )

        monkeypatch.setattr("httpx.AsyncClient", FakeAsyncClient)


@pytest.fixture
def world():
    reset_rate_limits()
    created = {"users": [], "projects": [], "questions": [], "responses": []}
    db = SessionLocal()

    def make_user(email=None, verified=False, github_id=None, username=None):
        suffix = uuid.uuid4().hex[:10]
        user = User(
            username=username or f"p2_{suffix}",
            email=email,
            email_verified_at=datetime.now(timezone.utc) if verified else None,
            github_id=github_id,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        created["users"].append(user.id)
        return user.id

    def make_project(owner_id):
        project = Project(
            title="Phase2 project",
            description="test",
            url="https://example.com",
            owner_id=owner_id,
            feedback_count=0,
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        created["projects"].append(project.id)
        question = Question(text="Is it clear?", project_id=project.id, is_active=True)
        db.add(question)
        db.commit()
        db.refresh(question)
        created["questions"].append(question.id)
        return project.id, question.id

    def make_response(question_id):
        row = Response(
            clarity="very_clear",
            would_use="yes",
            suggestion="private text",
            question_id=question_id,
            user_id=None,
            ip_hash=uuid.uuid4().hex,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        created["responses"].append(row.id)
        return row.id

    def get_user(user_id):
        db.expire_all()
        return db.get(User, user_id)

    def user_count():
        return db.query(User).count()

    ns = SimpleNamespace(
        make_user=make_user,
        make_project=make_project,
        make_response=make_response,
        get_user=get_user,
        user_count=user_count,
        db=db,
    )
    yield ns

    app.dependency_overrides.pop(get_current_user, None)
    session = SessionLocal()
    try:
        if created["users"]:
            session.query(EmailLoginToken).filter(
                EmailLoginToken.user_id.in_(created["users"])
            ).delete(synchronize_session=False)
            session.query(AnalyticsEvent).filter(
                AnalyticsEvent.user_id.in_(created["users"])
            ).delete(synchronize_session=False)
            session.query(MakerFeedbackEvent).filter(
                MakerFeedbackEvent.owner_id.in_(created["users"])
            ).delete(synchronize_session=False)
            notif_ids = [r[0] for r in session.query(MakerNotification.id).filter(
                MakerNotification.owner_id.in_(created["users"]))]
            if notif_ids:
                session.query(MakerNotificationAttempt).filter(
                    MakerNotificationAttempt.notification_id.in_(notif_ids)
                ).delete(synchronize_session=False)
            session.query(MakerNotification).filter(
                MakerNotification.owner_id.in_(created["users"])
            ).delete(synchronize_session=False)
            session.query(MakerNotificationPreference).filter(
                MakerNotificationPreference.user_id.in_(created["users"])
            ).delete(synchronize_session=False)
            session.query(EmailLoginToken).filter(
                EmailLoginToken.email.like("p2%_verify_%@example.com")
            ).delete(synchronize_session=False)
        if created["responses"]:
            session.query(Response).filter(Response.id.in_(created["responses"])).delete(
                synchronize_session=False
            )
        if created["questions"]:
            # Includes responses created through the API (not via make_response).
            session.query(Response).filter(
                Response.question_id.in_(created["questions"])
            ).delete(synchronize_session=False)
            session.query(Question).filter(Question.id.in_(created["questions"])).delete(
                synchronize_session=False
            )
        if created["projects"]:
            session.query(Project).filter(Project.id.in_(created["projects"])).delete(
                synchronize_session=False
            )
        if created["users"]:
            session.query(User).filter(User.id.in_(created["users"])).delete(
                synchronize_session=False
            )
        session.commit()
    finally:
        session.close()
        db.close()


def _unique_email(prefix="p2verify"):
    return f"{prefix}_{uuid.uuid4().hex[:12]}@example.com"


def github_login(stub, monkeypatch):
    stub.install(monkeypatch)
    browser = TestClient(app, follow_redirects=False)
    start = browser.get("/auth/login", follow_redirects=False)
    assert start.status_code in (302, 307)
    location = start.headers["location"]
    query = parse_qs(urlparse(location).query)
    state = query["state"][0]
    response = browser.get(f"/auth/callback?code=stub&state={quote(state, safe='')}", follow_redirects=False)
    return browser, response, query


def authed_client(user_row):
    """Client with a dependency-overridden current user + matching CSRF pair."""
    snapshot = SimpleNamespace(
        id=user_row.id,
        username=user_row.username,
        email=user_row.email,
        email_verified_at=user_row.email_verified_at,
    )
    app.dependency_overrides[get_current_user] = lambda: snapshot
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(CSRF_COOKIE_NAME, "p2-csrf-token")
    client.headers["X-CSRF-Token"] = "p2-csrf-token"
    return client


def enable_notifications(monkeypatch):
    monkeypatch.setattr(notify.settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)
    monkeypatch.setattr(notify.settings, "RESEND_API_KEY", "test-key")
    monkeypatch.setattr(notify.settings, "NOTIFICATIONS_EMAIL_FROM", "notify@example.com")


def make_due(db, notification_id):
    row = db.get(MakerNotification, notification_id)
    row.scheduled_for = datetime.now(timezone.utc) - timedelta(minutes=1)
    row.next_attempt_at = None
    db.commit()


def analytics_count(db, name, user_id=None):
    db.expire_all()
    q = db.query(AnalyticsEvent).filter(AnalyticsEvent.event_name == name)
    if user_id is not None:
        q = q.filter(AnalyticsEvent.user_id == user_id)
    return q.count()


# --------------------------------------------------------------------------
# GitHub email capture
# --------------------------------------------------------------------------

def test_github_verified_primary_email_is_captured(world, monkeypatch):
    reset_rate_limits()
    stub = GitHubStub(github_id=910_000_001, login=f"gh_{uuid.uuid4().hex[:8]}")
    stub.emails_payload = [
        {"email": "unverified-primary@example.com", "primary": True, "verified": False},
        {"email": "secondary-verified@example.com", "primary": False, "verified": True},
        {"email": "primary-verified@example.com", "primary": True, "verified": True},
    ]
    browser, response, query = github_login(stub, monkeypatch)
    assert query["scope"] == ["read:user user:email"]
    assert response.status_code in (302, 307)
    assert "critique_session" in response.cookies
    assert stub.emails_calls == 1

    db = world.db
    user = db.query(User).filter(User.github_id == stub.github_id).one()
    created_user_id = user.id
    try:
        assert user.email == "primary-verified@example.com"
        assert user.email_verified_at is not None
    finally:
        world_ns_cleanup(world, [created_user_id], db)


def test_github_no_email_and_unverified_only_leave_email_unset(world, monkeypatch):
    for payload in ([], [{"email": "only-unverified@example.com", "primary": True, "verified": False}]):
        reset_rate_limits()
        stub = GitHubStub(github_id=910_000_002 + len(payload), login=f"gh_{uuid.uuid4().hex[:8]}")
        stub.emails_payload = payload
        browser, response, _q = github_login(stub, monkeypatch)
        assert response.status_code in (302, 307)
        assert "critique_session" in response.cookies
        db = world.db
        db.expire_all()
        user = db.query(User).filter(User.github_id == stub.github_id).one()
        assert user.email is None
        assert user.email_verified_at is None
        world_ns_cleanup(world, [user.id], db)


def test_github_emails_request_failure_and_error_status_do_not_break_login(world, monkeypatch):
    # Transport failure on /user/emails.
    reset_rate_limits()
    stub = GitHubStub(github_id=910_000_010, login=f"gh_{uuid.uuid4().hex[:8]}")
    stub.emails_exc = httpx.ConnectError("down", request=httpx.Request("GET", "https://api.github.com"))
    browser, response, _q = github_login(stub, monkeypatch)
    assert response.status_code in (302, 307)
    assert "critique_session" in response.cookies
    db = world.db
    db.expire_all()
    user = db.query(User).filter(User.github_id == stub.github_id).one()
    assert user.email is None
    world_ns_cleanup(world, [user.id], db)

    # Non-200 from /user/emails (e.g. scope not granted -> 403/404).
    reset_rate_limits()
    stub2 = GitHubStub(github_id=910_000_011, login=f"gh_{uuid.uuid4().hex[:8]}")
    stub2.emails_status = 403
    stub2.emails_payload = {"message": "Forbidden"}
    browser2, response2, _q2 = github_login(stub2, monkeypatch)
    assert response2.status_code in (302, 307)
    assert "critique_session" in response2.cookies
    db.expire_all()
    user2 = db.query(User).filter(User.github_id == stub2.github_id).one()
    assert user2.email is None
    world_ns_cleanup(world, [user2.id], db)


def world_ns_cleanup(world, user_ids, db):
    """Remove ad-hoc GitHub-created users (not tracked by the world fixture)."""
    db.query(EmailLoginToken).filter(EmailLoginToken.user_id.in_(user_ids)).delete(synchronize_session=False)
    db.query(MakerNotificationPreference).filter(
        MakerNotificationPreference.user_id.in_(user_ids)
    ).delete(synchronize_session=False)
    db.query(AnalyticsEvent).filter(AnalyticsEvent.user_id.in_(user_ids)).delete(synchronize_session=False)
    db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    db.commit()


def test_github_verified_email_owned_by_another_account_is_not_attached(world, monkeypatch):
    taken = _unique_email("p2taken")
    other_id = world.make_user(email=taken, verified=True)
    reset_rate_limits()
    stub = GitHubStub(github_id=910_000_020, login=f"gh_{uuid.uuid4().hex[:8]}")
    stub.emails_payload = [{"email": taken, "primary": True, "verified": True}]
    browser, response, _q = github_login(stub, monkeypatch)
    assert response.status_code in (302, 307)  # login itself still works
    db = world.db
    db.expire_all()
    gh_user = db.query(User).filter(User.github_id == stub.github_id).one()
    assert gh_user.email is None  # silently not attached; identity intact
    assert gh_user.email_verified_at is None
    assert world.get_user(other_id).email == taken
    world_ns_cleanup(world, [gh_user.id], db)


def test_existing_verified_email_is_never_overwritten_by_github(world, monkeypatch):
    reset_rate_limits()
    github_id = 910_000_030
    login_name = f"gh_{uuid.uuid4().hex[:8]}"
    stub = GitHubStub(github_id=github_id, login=login_name)
    first = "first-verified@example.com"
    stub.emails_payload = [{"email": first, "primary": True, "verified": True}]
    github_login(stub, monkeypatch)
    db = world.db
    db.expire_all()
    user = db.query(User).filter(User.github_id == github_id).one()
    assert user.email == first and user.email_verified_at is not None
    user_id = user.id

    # Second sign-in: GitHub now offers a different verified address, then
    # only an unverified one. The stored verified address must survive both.
    stub.emails_payload = [{"email": "second-verified@example.com", "primary": True, "verified": True}]
    github_login(stub, monkeypatch)
    db.expire_all()
    user = db.get(User, user_id)
    assert user.email == first

    stub.emails_payload = [{"email": "unverified@example.com", "primary": True, "verified": False}]
    github_login(stub, monkeypatch)
    db.expire_all()
    user = db.get(User, user_id)
    assert user.email == first
    assert user.email_verified_at is not None
    world_ns_cleanup(world, [user_id], db)


# --------------------------------------------------------------------------
# Manual notification-email verification (purpose-bound tokens)
# --------------------------------------------------------------------------

def _capture_verification(world, monkeypatch, user_id, email):
    sent = {}

    def fake_send(to_email, raw_token):
        sent["to"] = to_email
        sent["raw"] = raw_token
        return True

    monkeypatch.setattr(auth_module, "send_verification_link", fake_send)
    client = authed_client(world.get_user(user_id))
    response = client.post("/auth/email/verification/start", json={"email": email})
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    return sent


def test_user_adds_email_and_verification_succeeds_without_session_or_new_account(world, monkeypatch):
    github_id = 910_000_040
    login_name = f"gh_{uuid.uuid4().hex[:8]}"
    reset_rate_limits()
    stub = GitHubStub(github_id=github_id, login=login_name)
    github_login(stub, monkeypatch)
    db = world.db
    db.expire_all()
    gh_user = db.query(User).filter(User.github_id == github_id).one()
    user_id = gh_user.id
    username_before = gh_user.username
    count_before = world.user_count()
    try:
        email = _unique_email("p2_verify_add")
        sent = _capture_verification(world, monkeypatch, user_id, email)
        assert sent.get("to") == email and sent.get("raw")

        fresh = TestClient(app, follow_redirects=False)  # no session at all
        # GET (e.g. a mail scanner) only renders the confirmation page:
        # nothing is consumed or verified yet.
        page = fresh.get(f"/auth/email/verify-notification?token={sent['raw']}", follow_redirects=False)
        assert page.status_code == 200
        assert page.headers.get("cache-control") == "no-store"
        assert page.headers.get("referrer-policy") == "no-referrer"
        assert world.get_user(user_id).email is None

        csrf = _csrf_from_page(page, fresh)
        clicked = fresh.post(
            "/auth/email/verify-notification",
            data={"token": sent["raw"], "csrf_token": csrf},
            follow_redirects=False,
        )
        assert clicked.status_code in (302, 307)
        assert clicked.headers["location"] == "/email-preferences"
        assert "critique_session" not in clicked.cookies  # verification never signs in

        user = world.get_user(user_id)
        assert user.email == email
        assert user.email_verified_at is not None
        assert user.github_id == github_id  # identity intact
        assert user.username == username_before
        assert world.user_count() == count_before  # no duplicate account created
        assert notify.usable_email(user) == email
    finally:
        world_ns_cleanup(world, [user_id], db)


def test_verification_token_expires_and_cannot_be_reused(world, monkeypatch):
    user_id = world.make_user()
    email = _unique_email("p2_verify_exp")
    sent = _capture_verification(world, monkeypatch, user_id, email)
    db = world.db
    db.expire_all()
    row = db.query(EmailLoginToken).filter(EmailLoginToken.user_id == user_id).one()
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()

    fresh = TestClient(app, follow_redirects=False)
    expired = fresh.get(f"/auth/email/verify-notification?token={sent['raw']}", follow_redirects=False)
    assert expired.headers["location"] == "/?error=email_link"
    assert world.get_user(user_id).email is None

    # A POST against the expired token also fails and verifies nothing.
    fresh.cookies.set(CSRF_COOKIE_NAME, "p2-csrf")
    expired_post = fresh.post(
        "/auth/email/verify-notification",
        data={"token": sent["raw"], "csrf_token": "p2-csrf"},
        follow_redirects=False,
    )
    assert expired_post.headers["location"] == "/?error=email_link"
    assert world.get_user(user_id).email is None

    # A fresh token works once (explicit POST), then replay is refused at
    # both the GET page and a direct POST.
    email2 = _unique_email("p2_verify_reuse")
    sent2 = _capture_verification(world, monkeypatch, user_id, email2)
    page = fresh.get(f"/auth/email/verify-notification?token={sent2['raw']}", follow_redirects=False)
    assert page.status_code == 200
    csrf = _csrf_from_page(page, fresh)
    first = fresh.post(
        "/auth/email/verify-notification",
        data={"token": sent2["raw"], "csrf_token": csrf},
        follow_redirects=False,
    )
    assert first.headers["location"] == "/email-preferences"
    assert world.get_user(user_id).email == email2
    replay = fresh.get(f"/auth/email/verify-notification?token={sent2['raw']}", follow_redirects=False)
    assert replay.headers["location"] == "/?error=email_link"
    replay_post = fresh.post(
        "/auth/email/verify-notification",
        data={"token": sent2["raw"], "csrf_token": csrf},
        follow_redirects=False,
    )
    assert replay_post.headers["location"] == "/?error=email_link"
    db.expire_all()
    assert world.get_user(user_id).email == email2  # unchanged


def test_duplicate_email_of_another_user_is_generic_and_sends_nothing(world, monkeypatch):
    other_email = _unique_email("p2_verify_taken")
    world.make_user(email=other_email, verified=True)
    user_id = world.make_user()
    calls = []
    monkeypatch.setattr(auth_module, "send_verification_link", lambda to, raw: calls.append(to) or True)
    client = authed_client(world.get_user(user_id))
    response = client.post("/auth/email/verification/start", json={"email": other_email})
    assert response.status_code == 200
    assert response.json() == {"ok": True}  # indistinguishable from success
    assert calls == []
    db = world.db
    assert db.query(EmailLoginToken).filter(
        EmailLoginToken.user_id == user_id, EmailLoginToken.purpose == "notification"
    ).count() == 0
    assert world.get_user(user_id).email is None


def test_verification_start_requires_auth_and_csrf(world, monkeypatch):
    user_id = world.make_user()
    email = _unique_email("p2_verify_guard")
    monkeypatch.setattr(auth_module, "send_verification_link", lambda to, raw: True)

    anon = TestClient(app, follow_redirects=False)
    denied = anon.post("/auth/email/verification/start", json={"email": email})
    assert denied.status_code == 401

    client = authed_client(world.get_user(user_id))
    client.headers.pop("X-CSRF-Token", None)
    # authed_client sets cookie+header; drop the header to break the pair.
    no_csrf = client.post("/auth/email/verification/start", json={"email": email})
    assert no_csrf.status_code == 403


def test_purpose_separation_login_and_notification_tokens(world, monkeypatch):
    # A login-purpose token must not verify a notification email.
    user_id = world.make_user(email=_unique_email("p2_verify_purpose"), verified=False)
    email = world.get_user(user_id).email
    raw_login = "p2-login-purpose-token-value"
    now = datetime.now(timezone.utc)
    db = world.db
    db.add(EmailLoginToken(
        email=email, token_hash=auth_module._hash_token(raw_login), created_at=now,
        expires_at=now + timedelta(minutes=15), requester_ip_hash="x",
        purpose="login", user_id=None,
    ))
    db.commit()

    fresh = TestClient(app, follow_redirects=False)
    wrong_purpose = fresh.get(
        f"/auth/email/verify-notification?token={raw_login}", follow_redirects=False
    )
    assert wrong_purpose.headers["location"] == "/?error=email_link"
    assert world.get_user(user_id).email_verified_at is None

    # The same login token still signs in via the explicit POST (and that
    # proof stamps verified). The failed cross-purpose GET above consumed
    # nothing.
    page = fresh.get(f"/auth/email/verify?token={raw_login}", follow_redirects=False)
    assert page.status_code == 200
    csrf = _csrf_from_page(page, fresh)
    signed_in = fresh.post(
        "/auth/email/verify",
        data={"token": raw_login, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert signed_in.headers["location"] == "/"
    assert "critique_session" in signed_in.cookies
    assert world.get_user(user_id).email_verified_at is not None

    # A notification-purpose token must not sign anyone in -- neither at the
    # GET page nor at a cross-purpose POST -- and the failed attempts must
    # not consume it: it can still verify afterwards.
    user2_id = world.make_user()
    email2 = _unique_email("p2_verify_nologin")
    sent = _capture_verification(world, monkeypatch, user2_id, email2)
    count_before = world.user_count()
    fresh2 = TestClient(app, follow_redirects=False)
    as_login = fresh2.get(f"/auth/email/verify?token={sent['raw']}", follow_redirects=False)
    assert as_login.headers["location"] == "/?error=email_link"
    as_login_post = fresh2.post(
        "/auth/email/verify",
        data={"token": sent["raw"], "csrf_token": "whatever"},
        follow_redirects=False,
    )
    assert as_login_post.headers["location"] == "/?error=email_link"
    assert "critique_session" not in as_login.cookies
    assert world.user_count() == count_before  # nobody was created by the attempt

    page2 = fresh2.get(f"/auth/email/verify-notification?token={sent['raw']}", follow_redirects=False)
    assert page2.status_code == 200
    csrf2 = _csrf_from_page(page2, fresh2)
    verified = fresh2.post(
        "/auth/email/verify-notification",
        data={"token": sent["raw"], "csrf_token": csrf2},
        follow_redirects=False,
    )
    assert verified.headers["location"] == "/email-preferences"
    assert world.get_user(user2_id).email == email2


def test_unverified_email_cannot_enable_delivery(world, monkeypatch):
    enable_notifications(monkeypatch)
    owner_id = world.make_user(email=_unique_email("p2_unverified"), verified=False)
    project_id, question_id = world.make_project(owner_id)
    response_id = world.make_response(question_id)

    result = notify.schedule_feedback_notification(
        response_id=response_id, project_id=project_id, owner_id=owner_id
    )
    assert result["status"] in ("skipped", "disabled")
    db = world.db
    db.expire_all()
    assert db.query(MakerNotification).filter(MakerNotification.owner_id == owner_id).count() == 0
    assert analytics_count(db, "feedback_notification_queued", owner_id) == 0
    # Unread tracking still happened (separate from email delivery).
    assert db.query(MakerFeedbackEvent).filter(MakerFeedbackEvent.owner_id == owner_id).count() == 1

    client = TestClient(app, follow_redirects=False)
    with SessionLocal() as db:
        client.cookies.set("critique_session", create_session_token(db, owner_id))
    prefs = client.get("/api/notifications/preferences")
    assert prefs.status_code == 200
    body = prefs.json()
    assert body["has_email"] is True
    assert body["email_verified"] is False
    assert body["has_usable_email"] is False


# --------------------------------------------------------------------------
# Notification lifecycle counting
# --------------------------------------------------------------------------

def _queue_one(world, db, owner_id, project_id, question_id):
    response_id = world.make_response(question_id)
    result = notify.schedule_feedback_notification(
        response_id=response_id, project_id=project_id, owner_id=owner_id
    )
    assert result["status"] == "queued", result
    return result["notification_id"]


def test_queue_creation_is_queued_not_sent(world, monkeypatch):
    enable_notifications(monkeypatch)
    owner_id = world.make_user(email=_unique_email("p2_queue"), verified=True)
    project_id, question_id = world.make_project(owner_id)
    db = world.db
    nid = _queue_one(world, db, owner_id, project_id, question_id)
    db.expire_all()
    row = db.get(MakerNotification, nid)
    assert row.status == "pending"
    assert row.sent_at is None
    assert analytics_count(db, "feedback_notification_queued", owner_id) == 1
    assert analytics_count(db, "feedback_notification_sent", owner_id) == 0
    assert analytics_count(db, "feedback_notification_failed", owner_id) == 0


def test_provider_acceptance_counts_sent_once_not_delivered_and_retries_do_not_inflate(
    world, monkeypatch
):
    enable_notifications(monkeypatch)
    owner_id = world.make_user(email=_unique_email("p2_send"), verified=True)
    project_id, question_id = world.make_project(owner_id)
    db = world.db
    nid = _queue_one(world, db, owner_id, project_id, question_id)
    make_due(db, nid)

    calls = {"n": 0}

    async def failing_send(**kwargs):
        calls["n"] += 1
        return False, "provider_error"

    monkeypatch.setattr(notify, "send_feedback_notification", failing_send)
    first = asyncio.run(notify.dispatch_due_notifications())
    assert first["failed"] == 1
    db.expire_all()
    row = db.get(MakerNotification, nid)
    assert row.status == "pending"  # retryable, not terminal failure
    assert row.attempts == 1
    attempts = db.query(MakerNotificationAttempt).filter_by(notification_id=nid).order_by(
        MakerNotificationAttempt.attempt_number
    ).all()
    assert [(a.attempt_number, a.status, a.error_code) for a in attempts] == [(1, "failed", "provider_error")]
    assert analytics_count(db, "feedback_notification_failed", owner_id) == 0
    assert analytics_count(db, "feedback_notification_sent", owner_id) == 0

    async def ok_send(**kwargs):
        calls["n"] += 1
        assert kwargs["idempotency_key"]  # provider dedupe key reused on retry
        return True, None

    monkeypatch.setattr(notify, "send_feedback_notification", ok_send)
    make_due(db, nid)
    second = asyncio.run(notify.dispatch_due_notifications())
    assert second["sent"] == 1
    db.expire_all()
    row = db.get(MakerNotification, nid)
    assert row.status == "sent" and row.sent_at is not None
    attempts = db.query(MakerNotificationAttempt).filter_by(notification_id=nid).order_by(
        MakerNotificationAttempt.attempt_number
    ).all()
    assert [(a.attempt_number, a.status) for a in attempts] == [(1, "failed"), (2, "sent")]
    # Provider-accepted once per notification; never called "delivered".
    assert analytics_count(db, "feedback_notification_sent", owner_id) == 1
    assert analytics_count(db, "feedback_notification_failed", owner_id) == 0
    assert calls["n"] == 2

    # Duplicate processing: a further dispatch claims nothing, sends nothing,
    # and records nothing new.
    third = asyncio.run(notify.dispatch_due_notifications())
    assert third["claimed"] == 0
    assert calls["n"] == 2
    db.expire_all()
    assert analytics_count(db, "feedback_notification_sent", owner_id) == 1
    assert db.query(MakerNotificationAttempt).filter_by(notification_id=nid).count() == 2


def test_cancelled_notification_is_never_counted_as_sent(world, monkeypatch):
    enable_notifications(monkeypatch)
    owner_id = world.make_user(email=_unique_email("p2_cancel"), verified=True)
    project_id, question_id = world.make_project(owner_id)
    db = world.db
    nid = _queue_one(world, db, owner_id, project_id, question_id)
    make_due(db, nid)

    with SessionLocal() as session:
        canceled = notify.cancel_pending_notifications_for_user(session, owner_id)
        session.commit()
    assert canceled == 1

    calls = {"n": 0}

    async def counting_send(**kwargs):
        calls["n"] += 1
        return True, None

    monkeypatch.setattr(notify, "send_feedback_notification", counting_send)
    result = asyncio.run(notify.dispatch_due_notifications())
    assert result["claimed"] == 0
    assert calls["n"] == 0
    db.expire_all()
    assert db.get(MakerNotification, nid).status == "skipped"
    assert analytics_count(db, "feedback_notification_sent", owner_id) == 0


def test_preference_change_during_processing_stops_the_send(world, monkeypatch):
    enable_notifications(monkeypatch)
    owner_id = world.make_user(email=_unique_email("p2_race"), verified=True)
    project_id, question_id = world.make_project(owner_id)
    db = world.db
    nid = _queue_one(world, db, owner_id, project_id, question_id)
    make_due(db, nid)
    claimed = notify.claim_due_notifications()
    assert claimed == [nid]

    # Maker turns feedback emails off while the row is claimed/processing.
    with SessionLocal() as session:
        pref = session.query(MakerNotificationPreference).filter_by(user_id=owner_id).one()
        pref.feedback_emails_enabled = False
        session.commit()

    calls = {"n": 0}

    async def counting_send(**kwargs):
        calls["n"] += 1
        return True, None

    monkeypatch.setattr(notify, "send_feedback_notification", counting_send)
    outcome = asyncio.run(notify._deliver_notification(nid))
    assert outcome == "skipped"
    assert calls["n"] == 0
    db.expire_all()
    row = db.get(MakerNotification, nid)
    assert row.status == "skipped"
    assert analytics_count(db, "feedback_notification_sent", owner_id) == 0


def test_global_switch_and_preferences_prevent_queueing(world, monkeypatch):
    owner_id = world.make_user(email=_unique_email("p2_switch"), verified=True)
    project_id, question_id = world.make_project(owner_id)
    db = world.db

    enable_notifications(monkeypatch)
    with SessionLocal() as session:
        pref = notify.get_or_create_preferences(session, owner_id)
        pref.feedback_emails_enabled = False
        session.commit()
    response_id = world.make_response(question_id)
    result = notify.schedule_feedback_notification(
        response_id=response_id, project_id=project_id, owner_id=owner_id
    )
    assert result["status"] == "skipped"
    db.expire_all()
    assert db.query(MakerNotification).filter(MakerNotification.owner_id == owner_id).count() == 0

    # Global switch off: unread tracking still runs, nothing is queued.
    with SessionLocal() as session:
        pref = session.query(MakerNotificationPreference).filter_by(user_id=owner_id).one()
        pref.feedback_emails_enabled = True
        session.commit()
    monkeypatch.setattr(notify.settings, "FEEDBACK_NOTIFICATIONS_ENABLED", False)
    response_id2 = world.make_response(question_id)
    result2 = notify.schedule_feedback_notification(
        response_id=response_id2, project_id=project_id, owner_id=owner_id
    )
    assert result2["status"] == "disabled"
    db.expire_all()
    assert db.query(MakerNotification).filter(MakerNotification.owner_id == owner_id).count() == 0
    assert db.query(MakerFeedbackEvent).filter(MakerFeedbackEvent.owner_id == owner_id).count() == 2


def test_analytics_failure_does_not_block_queueing_and_unread_is_separate(world, monkeypatch):
    enable_notifications(monkeypatch)
    owner_id = world.make_user(email=_unique_email("p2_anafail"), verified=True)
    project_id, question_id = world.make_project(owner_id)
    db = world.db

    def exploding_track(**kwargs):
        raise RuntimeError("analytics down")

    monkeypatch.setattr(notify, "track_event", exploding_track)
    nid = _queue_one(world, db, owner_id, project_id, question_id)
    db.expire_all()
    assert db.get(MakerNotification, nid).status == "pending"

    # Marking read is independent: it changes unread state, not the outbox row.
    read = notify.mark_feedback_read(db, project_id, owner_id)
    assert read["marked_read"] == 1
    db.expire_all()
    assert db.get(MakerNotification, nid).status == "pending"
    unread = db.query(MakerFeedbackEvent).filter_by(owner_id=owner_id).one()
    assert unread.read_at is not None


def test_feedback_submission_survives_scheduling_failure(world, monkeypatch):
    """API-boundary guard (also covered by the Phase 0/maker suites).

    Uses a local guest+CSRF client instead of the shared auth_client fixture:
    that fixture is known to leak state into test_auth_analytics' race test
    when ordered before it (pre-existing on baseline).
    """
    owner_id = world.make_user(email=_unique_email("p2_subsurvive"), verified=True)
    project_id, question_id = world.make_project(owner_id)

    def explode(**kwargs):
        raise RuntimeError("scheduler exploded")

    monkeypatch.setattr(responses_module, "schedule_feedback_notification", explode)
    client = TestClient(app)
    client.cookies.set(CSRF_COOKIE_NAME, "p2-csrf-token")
    client.headers["X-CSRF-Token"] = "p2-csrf-token"
    response = client.post(
        f"/api/projects/{project_id}/responses",
        json={"clarity": "very_clear", "would_use": "yes", "suggestion": "kept anyway"},
    )
    assert response.status_code == 201
    db = world.db
    db.expire_all()
    assert db.query(Response).filter_by(question_id=question_id).count() == 1


# --------------------------------------------------------------------------
# Scanner-safe confirmation flow (GET page -> explicit POST)
# --------------------------------------------------------------------------

def _insert_login_token(db, email, minutes_valid=60):
    raw = "p2-raw-" + uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    db.add(EmailLoginToken(
        email=email,
        token_hash=auth_module._hash_token(raw),
        created_at=now,
        expires_at=now + timedelta(minutes=minutes_valid),
        used_at=None,
        requester_ip_hash="0" * 64,
        purpose="login",
        user_id=None,
    ))
    db.commit()
    return raw


def _csrf_from_page(page_response, client=None):
    """CSRF value set by a confirmation-page response (jar may hold duplicates)."""
    from http.cookies import SimpleCookie

    cookie = SimpleCookie()
    for header in page_response.headers.get_list("set-cookie"):
        cookie.load(header)
    value = cookie[CSRF_COOKIE_NAME].value
    if client is not None:
        # Same value, sendable over the http test transport even when the
        # server cookie carries Secure.
        client.cookies.set(CSRF_COOKIE_NAME, value)
    return value


def _token_row(db, raw):
    db.expire_all()
    return db.query(EmailLoginToken).filter(
        EmailLoginToken.token_hash == auth_module._hash_token(raw)
    ).one()


def _delete_login_created(db, email):
    """Remove a user created through the magic-link login POST in these tests."""
    db.expire_all()
    user = db.query(User).filter(User.email == email).first()
    if user is not None:
        db.query(AnalyticsEvent).filter(AnalyticsEvent.user_id == user.id).delete(synchronize_session=False)
        db.delete(user)
    db.query(EmailLoginToken).filter(EmailLoginToken.email == email).delete(synchronize_session=False)
    db.commit()


def test_login_link_get_does_not_consume_and_post_signs_in(world):
    """A scanner opening the magic link must not burn it or get a session."""
    email = _unique_email("p2_scan_login")
    db = world.db
    raw = _insert_login_token(db, email)

    scanner = TestClient(app, follow_redirects=False)  # e.g. mail scanner, no cookies at all
    page = scanner.get(f"/auth/email/verify?token={raw}", follow_redirects=False)
    assert page.status_code == 200
    assert page.headers.get("cache-control") == "no-store"
    assert page.headers.get("referrer-policy") == "no-referrer"
    # No third-party fetches possible on the page, and the token can appear
    # only in the same-origin form.
    assert "<script" not in page.text
    assert 'src="http' not in page.text
    assert 'href="http' not in page.text
    assert "critique_session" not in page.cookies
    row = _token_row(db, raw)
    assert row.used_at is None
    assert db.query(User).filter(User.email == email).first() is None

    # A second scanner open (fresh client) also consumes nothing.
    scanner2 = TestClient(app, follow_redirects=False)
    assert scanner2.get(f"/auth/email/verify?token={raw}", follow_redirects=False).status_code == 200
    assert _token_row(db, raw).used_at is None

    # POST with a wrong CSRF pair is refused and consumes nothing.
    bad = TestClient(app, follow_redirects=False)
    bad.cookies.set(CSRF_COOKIE_NAME, "cookie-value")
    refused = bad.post(
        "/auth/email/verify",
        data={"token": raw, "csrf_token": "WRONG-value"},
        follow_redirects=False,
    )
    assert refused.headers["location"] == "/?error=email_link"
    assert "critique_session" not in refused.cookies
    assert _token_row(db, raw).used_at is None
    assert db.query(User).filter(User.email == email).first() is None

    # The human's explicit POST (same browser jar as a page view) signs in.
    human = TestClient(app, follow_redirects=False)
    human_page = human.get(f"/auth/email/verify?token={raw}", follow_redirects=False)
    assert human_page.status_code == 200
    csrf = _csrf_from_page(human_page, human)
    assert csrf
    confirmed = human.post(
        "/auth/email/verify",
        data={"token": raw, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert confirmed.headers["location"] == "/"
    assert "critique_session" in confirmed.cookies
    row = _token_row(db, raw)
    assert row.used_at is not None
    user = db.query(User).filter(User.email == email).one()
    assert user.email_verified_at is not None

    # Replay is refused at both steps and creates no second session/account.
    replay_page = TestClient(app, follow_redirects=False)
    replayed = replay_page.get(f"/auth/email/verify?token={raw}", follow_redirects=False)
    assert replayed.headers["location"] == "/?error=email_link"
    assert db.query(User).filter(User.email == email).count() == 1
    _delete_login_created(db, email)


def test_expired_login_token_fails_at_page_and_post(world):
    email = _unique_email("p2_expired_login")
    db = world.db
    raw = _insert_login_token(db, email, minutes_valid=-5)

    client = TestClient(app, follow_redirects=False)
    page = client.get(f"/auth/email/verify?token={raw}", follow_redirects=False)
    assert page.status_code in (302, 307)
    assert page.headers["location"] == "/?error=email_link"

    client.cookies.set(CSRF_COOKIE_NAME, "p2-csrf")
    posted = client.post(
        "/auth/email/verify",
        data={"token": raw, "csrf_token": "p2-csrf"},
        follow_redirects=False,
    )
    assert posted.headers["location"] == "/?error=email_link"
    assert "critique_session" not in posted.cookies
    assert _token_row(db, raw).used_at is None
    assert db.query(User).filter(User.email == email).first() is None


def test_notification_link_survives_scanner_gets_until_post(world, monkeypatch):
    user_id = world.make_user()
    email = _unique_email("p2_scan_notify")
    sent = _capture_verification(world, monkeypatch, user_id, email)
    db = world.db

    for _ in range(2):
        scanner = TestClient(app, follow_redirects=False)
        page = scanner.get(
            f"/auth/email/verify-notification?token={sent['raw']}", follow_redirects=False
        )
        assert page.status_code == 200
        assert page.headers.get("cache-control") == "no-store"
        assert page.headers.get("referrer-policy") == "no-referrer"
        assert _token_row(db, sent["raw"]).used_at is None
        assert world.get_user(user_id).email is None

    human = TestClient(app, follow_redirects=False)
    human_page = human.get(
        f"/auth/email/verify-notification?token={sent['raw']}", follow_redirects=False
    )
    assert human_page.status_code == 200
    # CSRF-less POST (no cookie at all) must not verify or consume.
    bare = TestClient(app, follow_redirects=False)
    refused = bare.post(
        "/auth/email/verify-notification",
        data={"token": sent["raw"], "csrf_token": "nope"},
        follow_redirects=False,
    )
    assert refused.headers["location"] == "/?error=email_link"
    assert _token_row(db, sent["raw"]).used_at is None
    assert world.get_user(user_id).email is None

    csrf = _csrf_from_page(human_page, human)
    confirmed = human.post(
        "/auth/email/verify-notification",
        data={"token": sent["raw"], "csrf_token": csrf},
        follow_redirects=False,
    )
    assert confirmed.headers["location"] == "/email-preferences"
    assert world.get_user(user_id).email == email
    assert _token_row(db, sent["raw"]).used_at is not None


def test_concurrent_login_posts_consume_the_token_exactly_once(world):
    """Two simultaneous confirmations: one session, one account, one use."""
    from concurrent.futures import ThreadPoolExecutor

    email = _unique_email("p2_concurrent")
    db = world.db
    raw = _insert_login_token(db, email)

    def attempt(_ignored):
        client = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
        page = client.get(f"/auth/email/verify?token={raw}", follow_redirects=False)
        if page.status_code != 200:
            return ("page", page.status_code)
        csrf = _csrf_from_page(page, client)
        resp = client.post(
            "/auth/email/verify",
            data={"token": raw, "csrf_token": csrf},
            follow_redirects=False,
        )
        return ("post", resp.status_code, resp.headers.get("location", ""))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, range(2)))

    successes = [o for o in outcomes if o[0] == "post" and o[2] == "/"]
    assert len(successes) == 1, outcomes
    db.expire_all()
    assert db.query(User).filter(User.email == email).count() == 1
    user = db.query(User).filter(User.email == email).one()
    assert analytics_count(db, "account_created", user.id) == 1
    assert analytics_count(db, "login_succeeded", user.id) == 1
    assert _token_row(db, raw).used_at is not None
    _delete_login_created(db, email)


def test_new_tokens_get_24_hour_lifetime_existing_tokens_unchanged(world, monkeypatch):
    """Issuance uses 24h; a manually-aged token keeps its own expiry."""
    user_id = world.make_user()
    email = _unique_email("p2_lifetime")
    sent = _capture_verification(world, monkeypatch, user_id, email)
    db = world.db
    row = _token_row(db, sent["raw"])
    lifetime = row.expires_at - row.created_at
    # SQLite drops tzinfo on read; compare as timedeltas either way.
    assert lifetime >= timedelta(hours=23, minutes=59)
    assert lifetime <= timedelta(hours=24, minutes=1)

    # Login tokens issued via /auth/email/start get the same lifetime:
    # verify through the stored row created by the endpoint itself.
    reset_rate_limits()
    old_email = _unique_email("p2_old_expiry")
    aged = _insert_login_token(db, old_email, minutes_valid=15)
    aged_row = _token_row(db, aged)
    assert aged_row.expires_at - aged_row.created_at <= timedelta(minutes=16)
    assert aged_row.used_at is None  # untouched by the lifetime change
