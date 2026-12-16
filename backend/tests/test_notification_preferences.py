"""Preference-link security and unread-feedback ownership tests."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import notifications as notify
from app.auth import get_current_user, get_current_user_optional
from app.database import SessionLocal
from app.main import app
from app.models import (
    AnalyticsEvent,
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationPreference,
    Project,
    Question,
    Response,
    User,
)


@pytest.fixture
def seeded():
    created = {"users": [], "projects": [], "questions": []}
    db = SessionLocal()

    def make_user(email=None):
        email = email or f"pref-{uuid.uuid4().hex[:12]}@example.com"
        suffix = uuid.uuid4().hex[:10]
        user = User(username=f"pref_{suffix}", email=email, email_verified_at=datetime.now(timezone.utc))
        db.add(user)
        db.commit()
        db.refresh(user)
        created["users"].append(user.id)
        return user

    def make_project(user, title="Pref project"):
        project = Project(title=title, owner_id=user.id, feedback_count=0)
        db.add(project)
        db.flush()
        question = Question(text="Clear?", project_id=project.id, is_active=True)
        db.add(question)
        db.commit()
        db.refresh(project)
        db.refresh(question)
        created["projects"].append(project.id)
        created["questions"].append(question.id)
        return project, question

    yield make_user, make_project, db

    db.close()
    cleanup = SessionLocal()
    try:
        cleanup.query(MakerFeedbackEvent).filter(
            MakerFeedbackEvent.project_id.in_(created["projects"] or [0])
        ).delete(synchronize_session=False)
        cleanup.query(MakerNotification).filter(
            MakerNotification.project_id.in_(created["projects"] or [0])
        ).delete(synchronize_session=False)
        cleanup.query(AnalyticsEvent).filter(
            AnalyticsEvent.project_id.in_(created["projects"] or [0])
        ).delete(synchronize_session=False)
        cleanup.query(Response).filter(
            Response.question_id.in_(created["questions"] or [0])
        ).delete(synchronize_session=False)
        cleanup.query(Question).filter(
            Question.id.in_(created["questions"] or [0])
        ).delete(synchronize_session=False)
        cleanup.query(Project).filter(
            Project.id.in_(created["projects"] or [0])
        ).delete(synchronize_session=False)
        cleanup.query(MakerNotificationPreference).filter(
            MakerNotificationPreference.user_id.in_(created["users"] or [0])
        ).delete(synchronize_session=False)
        cleanup.query(User).filter(
            User.id.in_(created["users"] or [0])
        ).delete(synchronize_session=False)
        cleanup.commit()
    finally:
        cleanup.close()


def _fixture_user(db):
    return (
        db.query(User)
        .filter(User.username.like("testuser_%"))
        .order_by(User.id.desc())
        .first()
    )


def _unique_email():
    return f"pref-owner-{uuid.uuid4().hex[:12]}@example.com"


def _event(db, project, question):
    response = Response(
        clarity="very_clear", would_use="yes", suggestion="private text",
        question_id=question.id, user_id=None, ip_hash=uuid.uuid4().hex,
    )
    db.add(response)
    db.flush()
    event = MakerFeedbackEvent(
        response_id=response.id, project_id=project.id,
        owner_id=project.owner_id, created_at=datetime.now(timezone.utc),
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


def test_default_preferences_are_enabled_only_with_usable_email(auth_client, seeded):
    _make_user, _make_project, db = seeded
    user = _fixture_user(db)
    user.email = _unique_email()
    user.email_verified_at = datetime.now(timezone.utc)
    db.commit()

    body = auth_client.get("/api/notifications/preferences").json()
    assert body == {
        "feedback_emails_enabled": True,
        "digest_enabled": True,
        "has_usable_email": True,
        "has_email": True,
        "email_verified": True,
    }

    user.email = None
    db.commit()
    body = auth_client.get("/api/notifications/preferences").json()
    assert body["has_usable_email"] is False
    assert body["has_email"] is False
    assert body["email_verified"] is False
    assert body["feedback_emails_enabled"] is True


def test_session_update_requires_csrf_and_rotates_token(auth_client, seeded):
    _make_user, _make_project, db = seeded
    user = _fixture_user(db)
    user.email = _unique_email()
    user.email_verified_at = datetime.now(timezone.utc)
    db.commit()
    with SessionLocal() as write_db:
        old_token = notify.current_preference_token(write_db, user.id)

    payload = {"feedback_emails_enabled": False, "digest_enabled": False}
    no_csrf = TestClient(app)
    denied = no_csrf.put("/api/notifications/preferences", json=payload)
    assert denied.status_code == 403

    result = auth_client.put("/api/notifications/preferences", json=payload)
    assert result.status_code == 200
    body = result.json()
    assert body["feedback_emails_enabled"] is False
    assert body["has_usable_email"] is True
    assert body["token"]

    pref = db.query(MakerNotificationPreference).filter_by(user_id=user.id).one()
    assert pref.feedback_emails_enabled is False
    assert pref.unsubscribe_token_hash != body["token"]
    # The token is an opaque 64-char hex digest: no email, no user id, no nonce.
    import re
    assert re.fullmatch(r"[0-9a-f]{64}", body["token"])
    assert "@" not in body["token"]
    assert pref.token_nonce not in body["token"]

    # The nonce was rotated, so the previous link no longer resolves.
    assert old_token != body["token"]
    invalid = TestClient(app).get(
        "/api/notifications/preferences/token", params={"token": old_token}
    )
    assert invalid.status_code == 404


def test_disabling_preferences_immediately_cancels_pending_outbox(auth_client, seeded):
    make_user, make_project, db = seeded
    user = _fixture_user(db)
    user.email = _unique_email()
    user.email_verified_at = datetime.now(timezone.utc)
    db.commit()
    project, question = make_project(user)
    event = _event(db, project, question)
    notification = MakerNotification(
        owner_id=user.id, project_id=project.id, kind="first_response",
        response_count=1, window_start=datetime.now(timezone.utc),
        dedup_key=f"first:{project.id}", idempotency_key="test-key",
        scheduled_for=datetime.now(timezone.utc), status="pending",
    )
    db.add(notification)
    db.flush()
    event.notification_id = notification.id
    db.commit()

    result = auth_client.put("/api/notifications/preferences", json={
        "feedback_emails_enabled": False, "digest_enabled": True,
    })
    assert result.status_code == 200
    db.expire_all()
    assert db.get(MakerNotification, notification.id).status == "skipped"


def test_opaque_token_get_does_not_mutate_and_post_requires_explicit_action(seeded):
    make_user, _make_project, db = seeded
    user = make_user()
    with SessionLocal() as write_db:
        token = notify.current_preference_token(write_db, user.id)

    client = TestClient(app)
    response = client.get(
        "/api/notifications/preferences/token", params={"token": token}
    )
    assert response.status_code == 200
    assert response.json()["feedback_emails_enabled"] is True
    assert "token" not in response.json()
    assert "maker@example.com" not in response.text

    # A GET never changes a preference.
    assert client.get(
        "/api/notifications/preferences/token", params={"token": token}
    ).json()["feedback_emails_enabled"] is True

    result = client.post("/api/notifications/preferences/token", json={
        "token": token, "feedback_emails_enabled": False, "digest_enabled": False,
    })
    assert result.status_code == 200
    assert result.json()["feedback_emails_enabled"] is False
    assert result.json()["token"] != token

    # Old token is revoked after the explicit POST.
    assert client.get(
        "/api/notifications/preferences/token", params={"token": token}
    ).status_code == 404


def test_expired_token_is_rejected_and_raw_token_is_never_stored(seeded):
    make_user, _make_project, db = seeded
    user = make_user()
    with SessionLocal() as write_db:
        token = notify.current_preference_token(write_db, user.id)
        pref = write_db.query(MakerNotificationPreference).filter_by(user_id=user.id).one()
        pref.token_created_at = datetime.now(timezone.utc) - timedelta(days=400)
        write_db.commit()

    client = TestClient(app)
    assert client.get(
        "/api/notifications/preferences/token", params={"token": token}
    ).status_code == 410

    pref = db.query(MakerNotificationPreference).filter_by(user_id=user.id).one()
    assert pref.unsubscribe_token_hash != token
    assert token not in repr({c.name: getattr(pref, c.name) for c in pref.__table__.columns})


def test_unread_counts_and_mark_read_enforce_ownership(auth_client, seeded):
    make_user, make_project, db = seeded
    owner = _fixture_user(db)
    owner.email = "owner@example.com"
    owner.email_verified_at = datetime.now(timezone.utc)
    db.commit()
    project, question = make_project(owner)
    first = _event(db, project, question)
    second = _event(db, project, question)

    results = auth_client.get(f"/api/projects/{project.id}/results").json()
    assert results["is_owner"] is True
    assert results["unread_count"] == 2

    listed = auth_client.get("/api/projects/my/list").json()
    mine = next(item for item in listed if item["id"] == project.id)
    assert mine["unread_count"] == 2

    marked = auth_client.post(f"/api/projects/{project.id}/feedback/mark-read")
    assert marked.status_code == 200
    assert marked.json() == {"marked_read": 2, "unread_count": 0}
    assert auth_client.post(f"/api/projects/{project.id}/feedback/mark-read").json()["marked_read"] == 0

    db.expire_all()
    assert db.get(MakerFeedbackEvent, first.id).read_at is not None
    assert db.get(MakerFeedbackEvent, second.id).read_at is not None

    analytics = db.query(AnalyticsEvent).filter(AnalyticsEvent.project_id == project.id).all()
    names = [a.event_name for a in analytics]
    assert "maker_feedback_viewed" in names

    # A second batch of feedback counts as a return visit.
    _event(db, project, question)
    auth_client.post(f"/api/projects/{project.id}/feedback/mark-read")
    db.expire_all()
    names = [a.event_name for a in db.query(AnalyticsEvent).filter(
        AnalyticsEvent.project_id == project.id
    ).all()]
    assert names.count("maker_returned_to_feedback") == 1
    assert names.count("maker_feedback_viewed") == 1

    other = make_user(email="other@example.com")
    previous_user = app.dependency_overrides.get(get_current_user)
    previous_optional = app.dependency_overrides.get(get_current_user_optional)
    try:
        app.dependency_overrides[get_current_user] = lambda: other
        app.dependency_overrides[get_current_user_optional] = lambda: other
        assert auth_client.post(
            f"/api/projects/{project.id}/feedback/mark-read"
        ).status_code == 403
        outsider = auth_client.get(f"/api/projects/{project.id}/results").json()
        assert outsider["is_owner"] is False
        assert outsider["unread_count"] == 0
        assert "suggestion" not in repr(outsider["responses"])
    finally:
        if previous_user is not None:
            app.dependency_overrides[get_current_user] = previous_user
        else:
            app.dependency_overrides.pop(get_current_user, None)
        if previous_optional is not None:
            app.dependency_overrides[get_current_user_optional] = previous_optional
        else:
            app.dependency_overrides.pop(get_current_user_optional, None)


def test_mark_read_requires_csrf(auth_client, seeded):
    make_user, make_project, db = seeded
    owner = _fixture_user(db)
    project, question = make_project(owner)
    _event(db, project, question)

    no_csrf = TestClient(app)
    assert no_csrf.post(f"/api/projects/{project.id}/feedback/mark-read").status_code == 403
