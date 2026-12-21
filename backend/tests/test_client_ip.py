"""Regression tests for shared client-IP resolution and guest dedup (#1006/#83)."""

import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import auth as auth_module
from app import rate_limit as limiter
from app.auth import get_current_user, get_current_user_optional
from app.client_ip import get_client_ip
from app.csrf import CSRF_COOKIE_NAME, generate_csrf_token
from app.database import SessionLocal
from app.ip_hash import hash_ip
from app.main import app
from app.models import (
    AnalyticsEvent,
    DigestDeliveredResponse,
    EmailLoginToken,
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationAttempt,
    MakerNotificationPreference,
    Project,
    ProjectView,
    Question,
    Response,
    User,
    UserSession,
)


def _cleanup_database():
    """Delete all test rows in FK-safe order and clear auth cooldown state."""
    db = SessionLocal()
    try:
        for model in (
            MakerNotificationAttempt,
            MakerFeedbackEvent,
            MakerNotification,
            MakerNotificationPreference,
            DigestDeliveredResponse,
            EmailLoginToken,
            AnalyticsEvent,
            ProjectView,
            UserSession,
            Response,
            Question,
            Project,
            User,
        ):
            db.query(model).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    auth_module._EMAIL_COOLDOWN.clear()


@pytest.fixture(autouse=True)
def clean_database():
    _cleanup_database()
    yield
    _cleanup_database()


def _request(*, headers=None, client=("198.51.100.20", 1234)):
    raw_headers = [("host", b"testserver")]
    for name, value in (headers or {}).items():
        raw_headers.append((name.lower().encode("latin-1"), value.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "query_string": b"",
        "headers": raw_headers,
        "client": client,
    }
    return Request(scope)


def _guest_client(csrf_token=None):
    client = TestClient(app)
    token = csrf_token or generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, token)
    client.headers["X-CSRF-Token"] = token
    return client


class _PeerOverrideApp:
    """ASGI wrapper that sets a deterministic TCP peer for TestClient."""

    def __init__(self, asgi_app, peer_ip):
        self.app = asgi_app
        self.peer_ip = peer_ip

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope = dict(scope)
            scope["client"] = (self.peer_ip, 12345)
        await self.app(scope, receive, send)


def _client_with_peer(peer_ip):
    client = TestClient(_PeerOverrideApp(app, peer_ip))
    token = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, token)
    client.headers["X-CSRF-Token"] = token
    return client


def _create_project():
    db = SessionLocal()
    try:
        suffix = uuid.uuid4().hex[:10]
        owner = User(github_id=None, username=f"owner_{suffix}")
        db.add(owner)
        db.flush()
        project = Project(
            title="Guest dedup test",
            description="Testing guest duplicate detection",
            url="https://example.com",
            owner_id=owner.id,
        )
        db.add(project)
        db.flush()
        question = Question(
            text="Is this clear?",
            is_active=True,
            project_id=project.id,
        )
        db.add(question)
        db.commit()
        return project.id, question.id
    finally:
        db.close()


def _submit(client, project_id, headers=None):
    return client.post(
        f"/api/projects/{project_id}/responses",
        json={"clarity": "very_clear", "would_use": "yes"},
        headers=headers or {},
    )


# ---------------------------------------------------------------------------
# Shared helper unit tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cf_ip", "peer"),
    [
        ("203.0.113.10", "198.51.100.20"),
        ("2001:db8::10", "198.51.100.20"),
    ],
)
def test_valid_cf_ip_preferred_over_peer(cf_ip, peer):
    request = _request(
        headers={"CF-Connecting-IP": cf_ip},
        client=(peer, 1234),
    )
    assert get_client_ip(request) == cf_ip


def test_missing_cf_header_falls_back_to_peer():
    request = _request(client=("198.51.100.20", 1234))
    assert get_client_ip(request) == "198.51.100.20"


@pytest.mark.parametrize(
    "bad_header",
    [
        "not-an-ip",
        "203.0.113.10, 198.51.100.21",
        "203.0.113.10:443",
        "999.999.999.999",
        "",
        "   ",
    ],
)
def test_malformed_cf_header_falls_back_to_peer(bad_header):
    request = _request(
        headers={"CF-Connecting-IP": bad_header},
        client=("198.51.100.20", 1234),
    )
    assert get_client_ip(request) == "198.51.100.20"


def test_cf_header_whitespace_is_trimmed():
    request = _request(
        headers={"CF-Connecting-IP": "  203.0.113.10  "},
        client=("198.51.100.20", 1234),
    )
    assert get_client_ip(request) == "203.0.113.10"


@pytest.mark.parametrize("cf_ip", [None, "203.0.113.10"])
def test_forwarded_for_and_real_ip_headers_are_ignored(cf_ip):
    headers = {
        "X-Forwarded-For": "10.0.0.55",
        "X-Real-IP": "10.0.0.66",
    }
    expected = "198.51.100.20"
    if cf_ip is not None:
        headers["CF-Connecting-IP"] = cf_ip
        expected = cf_ip
    request = _request(headers=headers, client=("198.51.100.20", 1234))
    assert get_client_ip(request) == expected


def test_missing_cf_and_peer_returns_unknown():
    request = _request(client=None)
    assert get_client_ip(request) == "unknown"


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"CF-Connecting-IP": "203.0.113.10"}, "203.0.113.10"),
        (
            {"CF-Connecting-IP": "not-an-ip", "X-Real-IP": "10.0.0.66"},
            "198.51.100.20",
        ),
        ({"X-Forwarded-For": "10.0.0.55", "X-Real-IP": "10.0.0.66"}, "198.51.100.20"),
    ],
)
def test_rate_limit_uses_shared_resolution(headers, expected):
    request = _request(headers=headers, client=("198.51.100.20", 1234))
    assert limiter._client_ip(request) == expected


# ---------------------------------------------------------------------------
# Guest feedback duplicate detection endpoint tests
# ---------------------------------------------------------------------------


def test_distinct_cf_ips_both_succeed_and_store_hashes_only():
    project_id, question_id = _create_project()
    cf_a = "203.0.113.10"
    cf_b = "203.0.113.11"
    client = _guest_client()

    first = _submit(client, project_id, {"CF-Connecting-IP": cf_a})
    second = _submit(client, project_id, {"CF-Connecting-IP": cf_b})

    assert first.status_code == 201
    assert second.status_code == 201
    for response in (first, second):
        assert cf_a not in response.text
        assert cf_b not in response.text
        assert "ip_hash" not in response.json()

    db = SessionLocal()
    try:
        rows = db.query(Response).filter(Response.question_id == question_id).all()
        assert len(rows) == 2
        assert {row.user_id for row in rows} == {None}
        assert {row.ip_hash for row in rows} == {hash_ip(cf_a), hash_ip(cf_b)}
        for row in rows:
            assert len(row.ip_hash) == 64
            int(row.ip_hash, 16)
            assert row.ip_hash not in {cf_a, cf_b}
    finally:
        db.close()


def test_same_cf_ip_duplicate_rejected_within_hour():
    project_id, _ = _create_project()
    client = _guest_client()
    headers = {"CF-Connecting-IP": "203.0.113.12"}

    first = _submit(client, project_id, headers)
    second = _submit(client, project_id, headers)

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["detail"] == "You have already responded to this question"


def test_same_cf_ip_allowed_after_one_hour():
    project_id, question_id = _create_project()
    client = _guest_client()
    headers = {"CF-Connecting-IP": "203.0.113.13"}

    assert _submit(client, project_id, headers).status_code == 201

    db = SessionLocal()
    try:
        row = db.query(Response).filter(Response.question_id == question_id).one()
        row.created_at = datetime.now(timezone.utc) - timedelta(hours=1, minutes=1)
        db.commit()
    finally:
        db.close()

    assert _submit(client, project_id, headers).status_code == 201


def test_rotating_forwarded_headers_do_not_bypass_cf_dedup():
    project_id, _ = _create_project()
    client = _guest_client()
    cf_ip = "203.0.113.14"

    first = _submit(
        client,
        project_id,
        {
            "CF-Connecting-IP": cf_ip,
            "X-Forwarded-For": "10.0.0.1",
            "X-Real-IP": "10.0.0.1",
        },
    )
    second = _submit(
        client,
        project_id,
        {
            "CF-Connecting-IP": cf_ip,
            "X-Forwarded-For": "10.0.0.2",
            "X-Real-IP": "10.0.0.2",
        },
    )

    assert first.status_code == 201
    assert second.status_code == 409


def test_malformed_cf_header_falls_back_to_peer_for_dedup():
    project_id, question_id = _create_project()
    client = _guest_client()

    first = _submit(client, project_id, {"CF-Connecting-IP": "not-an-ip"})
    second = _submit(client, project_id, {"CF-Connecting-IP": "still-not-an-ip"})

    assert first.status_code == 201
    assert second.status_code == 409

    db = SessionLocal()
    try:
        row = db.query(Response).filter(Response.question_id == question_id).one()
        assert row.ip_hash == hash_ip("testclient")
    finally:
        db.close()


def test_distinct_direct_peers_both_succeed_without_cf_header():
    project_id, question_id = _create_project()
    peer_a = "198.51.100.30"
    peer_b = "198.51.100.31"

    first = _submit(_client_with_peer(peer_a), project_id)
    second = _submit(_client_with_peer(peer_b), project_id)

    assert first.status_code == 201
    assert second.status_code == 201

    db = SessionLocal()
    try:
        hashes = {
            row.ip_hash
            for row in db.query(Response)
            .filter(Response.question_id == question_id)
            .all()
        }
        assert hashes == {hash_ip(peer_a), hash_ip(peer_b)}
    finally:
        db.close()


def test_same_direct_peer_duplicate_rejected_without_cf_header():
    project_id, _ = _create_project()
    client = _client_with_peer("198.51.100.32")

    first = _submit(client, project_id)
    second = _submit(client, project_id)

    assert first.status_code == 201
    assert second.status_code == 409


def test_rotating_x_forwarded_for_does_not_bypass_peer_dedup():
    project_id, _ = _create_project()
    client = _guest_client()

    first = _submit(client, project_id, {"X-Forwarded-For": "10.0.0.1"})
    second = _submit(client, project_id, {"X-Forwarded-For": "10.0.0.2"})

    assert first.status_code == 201
    assert second.status_code == 409


def test_guest_submit_does_not_log_or_store_raw_ip(caplog):
    project_id, question_id = _create_project()
    raw_ip = "203.0.113.77"
    client = _guest_client()

    with caplog.at_level(logging.INFO):
        response = _submit(client, project_id, {"CF-Connecting-IP": raw_ip})

    assert response.status_code == 201
    assert raw_ip not in response.text
    assert raw_ip not in caplog.text

    db = SessionLocal()
    try:
        row = db.query(Response).filter(Response.question_id == question_id).one()
        assert row.ip_hash == hash_ip(raw_ip)
        assert raw_ip not in row.ip_hash
    finally:
        db.close()


def test_authenticated_duplicate_rules_ignored_ip_hashing():
    project_id, question_id = _create_project()
    db = SessionLocal()
    try:
        owner = db.query(Project).filter(Project.id == project_id).one().owner
        suffix = uuid.uuid4().hex[:8]
        user_a = User(github_id=None, username=f"reviewer_a_{suffix}")
        user_b = User(github_id=None, username=f"reviewer_b_{suffix}")
        db.add_all([user_a, user_b])
        db.commit()
        db.refresh(user_a)
        db.refresh(user_b)
        assert owner.id not in {user_a.id, user_b.id}
        user_a_id, user_b_id = user_a.id, user_b.id

        client = _guest_client()
        shared_cf = "203.0.113.88"
        try:
            app.dependency_overrides[get_current_user] = lambda: user_a
            app.dependency_overrides[get_current_user_optional] = lambda: user_a
            first = _submit(client, project_id, {"CF-Connecting-IP": shared_cf})
            assert first.status_code == 201

            app.dependency_overrides[get_current_user] = lambda: user_b
            app.dependency_overrides[get_current_user_optional] = lambda: user_b
            second = _submit(client, project_id, {"CF-Connecting-IP": shared_cf})
            assert second.status_code == 201

            duplicate = _submit(
                client, project_id, {"CF-Connecting-IP": "203.0.113.89"}
            )
            assert duplicate.status_code == 409
        finally:
            app.dependency_overrides.clear()

        rows = (
            db.query(Response)
            .filter(Response.question_id == question_id)
            .order_by(Response.id)
            .all()
        )
        assert [row.user_id for row in rows] == [user_a_id, user_b_id]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Auth IP-hash call sites use the same shared helper
# ---------------------------------------------------------------------------


def test_email_login_token_requester_hash_uses_trusted_cf_ip(monkeypatch):
    email = f"client_ip_login_{uuid.uuid4().hex[:10]}@example.com"
    cf_ip = "203.0.113.90"
    monkeypatch.setattr(auth_module, "send_login_link", lambda to, raw: True)
    client = _guest_client()

    response = client.post(
        "/auth/email/start",
        json={"email": email},
        headers={
            "CF-Connecting-IP": cf_ip,
            "X-Forwarded-For": "10.9.9.9",
            "X-Real-IP": "10.9.9.8",
        },
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True, "sent": True}
    db = SessionLocal()
    try:
        row = db.query(EmailLoginToken).filter(EmailLoginToken.email == email).one()
        assert row.requester_ip_hash == hash_ip(cf_ip)
        assert row.requester_ip_hash not in {
            hash_ip("10.9.9.9"),
            hash_ip("10.9.9.8"),
            hash_ip("testclient"),
        }
    finally:
        db.close()


def test_email_login_token_malformed_cf_falls_back_to_peer(monkeypatch):
    email = f"client_ip_login_bad_{uuid.uuid4().hex[:10]}@example.com"
    monkeypatch.setattr(auth_module, "send_login_link", lambda to, raw: True)
    client = _guest_client()

    response = client.post(
        "/auth/email/start",
        json={"email": email},
        headers={
            "CF-Connecting-IP": "not-an-ip",
            "X-Forwarded-For": "10.9.9.9",
        },
    )

    assert response.status_code == 200
    db = SessionLocal()
    try:
        row = db.query(EmailLoginToken).filter(EmailLoginToken.email == email).one()
        assert row.requester_ip_hash == hash_ip("testclient")
        assert row.requester_ip_hash != hash_ip("10.9.9.9")
    finally:
        db.close()


def test_notification_verification_token_uses_trusted_cf_ip(monkeypatch):
    db = SessionLocal()
    try:
        suffix = uuid.uuid4().hex[:10]
        user = User(github_id=None, username=f"verify_{suffix}")
        db.add(user)
        db.commit()
        db.refresh(user)
        user_id = user.id

        email = f"client_ip_verify_{suffix}@example.com"
        cf_ip = "203.0.113.91"
        monkeypatch.setattr(auth_module, "send_verification_link", lambda to, raw: True)
        client = _guest_client()
        try:
            app.dependency_overrides[get_current_user] = lambda: user
            response = client.post(
                "/auth/email/verification/start",
                json={"email": email},
                headers={
                    "CF-Connecting-IP": cf_ip,
                    "X-Forwarded-For": "10.9.9.7",
                },
            )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        row = (
            db.query(EmailLoginToken)
            .filter(
                EmailLoginToken.email == email,
                EmailLoginToken.purpose == "notification",
            )
            .one()
        )
        assert row.user_id == user_id
        assert row.requester_ip_hash == hash_ip(cf_ip)
        assert row.requester_ip_hash != hash_ip("10.9.9.7")
        assert row.requester_ip_hash != hash_ip("testclient")
    finally:
        db.close()


def test_notification_verification_token_malformed_cf_falls_back_to_peer(
    monkeypatch,
):
    db = SessionLocal()
    try:
        suffix = uuid.uuid4().hex[:10]
        user = User(github_id=None, username=f"verify_bad_{suffix}")
        db.add(user)
        db.commit()
        db.refresh(user)

        email = f"client_ip_verify_bad_{suffix}@example.com"
        monkeypatch.setattr(auth_module, "send_verification_link", lambda to, raw: True)
        client = _guest_client()
        try:
            app.dependency_overrides[get_current_user] = lambda: user
            response = client.post(
                "/auth/email/verification/start",
                json={"email": email},
                headers={
                    "CF-Connecting-IP": "not-an-ip",
                    "X-Forwarded-For": "10.9.9.7",
                },
            )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        row = (
            db.query(EmailLoginToken)
            .filter(
                EmailLoginToken.email == email,
                EmailLoginToken.purpose == "notification",
            )
            .one()
        )
        assert row.requester_ip_hash == hash_ip("testclient")
        assert row.requester_ip_hash != hash_ip("10.9.9.7")
    finally:
        db.close()
