"""Tests for the idle notification dispatcher and database pool reaper.

All provider calls are mocked. No real email is sent and no production system
is contacted.
"""
import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app import database as db_module
from app import notifications as notify
from app.config import settings
from app.database import SessionLocal, engine
from app.main import app, lifespan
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


def _utc(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


async def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


@pytest.fixture
def notify_data():
    created = {
        "users": [],
        "projects": [],
        "questions": [],
        "responses": [],
        "notifications": [],
    }
    db = SessionLocal()

    def seed(email="maker@example.com", verified=True):
        suffix = uuid.uuid4().hex[:10]
        user = User(
            username=f"dispatch_{suffix}",
            email=email,
            email_verified_at=datetime.now(timezone.utc) if email and verified else None,
        )
        project = Project(
            title="Dispatcher test project",
            description="A test project",
            owner_id=0,
            feedback_count=0,
        )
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

    def response(question, suggestion="private text", created_at=None):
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
        created["responses"].append(row.id)
        return row

    def add_notification(
        user,
        project,
        *,
        status="pending",
        scheduled_for=None,
        next_attempt_at=None,
        kind="first_response",
        response_count=1,
    ):
        suffix = uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        row = MakerNotification(
            owner_id=user.id,
            project_id=project.id,
            kind=kind,
            response_count=response_count,
            window_start=now,
            dedup_key=f"test:{suffix}",
            idempotency_key=f"test-idem-{suffix}",
            scheduled_for=scheduled_for if scheduled_for is not None else now,
            status=status,
            attempts=0,
            next_attempt_at=next_attempt_at,
            last_error_code=None,
            queued_event_recorded=False,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        created["notifications"].append(row.id)
        return row

    yield SimpleNamespace(
        db=db,
        seed=seed,
        response=response,
        add_notification=add_notification,
    )

    db.close()
    cleanup = SessionLocal()
    try:
        notification_ids = list(created["notifications"])
        notification_ids += [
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


def _configure_fake_provider(monkeypatch, fake_send):
    monkeypatch.setattr(notify.settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)
    monkeypatch.setattr(notify.settings, "RESEND_API_KEY", "re_test_not_real")
    monkeypatch.setattr(
        notify.settings, "NOTIFICATIONS_EMAIL_FROM", "notifications@example.com"
    )
    monkeypatch.setattr(notify, "send_feedback_notification", fake_send)


def test_next_notification_due_at_uses_effective_claim_time(notify_data):
    data = notify_data
    user, project, _question = data.seed()
    now = datetime.now(timezone.utc)

    assert notify.next_notification_due_at() is None

    future = data.add_notification(
        user, project, scheduled_for=now + timedelta(minutes=10)
    )
    assert notify.next_notification_due_at() == _utc(future.scheduled_for)

    retry_at = now + timedelta(minutes=2)
    retry = data.add_notification(
        user,
        project,
        scheduled_for=now - timedelta(minutes=5),
        next_attempt_at=retry_at,
    )
    assert notify.next_notification_due_at() == _utc(retry_at)

    processing = data.add_notification(
        user,
        project,
        status="processing",
        scheduled_for=now - timedelta(minutes=6),
        next_attempt_at=now + timedelta(minutes=8),
    )
    assert notify.next_notification_due_at() == _utc(retry_at)

    retry.next_attempt_at = None
    data.db.commit()
    assert notify.next_notification_due_at() == _utc(retry.scheduled_for)

    retry.status = "skipped"
    data.db.commit()
    assert notify.next_notification_due_at() == _utc(processing.next_attempt_at)

    processing.status = "dead"
    data.db.commit()
    assert notify.next_notification_due_at() == _utc(future.scheduled_for)

    future.status = "sent"
    data.db.commit()
    assert notify.next_notification_due_at() is None


@pytest.mark.anyio
async def test_idle_dispatcher_queries_once_and_waits_until_woken(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)
    calls = []

    async def fake_dispatch(limit=notify.DISPATCH_BATCH_SIZE):
        calls.append("dispatch")
        return {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}

    def fake_next_due():
        calls.append("next")
        return None

    monkeypatch.setattr(notify, "dispatch_due_notifications", fake_dispatch)
    monkeypatch.setattr(notify, "next_notification_due_at", fake_next_due)

    task = await notify.start_notification_dispatcher()
    try:
        await asyncio.sleep(0.15)
        # One startup pass and one next-due lookup, then an indefinite wait with
        # no periodic PostgreSQL polling.
        assert calls == ["dispatch", "next"]
        assert not task.done()

        assert notify.wake_notification_dispatcher() is True
        await _wait_until(lambda: calls == ["dispatch", "next"] * 2)
        await asyncio.sleep(0.15)
        assert calls == ["dispatch", "next"] * 2
        assert not task.done()
    finally:
        await notify.stop_notification_dispatcher(task)

    assert task.done()
    assert notify._dispatcher_state is None
    assert notify.wake_notification_dispatcher() is False


@pytest.mark.anyio
async def test_new_schedule_from_worker_thread_wakes_idle_dispatcher_at_due_time(
    notify_data, monkeypatch
):
    data = notify_data
    user, project, question = data.seed()
    response = data.response(question)
    monkeypatch.setattr(notify, "FIRST_NOTIFICATION_DELAY", timedelta(seconds=0.2))

    sent = asyncio.Event()

    async def fake_send(**kwargs):
        sent.set()
        return True, None

    _configure_fake_provider(monkeypatch, fake_send)

    task = await notify.start_notification_dispatcher()
    try:
        await asyncio.sleep(0.05)
        assert not sent.is_set()

        started = time.monotonic()
        result = await asyncio.to_thread(
            notify.schedule_feedback_notification,
            response_id=response.id,
            project_id=project.id,
            owner_id=user.id,
            created_at=response.created_at,
        )
        assert result["status"] == "queued"

        await asyncio.sleep(0.05)
        assert not sent.is_set()
        await asyncio.wait_for(sent.wait(), timeout=2.0)
        elapsed = time.monotonic() - started
        assert elapsed >= 0.16
        assert elapsed < 1.5

        def delivered():
            data.db.expire_all()
            row = data.db.get(MakerNotification, result["notification_id"])
            return row is not None and row.status == "sent"

        await _wait_until(delivered)
    finally:
        await notify.stop_notification_dispatcher(task)


@pytest.mark.anyio
async def test_digest_waits_until_due_before_dispatcher_delivery(
    notify_data, monkeypatch
):
    data = notify_data
    user, project, question = data.seed()
    monkeypatch.setattr(notify, "DIGEST_WINDOW", timedelta(seconds=0.25))
    monkeypatch.setattr(notify, "FIRST_NOTIFICATION_DELAY", timedelta(0))

    first = data.response(question, suggestion="first private note")
    first_result = notify.schedule_feedback_notification(
        response_id=first.id,
        project_id=project.id,
        owner_id=user.id,
        created_at=first.created_at,
    )
    assert first_result["status"] == "queued"
    first_row = data.db.get(MakerNotification, first_result["notification_id"])
    first_row.status = "sent"
    first_row.sent_at = datetime.now(timezone.utc)
    first_row.dedup_key = f"archive:test:{first_row.id}"
    data.db.commit()

    sent = asyncio.Event()

    async def fake_send(**kwargs):
        assert kwargs["kind"] == "digest"
        sent.set()
        return True, None

    _configure_fake_provider(monkeypatch, fake_send)

    started = time.monotonic()
    later = data.response(question, suggestion="later private note")
    digest_result = notify.schedule_feedback_notification(
        response_id=later.id,
        project_id=project.id,
        owner_id=user.id,
        created_at=later.created_at,
    )
    assert digest_result["status"] == "queued"
    assert digest_result["kind"] == "digest"

    task = await notify.start_notification_dispatcher()
    try:
        await asyncio.sleep(0.05)
        assert not sent.is_set()
        await asyncio.wait_for(sent.wait(), timeout=2.0)
        elapsed = time.monotonic() - started
        assert elapsed >= 0.20
        assert elapsed < 1.5
    finally:
        await notify.stop_notification_dispatcher(task)


@pytest.mark.anyio
async def test_wake_interrupts_long_future_sleep_and_stop_is_prompt(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)
    calls = []

    async def fake_dispatch(limit=notify.DISPATCH_BATCH_SIZE):
        calls.append("dispatch")
        return {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}

    monkeypatch.setattr(notify, "dispatch_due_notifications", fake_dispatch)
    monkeypatch.setattr(
        notify,
        "next_notification_due_at",
        lambda: datetime.now(timezone.utc) + timedelta(hours=1),
    )

    task = await notify.start_notification_dispatcher()
    try:
        await _wait_until(lambda: calls == ["dispatch"])
        assert notify.wake_notification_dispatcher() is True
        await _wait_until(lambda: calls == ["dispatch", "dispatch"])
        assert not task.done()

        started = time.monotonic()
        await notify.stop_notification_dispatcher(task)
        assert time.monotonic() - started < 0.5
        assert task.done()
        assert notify._dispatcher_state is None
    finally:
        await notify.stop_notification_dispatcher(task)


@pytest.mark.anyio
async def test_multiple_dispatcher_lifecycle_events_are_isolated(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)

    async def fake_dispatch(limit=notify.DISPATCH_BATCH_SIZE):
        return {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}

    monkeypatch.setattr(notify, "dispatch_due_notifications", fake_dispatch)
    monkeypatch.setattr(notify, "next_notification_due_at", lambda: None)

    first = await notify.start_notification_dispatcher()
    duplicate = await notify.start_notification_dispatcher()
    assert duplicate is first
    assert notify._dispatcher_state.task is first

    await notify.stop_notification_dispatcher(first)
    assert first.done()
    assert notify._dispatcher_state is None
    await notify.stop_notification_dispatcher(first)

    third = await notify.start_notification_dispatcher()
    assert third is not first
    # Stopping an already-stopped old task must not clear the new lifecycle.
    await notify.stop_notification_dispatcher(first)
    assert notify._dispatcher_state is not None
    assert notify._dispatcher_state.task is third
    assert not third.done()

    third.cancel()
    with pytest.raises(asyncio.CancelledError):
        await third
    assert notify._dispatcher_state is None

    fourth = await notify.start_notification_dispatcher()
    assert fourth is not third
    await notify.stop_notification_dispatcher(fourth)
    assert fourth.done()
    assert notify._dispatcher_state is None


@pytest.mark.anyio
async def test_disabled_dispatcher_does_not_start_or_wake(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_NOTIFICATIONS_ENABLED", False)
    assert await notify.start_notification_dispatcher() is None
    assert notify._dispatcher_state is None
    assert notify.wake_notification_dispatcher() is False


@pytest.mark.anyio
async def test_dispatcher_recovers_after_dispatch_and_next_due_errors(
    monkeypatch, caplog
):
    monkeypatch.setattr(settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)
    monkeypatch.setattr(notify, "_dispatcher_retry_delay_seconds", lambda: 0.02)
    dispatch_calls = []
    next_calls = []

    async def flaky_dispatch(limit=notify.DISPATCH_BATCH_SIZE):
        dispatch_calls.append(1)
        if len(dispatch_calls) == 1:
            raise RuntimeError("database temporarily unavailable")
        return {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}

    def flaky_next_due():
        next_calls.append(1)
        if len(next_calls) == 1:
            raise RuntimeError("next due lookup failed")
        return None

    monkeypatch.setattr(notify, "dispatch_due_notifications", flaky_dispatch)
    monkeypatch.setattr(notify, "next_notification_due_at", flaky_next_due)

    with caplog.at_level(logging.ERROR, logger=notify.logger.name):
        task = await notify.start_notification_dispatcher()
        try:
            await _wait_until(
                lambda: len(dispatch_calls) >= 3 and len(next_calls) >= 2,
                timeout=2.0,
            )
            assert not task.done()
            assert notify._dispatcher_state.task is task
        finally:
            await notify.stop_notification_dispatcher(task)

    assert task.done()
    assert notify._dispatcher_state is None
    failures = [r for r in caplog.records if "iteration failed" in r.message]
    assert len(failures) == 2


@pytest.mark.anyio
async def test_lifespan_starts_and_stops_dispatcher(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_NOTIFICATIONS_ENABLED", True)

    async def fake_dispatch(limit=notify.DISPATCH_BATCH_SIZE):
        return {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}

    monkeypatch.setattr(notify, "dispatch_due_notifications", fake_dispatch)
    monkeypatch.setattr(notify, "next_notification_due_at", lambda: None)

    async with lifespan(app):
        state = notify._dispatcher_state
        assert state is not None
        assert state.task is not None
        assert not state.task.done()
        task = state.task

    assert task.done()
    assert notify._dispatcher_state is None


@pytest.mark.anyio
async def test_lifespan_skips_dispatcher_when_disabled(monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_NOTIFICATIONS_ENABLED", False)
    async with lifespan(app):
        assert notify._dispatcher_state is None
    assert notify._dispatcher_state is None


def test_preference_update_wakes_dispatcher_after_canceling_pending(notify_data, monkeypatch):
    data = notify_data
    user, project, _question = data.seed()
    pending = data.add_notification(user, project, scheduled_for=datetime.now(timezone.utc))

    from app import routes_notifications
    from app.schemas import NotificationPreferencesUpdate

    wakes = []
    monkeypatch.setattr(
        routes_notifications,
        "wake_notification_dispatcher",
        lambda: wakes.append(True),
    )

    result = routes_notifications.update_my_notification_preferences(
        NotificationPreferencesUpdate(
            feedback_emails_enabled=False, digest_enabled=True
        ),
        db=data.db,
        user=user,
        _=None,
        __=None,
    )
    assert result.feedback_emails_enabled is False
    data.db.expire_all()
    assert data.db.get(MakerNotification, pending.id).status == "skipped"
    assert wakes == [True]


def test_project_delete_wakes_dispatcher_after_removing_notifications(
    notify_data, monkeypatch
):
    data = notify_data
    user, project, _question = data.seed()
    pending = data.add_notification(user, project, scheduled_for=datetime.now(timezone.utc))
    pending_id = pending.id

    from app import routes_projects

    wakes = []
    monkeypatch.setattr(
        routes_projects,
        "wake_notification_dispatcher",
        lambda: wakes.append(True),
    )

    routes_projects.delete_project(
        project.id,
        request=None,
        db=data.db,
        user=user,
        _=None,
        __=None,
    )
    data.db.expire_all()
    assert data.db.get(MakerNotification, pending_id) is None
    assert wakes == [True]


def test_pool_idle_release_tracks_activity_and_closes_checked_in_connections(
    monkeypatch,
):
    monkeypatch.setattr(settings, "DB_POOL_IDLE_TIMEOUT_SECONDS", 240)
    with SessionLocal() as session:
        session.execute(text("SELECT 1"))
    assert db_module._pool_last_activity is not None
    last_activity = db_module._pool_last_activity

    dispose_calls = []
    original_dispose = engine.dispose

    def counted_dispose(*args, **kwargs):
        dispose_calls.append((args, kwargs))
        return original_dispose(*args, **kwargs)

    monkeypatch.setattr(engine, "dispose", counted_dispose)
    assert db_module.release_idle_pool_connections(now=last_activity + 239.9) is False
    assert dispose_calls == []
    assert engine.pool.checkedin() >= 1

    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
        last_checked_out = db_module._pool_last_activity
        # Timeout elapsed, but a checked-out connection must be left alone.
        assert (
            db_module.release_idle_pool_connections(now=last_checked_out + 1000)
            is False
        )
        assert dispose_calls == []
    assert engine.pool.checkedout() == 0

    last_idle = db_module._pool_last_activity
    # Avoid exact float equality at the 240s boundary: on platforms where
    # time.monotonic() is large, (last_idle + 240) - last_idle can round to
    # 239.99999999999994 and fail the elapsed check by one ULP.
    assert db_module.release_idle_pool_connections(now=last_idle + 240.5) is True
    assert len(dispose_calls) == 1
    assert engine.pool.checkedin() == 0
    assert db_module._pool_last_activity is None
    assert db_module.release_idle_pool_connections(now=last_idle + 1000) is False


def test_pool_idle_release_can_be_disabled_or_has_no_activity(monkeypatch):
    dispose_calls = []
    monkeypatch.setattr(
        engine, "dispose", lambda *args, **kwargs: dispose_calls.append(1)
    )

    monkeypatch.setattr(settings, "DB_POOL_IDLE_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(db_module, "_pool_last_activity", 10.0)
    assert db_module.release_idle_pool_connections(now=10_000.0) is False

    monkeypatch.setattr(settings, "DB_POOL_IDLE_TIMEOUT_SECONDS", 240)
    monkeypatch.setattr(db_module, "_pool_last_activity", None)
    assert db_module.release_idle_pool_connections(now=10_000.0) is False
    assert dispose_calls == []


@pytest.mark.anyio
async def test_pool_reaper_starts_only_for_postgresql_and_stops(monkeypatch):
    monkeypatch.setattr(settings, "DATABASE_URL", "sqlite:///critique_test.db")
    assert await db_module.start_database_pool_reaper() is None

    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql://user:pass@localhost/db")
    monkeypatch.setattr(settings, "DB_POOL_IDLE_TIMEOUT_SECONDS", 0)
    assert await db_module.start_database_pool_reaper() is None

    monkeypatch.setattr(settings, "DB_POOL_IDLE_TIMEOUT_SECONDS", 240)
    monkeypatch.setattr(db_module, "POOL_REAP_INTERVAL_SECONDS", 0.02)
    reap_calls = []
    monkeypatch.setattr(
        db_module,
        "release_idle_pool_connections",
        lambda: reap_calls.append(1) or False,
    )

    task = await db_module.start_database_pool_reaper()
    assert task is not None
    try:
        await _wait_until(lambda: len(reap_calls) >= 2, timeout=1.0)
        assert not task.done()
    finally:
        await db_module.stop_database_pool_reaper(task)
    assert task.done()
