"""Trust boundary between public telemetry and server-authoritative outcomes.

Public ``POST /api/analytics/track`` may only write client-observable events.
Outcomes that represent confirmed server actions are recorded only through the
internal ``track_event()`` path (or helpers that call it). These tests pin both
halves of that contract, plus the preservation of historical rows.
"""

import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie

import pytest
from fastapi.testclient import TestClient

from app import notifications as notify
from app.analytics import VISITOR_COOKIE_NAME, track_event
from app.auth import create_session_token
from app.csrf import CSRF_COOKIE_NAME
from app.database import SessionLocal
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
)
from app.routes_analytics import (
    CLIENT_TRACKABLE_EVENTS,
    SERVER_AUTHORITATIVE_EVENTS,
)


def _cleanup_all():
    db = SessionLocal()
    try:
        db.query(DigestDeliveredResponse).delete()
        db.query(MakerNotificationAttempt).delete()
        db.query(MakerFeedbackEvent).delete()
        db.query(MakerNotification).delete()
        db.query(MakerNotificationPreference).delete()
        db.query(AnalyticsEvent).delete()
        db.query(ProjectView).delete()
        db.query(Response).delete()
        db.query(Question).delete()
        db.query(Project).delete()
        db.query(EmailLoginToken).delete()
        db.query(User).delete()
        db.commit()
    finally:
        db.close()


def _make_user(prefix="tb"):
    db = SessionLocal()
    try:
        suffix = uuid.uuid4().hex[:12]
        user = User(
            username=f"{prefix}_{suffix}",
            email=f"{prefix}_{suffix}@example.com",
            email_verified_at=datetime.now(timezone.utc),
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id
    finally:
        db.close()


def _auth_client(user_id):
    client = TestClient(app)
    with SessionLocal() as db:
        token = create_session_token(db, user_id)
    client.cookies.set("critique_session", token)
    client.cookies.set(CSRF_COOKIE_NAME, "test-csrf")
    client.headers["X-CSRF-Token"] = "test-csrf"
    client.cookies.set(VISITOR_COOKIE_NAME, uuid.uuid4().hex)
    return client


def _seed_project():
    owner_id = _make_user("owner")
    db = SessionLocal()
    try:
        project = Project(title="Trust boundary project", owner_id=owner_id)
        db.add(project)
        db.commit()
        db.refresh(project)
        return owner_id, project.id
    finally:
        db.close()


@pytest.mark.parametrize("event_name", sorted(SERVER_AUTHORITATIVE_EVENTS))
def test_public_track_rejects_every_server_authoritative_event(event_name):
    _cleanup_all()
    try:
        _, project_id = _seed_project()
        client = TestClient(app)
        response = client.post(
            f"/api/analytics/track?event_name={event_name}"
            f"&project_id={project_id}&event_key={uuid.uuid4().hex}"
        )
        assert response.status_code == 400, f"{event_name} was accepted publicly"
        assert response.json()["detail"] == "Invalid event name"

        db = SessionLocal()
        try:
            assert db.query(AnalyticsEvent).count() == 0
        finally:
            db.close()
    finally:
        _cleanup_all()


def test_all_client_trackable_events_are_accepted_and_idempotent():
    _cleanup_all()
    try:
        client = TestClient(app)
        for event_name in sorted(CLIENT_TRACKABLE_EVENTS):
            response = client.post(
                f"/api/analytics/track?event_name={event_name}"
                f"&event_key={uuid.uuid4().hex}"
            )
            assert response.status_code == 200, f"{event_name} was rejected"
            assert response.json()["ok"] is True

        retry_event = "feedback_submit"
        retry_key = uuid.uuid4().hex
        first = client.post(
            f"/api/analytics/track?event_name={retry_event}&event_key={retry_key}"
        )
        second = client.post(
            f"/api/analytics/track?event_name={retry_event}&event_key={retry_key}"
        )
        assert first.status_code == 200 and first.json()["ok"] is True
        assert second.status_code == 200 and second.json()["ok"] is True

        db = SessionLocal()
        try:
            assert db.query(AnalyticsEvent).count() == len(CLIENT_TRACKABLE_EVENTS) + 1
            assert (
                db.query(AnalyticsEvent)
                .filter(AnalyticsEvent.event_name == retry_event)
                .count()
                == 2
            )
        finally:
            db.close()
    finally:
        _cleanup_all()


def test_unknown_and_near_miss_names_remain_rejected():
    _cleanup_all()
    try:
        client = TestClient(app)
        for bad in [
            "",
            "unknown_event",
            "project_published ",
            "PROJECT_PUBLISHED",
            "project_published_x",
            "feedback_notification_sent_v2",
        ]:
            response = client.post(f"/api/analytics/track?event_name={bad}")
            assert response.status_code == 400, f"{bad!r} was accepted"

        db = SessionLocal()
        try:
            assert db.query(AnalyticsEvent).count() == 0
        finally:
            db.close()
    finally:
        _cleanup_all()


def test_internal_track_event_records_every_server_authoritative_event():
    _cleanup_all()
    try:
        db = SessionLocal()
        try:
            for event_name in sorted(SERVER_AUTHORITATIVE_EVENTS):
                assert track_event(
                    db=db,
                    event_name=event_name,
                    visitor_id=uuid.uuid4().hex,
                    event_key=uuid.uuid4().hex,
                ) is True

            names = [
                row[0]
                for row in db.query(AnalyticsEvent.event_name)
                .order_by(AnalyticsEvent.event_name)
                .all()
            ]
            assert names == sorted(SERVER_AUTHORITATIVE_EVENTS)
        finally:
            db.close()
    finally:
        _cleanup_all()


def test_project_publication_and_first_feedback_still_record_server_events():
    _cleanup_all()
    owner_id = _make_user("flow_owner")
    reviewer_id = _make_user("flow_reviewer")
    owner_client = _auth_client(owner_id)
    reviewer_client = _auth_client(reviewer_id)
    try:
        created = owner_client.post(
            "/api/projects/",
            json={
                "project_data": {"title": "Trust boundary flow", "description": "desc"},
                "question_data": {"text": "What do you think?"},
            },
        )
        assert created.status_code == 201
        project_id = created.json()["project"]["id"]

        db = SessionLocal()
        try:
            published = (
                db.query(AnalyticsEvent)
                .filter(
                    AnalyticsEvent.event_name == "project_published",
                    AnalyticsEvent.project_id == project_id,
                    AnalyticsEvent.user_id == owner_id,
                )
                .all()
            )
            assert len(published) == 1
        finally:
            db.close()

        submitted = reviewer_client.post(
            f"/api/projects/{project_id}/responses",
            json={"clarity": "very_clear", "would_use": "yes", "suggestion": "nice"},
        )
        assert submitted.status_code == 201

        db = SessionLocal()
        try:
            first_feedback = (
                db.query(AnalyticsEvent)
                .filter(
                    AnalyticsEvent.event_name == "first_feedback_received",
                    AnalyticsEvent.project_id == project_id,
                )
                .all()
            )
            assert len(first_feedback) == 1
            assert first_feedback[0].user_id == owner_id
            assert first_feedback[0].visitor_id != reviewer_client.cookies.get(
                VISITOR_COOKIE_NAME
            )
        finally:
            db.close()
    finally:
        owner_client.close()
        reviewer_client.close()
        _cleanup_all()


def _csrf_from_page(page_response):
    cookie = SimpleCookie()
    for header in page_response.headers.get_list("set-cookie"):
        cookie.load(header)
    return cookie[CSRF_COOKIE_NAME].value


def test_email_link_and_login_outcomes_still_record_server_events():
    _cleanup_all()
    try:
        email = f"trust_boundary_{uuid.uuid4().hex[:12]}@example.com"
        raw = "raw_" + uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        db = SessionLocal()
        try:
            db.add(
                EmailLoginToken(
                    email=email,
                    token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                    created_at=now,
                    expires_at=now + timedelta(minutes=15),
                    requester_ip_hash="0" * 64,
                )
            )
            db.commit()
        finally:
            db.close()

        visitor = uuid.uuid4().hex
        client = TestClient(app, follow_redirects=False)
        client.cookies.set(VISITOR_COOKIE_NAME, visitor)
        page = client.get(f"/auth/email/verify?token={raw}")
        assert page.status_code == 200
        csrf = _csrf_from_page(page)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        completed = client.post(
            "/auth/email/verify",
            data={"token": raw, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert completed.status_code in (302, 303, 307)

        db = SessionLocal()
        try:
            names = [
                row[0]
                for row in db.query(AnalyticsEvent.event_name)
                .filter(AnalyticsEvent.visitor_id == visitor)
                .all()
            ]
            assert names.count("email_link_opened") == 1
            assert names.count("login_succeeded") == 1
            assert names.count("account_created") == 1
        finally:
            db.close()
    finally:
        _cleanup_all()


def test_notification_and_maker_lifecycle_events_still_recorded(monkeypatch):
    _cleanup_all()
    monkeypatch.setattr(notify.settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)
    monkeypatch.setattr(notify.settings, "RESEND_API_KEY", "test-key")
    monkeypatch.setattr(notify.settings, "NOTIFICATIONS_EMAIL_FROM", "notify@example.com")
    monkeypatch.setattr(notify.settings, "NOTIFICATION_MAX_ATTEMPTS", 1)

    try:
        owner_id = _make_user("notify_owner")
        db = SessionLocal()
        try:
            owner = db.get(User, owner_id)
            project = Project(title="Notification trust project", owner_id=owner.id)
            db.add(project)
            db.commit()
            db.refresh(project)
            question = Question(text="Q?", project_id=project.id, is_active=True)
            db.add(question)
            db.commit()
            db.refresh(question)
            first_response = Response(
                clarity="very_clear",
                would_use="yes",
                suggestion=None,
                question_id=question.id,
                user_id=None,
                ip_hash="a" * 64,
            )
            db.add(first_response)
            db.commit()
            db.refresh(first_response)
            project_id = project.id
            question_id = question.id
            first_response_id = first_response.id
        finally:
            db.close()

        queued_first = notify.schedule_feedback_notification(
            response_id=first_response_id,
            project_id=project_id,
            owner_id=owner_id,
        )
        assert queued_first["status"] == "queued"
        first_notification_id = queued_first["notification_id"]

        db = SessionLocal()
        try:
            row = db.get(MakerNotification, first_notification_id)
            row.scheduled_for = datetime.now(timezone.utc) - timedelta(minutes=1)
            row.next_attempt_at = None
            db.commit()
        finally:
            db.close()

        async def ok_send(**kwargs):
            return True, None

        monkeypatch.setattr(notify, "send_feedback_notification", ok_send)
        assert asyncio.run(notify.dispatch_due_notifications())["sent"] == 1

        db = SessionLocal()
        try:
            viewed = notify.mark_feedback_read(db, project_id, owner_id)
            assert viewed["event_name"] == "maker_feedback_viewed"
        finally:
            db.close()

        db = SessionLocal()
        try:
            second_response = Response(
                clarity="very_clear",
                would_use="no",
                suggestion=None,
                question_id=question_id,
                user_id=None,
                ip_hash="b" * 64,
            )
            db.add(second_response)
            db.commit()
            db.refresh(second_response)
            second_response_id = second_response.id
        finally:
            db.close()

        queued_second = notify.schedule_feedback_notification(
            response_id=second_response_id,
            project_id=project_id,
            owner_id=owner_id,
        )
        assert queued_second["status"] == "queued"
        second_notification_id = queued_second["notification_id"]

        db = SessionLocal()
        try:
            returned = notify.mark_feedback_read(db, project_id, owner_id)
            assert returned["event_name"] == "maker_returned_to_feedback"

            row = db.get(MakerNotification, second_notification_id)
            row.scheduled_for = datetime.now(timezone.utc) - timedelta(minutes=1)
            row.next_attempt_at = None
            db.commit()
        finally:
            db.close()

        async def failing_send(**kwargs):
            return False, "provider_error"

        monkeypatch.setattr(notify, "send_feedback_notification", failing_send)
        assert asyncio.run(notify.dispatch_due_notifications())["failed"] == 1

        db = SessionLocal()
        try:
            def count(name):
                return (
                    db.query(AnalyticsEvent)
                    .filter(AnalyticsEvent.event_name == name)
                    .count()
                )

            assert count("feedback_notification_queued") == 2
            assert count("feedback_notification_sent") == 1
            assert count("feedback_notification_failed") == 1
            assert count("maker_feedback_viewed") == 1
            assert count("maker_returned_to_feedback") == 1
        finally:
            db.close()
    finally:
        _cleanup_all()


def test_historical_rows_are_not_modified_or_deleted():
    _cleanup_all()
    try:
        db = SessionLocal()
        try:
            rows = [
                AnalyticsEvent(
                    event_name="project_published",
                    visitor_id="a" * 32,
                    created_at=datetime(2025, 1, 2, 3, 4, 5),
                    event_key=None,
                ),
                AnalyticsEvent(
                    event_name="feedback_submit",
                    visitor_id="b" * 32,
                    created_at=datetime(2025, 1, 2, 3, 4, 6),
                    event_key="c" * 64,
                ),
            ]
            db.add_all(rows)
            db.commit()
            for row in rows:
                db.refresh(row)
            snapshot = {
                row.id: (
                    row.event_name,
                    row.visitor_id,
                    row.user_id,
                    row.project_id,
                    row.created_at,
                    row.event_key,
                )
                for row in rows
            }
            sentinel_ids = sorted(snapshot)
        finally:
            db.close()

        client = TestClient(app)
        for event_name in sorted(SERVER_AUTHORITATIVE_EVENTS):
            response = client.post(
                f"/api/analytics/track?event_name={event_name}"
                f"&event_key={uuid.uuid4().hex}"
            )
            assert response.status_code == 400
        assert client.post("/api/analytics/track?event_name=forged").status_code == 400

        db = SessionLocal()
        try:
            persisted = db.query(AnalyticsEvent).order_by(AnalyticsEvent.id).all()
            assert [row.id for row in persisted] == sentinel_ids
            assert {
                row.id: (
                    row.event_name,
                    row.visitor_id,
                    row.user_id,
                    row.project_id,
                    row.created_at,
                    row.event_key,
                )
                for row in persisted
            } == snapshot
        finally:
            db.close()
    finally:
        _cleanup_all()
