"""Maker feedback notification outbox tests.

All delivery is mocked at the Resend seam. No real email is ever sent.
"""
import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from app import notifications as notify
from app import routes_responses
from app.analytics import track_event
from app.database import SessionLocal
from app.models import (
    AnalyticsEvent,
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationAttempt,
    MakerNotificationPreference,
    Project,
    Question,
    Response,
    User,
)


@pytest.fixture
def data():
    created = {"users": [], "projects": [], "questions": [], "notifications": []}
    db = SessionLocal()

    def seed(email="maker@example.com", title="Demo project"):
        suffix = uuid.uuid4().hex[:10]
        user = User(username=f"maker_{suffix}", email=email, email_verified_at=datetime.now(timezone.utc))
        project = Project(title=title, description="A test project", owner_id=0, feedback_count=0)
        db.add(user)
        db.flush()
        project.owner_id = user.id
        db.add(project)
        db.flush()
        question = Question(text="Is it clear?", project_id=project.id, is_active=True)
        db.add(question)
        db.commit()
        db.refresh(user)
        db.refresh(project)
        db.refresh(question)
        created["users"].append(user.id)
        created["projects"].append(project.id)
        created["questions"].append(question.id)
        return user, project, question

    def response(question, suggestion="private reviewer text", created_at=None):
        row = Response(
            clarity="very_clear",
            would_use="yes",
            suggestion=suggestion,
            question_id=question.id,
            user_id=None,
            ip_hash=uuid.uuid4().hex,
        )
        if created_at is not None:
            row.created_at = created_at
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    yield seed, response, db

    db.close()
    cleanup = SessionLocal()
    try:
        notification_ids = [
            row.id
            for row in cleanup.query(MakerNotification.id)
            .filter(MakerNotification.project_id.in_(created["projects"] or [0]))
            .all()
        ]
        if notification_ids:
            cleanup.query(MakerNotificationAttempt).filter(
                MakerNotificationAttempt.notification_id.in_(notification_ids)
            ).delete(synchronize_session=False)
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


def _rows(db, model, project_id):
    return db.query(model).filter(model.project_id == project_id).all()


def _utc(value):
    """SQLite stores naive datetimes; normalize before comparing to aware ones."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _mark_sent(db, notification_id):
    notification = db.get(MakerNotification, notification_id)
    notification.status = "sent"
    notification.sent_at = datetime.now(timezone.utc)
    notification.dedup_key = f"archive:test:{notification.id}"
    for event in db.query(MakerFeedbackEvent).filter(
        MakerFeedbackEvent.notification_id == notification_id
    ).all():
        event.notified_at = notification.sent_at
    db.commit()


def _configure_provider(monkeypatch, fake_send):
    monkeypatch.setattr(notify.settings, "RESEND_API_KEY", "re_test_not_real")
    monkeypatch.setattr(notify.settings, "NOTIFICATIONS_EMAIL_FROM", "notifications@example.com")
    monkeypatch.setattr(notify, "send_feedback_notification", fake_send)


def test_first_tracked_feedback_queues_one_notification_and_event(data):
    seed, response, db = data
    user, project, question = seed()
    row = response(question)

    result = notify.schedule_feedback_notification(
        response_id=row.id,
        project_id=project.id,
        owner_id=user.id,
        created_at=row.created_at,
    )

    assert result["status"] == "queued"
    assert result["kind"] == "first_response"
    notifications = _rows(db, MakerNotification, project.id)
    assert len(notifications) == 1
    assert notifications[0].response_count == 1
    assert notifications[0].status == "pending"
    assert notifications[0].idempotency_key
    assert len(_rows(db, MakerFeedbackEvent, project.id)) == 1

    queued = _rows(db, AnalyticsEvent, project.id)
    assert [e.event_name for e in queued] == ["feedback_notification_queued"]


def test_later_feedback_is_grouped_into_one_24_hour_digest(data):
    seed, response, db = data
    user, project, question = seed()
    first = response(question)
    first_result = notify.schedule_feedback_notification(
        response_id=first.id, project_id=project.id, owner_id=user.id,
        created_at=first.created_at,
    )
    _mark_sent(db, first_result["notification_id"])

    second = response(question, suggestion="second private note")
    third = response(question, suggestion="third private note")
    notify.schedule_feedback_notification(
        response_id=second.id, project_id=project.id, owner_id=user.id,
        created_at=second.created_at,
    )
    notify.schedule_feedback_notification(
        response_id=third.id, project_id=project.id, owner_id=user.id,
        created_at=third.created_at,
    )

    digests = [
        n for n in _rows(db, MakerNotification, project.id)
        if n.kind == "digest"
    ]
    assert len(digests) == 1
    assert digests[0].response_count == 2
    assert digests[0].dedup_key == f"digest:{project.id}:pending"
    assert _utc(digests[0].scheduled_for) > datetime.now(timezone.utc) + timedelta(hours=23)
    linked = _rows(db, MakerFeedbackEvent, project.id)
    assert sum(1 for e in linked if e.notification_id == digests[0].id) == 2


def test_duplicate_response_does_not_create_duplicate_event(data):
    seed, response, db = data
    user, project, question = seed()
    row = response(question)
    kwargs = dict(
        response_id=row.id, project_id=project.id, owner_id=user.id,
        created_at=row.created_at,
    )
    assert notify.schedule_feedback_notification(**kwargs)["status"] == "queued"
    assert notify.schedule_feedback_notification(**kwargs)["status"] == "duplicate"
    assert len(_rows(db, MakerFeedbackEvent, project.id)) == 1
    assert len(_rows(db, MakerNotification, project.id)) == 1


def test_concurrent_feedback_never_creates_duplicate_first_notification(data, monkeypatch):
    seed, response, db = data
    user, project, question = seed()
    monkeypatch.setattr(notify, "FIRST_NOTIFICATION_DELAY", timedelta(0))
    rows = [response(question) for _ in range(4)]
    # Capture primitive values before spawning threads. ORM instances are bound
    # to the fixture session and must not be dereferenced from worker threads.
    kwargs_list = [
        dict(
            response_id=row.id, project_id=project.id, owner_id=user.id,
            created_at=row.created_at,
        )
        for row in rows
    ]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(
            lambda kwargs: notify.schedule_feedback_notification(**kwargs),
            kwargs_list,
        ))
    # SQLite can serialize a concurrent writer; retry any isolated lock failure
    # so the assertion checks dedup rather than driver timing.
    for kwargs, result in zip(kwargs_list, results):
        if result.get("status") == "error":
            notify.schedule_feedback_notification(**kwargs)

    assert len(_rows(db, MakerNotification, project.id)) == 1
    assert len(_rows(db, MakerFeedbackEvent, project.id)) == 4
    assert _rows(db, MakerNotification, project.id)[0].response_count == 4


def test_historical_feedback_is_read_and_never_emailed(data):
    seed, response, db = data
    user, project, question = seed()
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    response(question, suggestion="historical private note", created_at=old)

    assert notify.unread_count(db, project.id, user.id) == 0
    assert _rows(db, MakerNotification, project.id) == []

    new = response(question)
    result = notify.schedule_feedback_notification(
        response_id=new.id, project_id=project.id, owner_id=user.id,
        created_at=new.created_at,
    )
    assert result["kind"] == "first_response"
    notifications = _rows(db, MakerNotification, project.id)
    assert len(notifications) == 1
    assert notifications[0].response_count == 1


def test_digest_respects_disabled_digest_preference(data):
    seed, response, db = data
    user, project, question = seed()
    first = response(question)
    first_result = notify.schedule_feedback_notification(
        response_id=first.id, project_id=project.id, owner_id=user.id,
        created_at=first.created_at,
    )
    _mark_sent(db, first_result["notification_id"])
    pref = db.query(MakerNotificationPreference).filter_by(user_id=user.id).one()
    pref.digest_enabled = False
    db.commit()

    later = response(question)
    result = notify.schedule_feedback_notification(
        response_id=later.id, project_id=project.id, owner_id=user.id,
        created_at=later.created_at,
    )
    assert result["status"] == "skipped"
    assert len([n for n in _rows(db, MakerNotification, project.id) if n.kind == "digest"]) == 0
    # No email is queued, but both responses remain unread for the maker.
    assert notify.unread_count(db, project.id, user.id) == 2


def test_github_only_maker_without_email_is_gracefully_excluded(data):
    seed, response, db = data
    user, project, question = seed(email=None)
    row = response(question)
    result = notify.schedule_feedback_notification(
        response_id=row.id, project_id=project.id, owner_id=user.id,
        created_at=row.created_at,
    )
    assert result["status"] == "skipped"
    assert _rows(db, MakerNotification, project.id) == []
    assert len(_rows(db, MakerFeedbackEvent, project.id)) == 1


def test_global_switch_tracks_unread_without_queuing_or_backlog(data, monkeypatch):
    """A staged rollout must not build pending emails for real makers."""
    seed, response, db = data
    user, project, question = seed()
    monkeypatch.setattr(notify.settings, "FEEDBACK_NOTIFICATIONS_ENABLED", False)

    first = response(question)
    assert notify.schedule_feedback_notification(
        response_id=first.id, project_id=project.id, owner_id=user.id,
        created_at=first.created_at,
    )["status"] == "disabled"
    assert _rows(db, MakerNotification, project.id) == []
    # The dashboard still marks this feedback unread.
    assert notify.unread_count(db, project.id, user.id) == 1
    assert _rows(db, MakerFeedbackEvent, project.id)[0].notified_at is not None

    monkeypatch.setattr(notify.settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)
    second = response(question)
    result = notify.schedule_feedback_notification(
        response_id=second.id, project_id=project.id, owner_id=user.id,
        created_at=second.created_at,
    )
    assert result["status"] == "queued"
    assert result["kind"] == "digest"
    notifications = _rows(db, MakerNotification, project.id)
    assert len(notifications) == 1
    assert notifications[0].response_count == 1


def test_claim_leases_due_row_and_reclaims_expired_lease(data):
    """A guarded UPDATE prevents a second instance from double-claiming work."""
    seed, response, db = data
    user, project, question = seed()
    row = response(question)
    notify.schedule_feedback_notification(
        response_id=row.id, project_id=project.id, owner_id=user.id,
        created_at=row.created_at,
    )
    notification = _rows(db, MakerNotification, project.id)[0]
    notification.scheduled_for = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()

    assert notify.claim_due_notifications() == [notification.id]
    assert notify.claim_due_notifications() == []

    # A crashed worker's lease eventually expires and the row is reclaimable.
    notification.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    assert notify.claim_due_notifications() == [notification.id]


def test_dispatch_sends_and_marks_linked_events_notified(data, monkeypatch):
    seed, response, db = data
    user, project, question = seed(title="反馈 <Project> & Co")
    row = response(question, suggestion="never include this text")
    notify.schedule_feedback_notification(
        response_id=row.id, project_id=project.id, owner_id=user.id,
        created_at=row.created_at,
    )
    notification = _rows(db, MakerNotification, project.id)[0]
    notification.scheduled_for = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()

    sent_calls = []

    async def fake_send(**kwargs):
        sent_calls.append(kwargs)
        return True, None

    _configure_provider(monkeypatch, fake_send)
    result = asyncio.run(notify.dispatch_due_notifications())
    assert result["sent"] == 1

    db.expire_all()
    notification = db.get(MakerNotification, notification.id)
    assert notification.status == "sent"
    assert notification.attempts == 1
    assert notification.sent_at is not None
    event = _rows(db, MakerFeedbackEvent, project.id)[0]
    assert event.notified_at is not None

    call = sent_calls[0]
    assert call["to_email"] == "maker@example.com"
    assert call["project_title"] == "反馈 <Project> & Co"
    assert "never include this text" not in repr(call)
    assert call["kind"] == "first_response"
    assert len(call["idempotency_key"]) > 10

    db.expire_all()
    events = _rows(db, AnalyticsEvent, project.id)
    assert sorted(e.event_name for e in events) == [
        "feedback_notification_queued",
        "feedback_notification_sent",
    ]
    for event in events:
        assert isinstance(event.visitor_id, str) and len(event.visitor_id) == 32


def test_provider_failure_retries_then_succeeds_without_duplicate_analytics(data, monkeypatch):
    seed, response, db = data
    user, project, question = seed()
    row = response(question)
    notify.schedule_feedback_notification(
        response_id=row.id, project_id=project.id, owner_id=user.id,
        created_at=row.created_at,
    )
    notification = _rows(db, MakerNotification, project.id)[0]
    notification.scheduled_for = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()

    outcomes = [(False, "provider_error"), (True, None)]
    calls = []

    async def fake_send(**kwargs):
        calls.append(kwargs)
        return outcomes.pop(0)

    _configure_provider(monkeypatch, fake_send)
    asyncio.run(notify.dispatch_due_notifications())

    db.expire_all()
    notification = db.get(MakerNotification, notification.id)
    assert notification.status == "pending"
    assert notification.attempts == 1
    assert notification.last_error_code == "provider_error"
    assert _utc(notification.next_attempt_at) > datetime.now(timezone.utc)
    assert notification.idempotency_key == calls[0]["idempotency_key"]

    notification.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    asyncio.run(notify.dispatch_due_notifications())

    db.expire_all()
    notification = db.get(MakerNotification, notification.id)
    assert notification.status == "sent"
    assert notification.attempts == 2
    attempts = db.query(MakerNotificationAttempt).filter_by(notification_id=notification.id).all()
    assert [a.attempt_number for a in attempts] == [1, 2]
    assert [a.status for a in attempts] == ["failed", "sent"]

    db.expire_all()
    names = [e.event_name for e in _rows(db, AnalyticsEvent, project.id)]
    assert names.count("feedback_notification_queued") == 1
    assert names.count("feedback_notification_sent") == 1
    assert "feedback_notification_failed" not in names


def test_dead_letter_records_failure_once_and_stops_retrying(data, monkeypatch):
    seed, response, db = data
    user, project, question = seed()
    row = response(question)
    notify.schedule_feedback_notification(
        response_id=row.id, project_id=project.id, owner_id=user.id,
        created_at=row.created_at,
    )
    notification = _rows(db, MakerNotification, project.id)[0]
    notification.scheduled_for = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    monkeypatch.setattr(notify.settings, "NOTIFICATION_MAX_ATTEMPTS", 1)

    async def always_fail(**kwargs):
        return False, "provider_error"

    _configure_provider(monkeypatch, always_fail)
    first = asyncio.run(notify.dispatch_due_notifications())
    second = asyncio.run(notify.dispatch_due_notifications())

    assert first["failed"] == 1
    assert second["claimed"] == 0
    db.expire_all()
    notification = db.get(MakerNotification, notification.id)
    assert notification.status == "dead"
    assert notification.attempts == 1
    names = [e.event_name for e in _rows(db, AnalyticsEvent, project.id)]
    assert names.count("feedback_notification_failed") == 1


def test_unconfigured_sender_does_not_dead_letter_queued_work(data, monkeypatch):
    seed, response, db = data
    user, project, question = seed()
    row = response(question)
    notify.schedule_feedback_notification(
        response_id=row.id, project_id=project.id, owner_id=user.id,
        created_at=row.created_at,
    )
    notification = _rows(db, MakerNotification, project.id)[0]
    notification.scheduled_for = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()

    monkeypatch.setattr(notify.settings, "RESEND_API_KEY", "")
    monkeypatch.setattr(notify.settings, "NOTIFICATIONS_EMAIL_FROM", "")
    result = asyncio.run(notify.dispatch_due_notifications())

    assert result["skipped"] == 1
    db.expire_all()
    notification = db.get(MakerNotification, notification.id)
    assert notification.status == "pending"
    assert notification.attempts == 0


def test_notification_failure_never_fails_feedback_submission(auth_client, monkeypatch, data):
    seed, response, db = data
    _owner, project, question = seed(email="owner@example.com")
    auth_client.post  # touch fixture client

    def explode(**kwargs):
        raise RuntimeError("scheduler exploded")

    monkeypatch.setattr(routes_responses, "schedule_feedback_notification", explode)
    payload = {
        "clarity": "very_clear",
        "would_use": "yes",
        "suggestion": "private reviewer text",
    }
    response = auth_client.post(f"/api/projects/{project.id}/responses", json=payload)
    assert response.status_code == 201


def test_analytics_rows_never_contain_email_token_or_private_feedback(data):
    seed, response, db = data
    user, project, question = seed(email="sensitive-person@example.com")
    row = response(question, suggestion="EXTREMELY_PRIVATE_FEEDBACK_TEXT")
    notify.schedule_feedback_notification(
        response_id=row.id, project_id=project.id, owner_id=user.id,
        created_at=row.created_at,
    )
    # track_event itself only accepts these four dimensions; assert the schema
    # has nowhere else for sensitive content to hide.
    # event_key holds a SHA-256 digest of a random retry key, never caller text (#272).
    columns = {c.name for c in AnalyticsEvent.__table__.columns}
    assert columns == {"id", "event_name", "visitor_id", "user_id", "project_id", "created_at", "event_key"}
    for event in _rows(db, AnalyticsEvent, project.id):
        blob = f"{event.event_name}|{event.visitor_id}"
        assert "sensitive-person@example.com" not in blob
        assert "EXTREMELY_PRIVATE_FEEDBACK_TEXT" not in blob
