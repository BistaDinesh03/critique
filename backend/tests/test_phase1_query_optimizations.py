"""Regression tests for Phase 1 query reductions (behavior preserved).

These pin both the user-visible behavior and the reduced SQL round trips:
- public analytics tracking validates a project once, not twice;
- digest eligibility counts events in one query instead of N+1;
- mark-read updates unread rows in one statement and preserves event names;
- /api/stats loads the four counters in one statement.
"""

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.analytics import track_event
from app.database import SessionLocal, engine
from app.main import app
from app.models import (
    AnalyticsEvent,
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationAttempt,
    Project,
    Question,
    Response,
    User,
)
from app.notifications import _eligible_count_for_digest, mark_feedback_read
from app.routes_stats import clear_stats_cache


@pytest.fixture
def sql_log():
    captured = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        captured.append(" ".join(statement.split()))

    event.listen(engine, "before_cursor_execute", _record)
    try:
        yield captured
    finally:
        event.remove(engine, "before_cursor_execute", _record)


def _seed_project(db, prefix="phase1"):
    suffix = uuid.uuid4().hex[:12]
    owner = User(username=f"{prefix}_{suffix}")
    db.add(owner)
    db.flush()
    project = Project(title=f"Phase1 {suffix}", owner_id=owner.id)
    db.add(project)
    db.flush()
    question = Question(text="Is this clear?", project_id=project.id)
    db.add(question)
    db.flush()
    return owner, project, question


def _add_response(db, question):
    response = Response(
        question_id=question.id,
        clarity="very_clear",
        would_use="yes",
        ip_hash="a" * 64,
    )
    db.add(response)
    db.flush()
    return response


def _add_notification(db, owner, project, status, suffix):
    now = datetime.now(timezone.utc)
    notification = MakerNotification(
        owner_id=owner.id,
        project_id=project.id,
        kind="digest",
        response_count=1,
        window_start=now,
        dedup_key=f"phase1:{project.id}:{suffix}",
        idempotency_key=f"phase1-{uuid.uuid4().hex}",
        scheduled_for=now,
        status=status,
    )
    db.add(notification)
    db.flush()
    return notification


def _cleanup(project_id, owner_id):
    db = SessionLocal()
    try:
        notification_ids = [
            row[0]
            for row in db.query(MakerNotification.id)
            .filter(MakerNotification.project_id == project_id)
            .all()
        ]
        if notification_ids:
            db.query(MakerNotificationAttempt).filter(
                MakerNotificationAttempt.notification_id.in_(notification_ids)
            ).delete(synchronize_session=False)
        db.query(AnalyticsEvent).filter(
            AnalyticsEvent.project_id == project_id
        ).delete(synchronize_session=False)
        db.query(MakerFeedbackEvent).filter(
            MakerFeedbackEvent.project_id == project_id
        ).delete(synchronize_session=False)
        db.query(MakerNotification).filter(
            MakerNotification.project_id == project_id
        ).delete(synchronize_session=False)
        question_ids = [
            row[0]
            for row in db.query(Question.id)
            .filter(Question.project_id == project_id)
            .all()
        ]
        if question_ids:
            db.query(Response).filter(
                Response.question_id.in_(question_ids)
            ).delete(synchronize_session=False)
        db.query(Question).filter(Question.project_id == project_id).delete(
            synchronize_session=False
        )
        db.query(Project).filter(Project.id == project_id).delete(
            synchronize_session=False
        )
        db.query(User).filter(User.id == owner_id).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _project_selects(statements):
    return [
        stmt
        for stmt in statements
        if stmt.lower().startswith("select") and "from projects" in stmt.lower()
    ]


def test_public_track_validates_valid_project_once_and_stores_event(sql_log):
    db = SessionLocal()
    try:
        owner, project, _ = _seed_project(db)
        owner_id, project_id = owner.id, project.id
        db.commit()
    finally:
        db.close()

    try:
        client = TestClient(app)
        key = uuid.uuid4().hex
        sql_log.clear()
        response = client.post(
            f"/api/analytics/track?event_name=feedback_submit"
            f"&project_id={project_id}&event_key={key}"
        )
        assert response.status_code == 200
        assert response.json() == {"ok": True}
        assert len(_project_selects(sql_log)) == 1

        db = SessionLocal()
        try:
            stored = (
                db.query(AnalyticsEvent)
                .filter(AnalyticsEvent.project_id == project_id)
                .all()
            )
            assert len(stored) == 1
            assert stored[0].event_name == "feedback_submit"
        finally:
            db.close()
    finally:
        _cleanup(project_id, owner_id)


def test_public_track_unknown_project_still_returns_ok_false_with_one_check(sql_log):
    client = TestClient(app)
    response = client.post(
        f"/api/analytics/track?event_name=feedback_submit"
        f"&project_id=999999999&event_key={uuid.uuid4().hex}"
    )
    assert response.status_code == 200
    assert response.json() == {"ok": False}
    assert len(_project_selects(sql_log)) == 1


def test_internal_track_event_still_rejects_unknown_project_by_default():
    db = SessionLocal()
    try:
        assert (
            track_event(
                db=db,
                event_name="project_published",
                visitor_id=uuid.uuid4().hex,
                project_id=999999999,
            )
            is False
        )
    finally:
        db.close()


def test_eligible_count_for_digest_matches_semantics_in_one_query(sql_log):
    db = SessionLocal()
    try:
        owner, project, question = _seed_project(db, "digest")
        owner_id, project_id = owner.id, project.id
        pending = _add_notification(db, owner, project, "pending", "pending")
        processing = _add_notification(db, owner, project, "processing", "processing")
        sent = _add_notification(db, owner, project, "sent", "sent")
        now = datetime.now(timezone.utc)

        def add_event(notification_id, notified_at=None):
            response = _add_response(db, question)
            db.add(
                MakerFeedbackEvent(
                    response_id=response.id,
                    project_id=project.id,
                    owner_id=owner.id,
                    notification_id=notification_id,
                    created_at=now,
                    notified_at=notified_at,
                )
            )

        add_event(None)
        add_event(pending.id)
        add_event(processing.id)
        add_event(sent.id)
        add_event(None, notified_at=now)
        owner_id, project_id = owner.id, project.id
        db.commit()

        # Fresh session so no pending flush work is counted as a query.
        check_db = SessionLocal()
        try:
            sql_log.clear()
            assert _eligible_count_for_digest(check_db, project_id) == 2
        finally:
            check_db.close()
        assert len(sql_log) == 1
        assert "maker_feedback_events" in sql_log[0].lower()
        assert "maker_notifications" in sql_log[0].lower()
    finally:
        db.close()
        _cleanup(project_id, owner_id)


def test_mark_feedback_read_bulk_updates_and_preserves_events(sql_log):
    db = SessionLocal()
    try:
        owner, project, question = _seed_project(db, "markread")
        owner_id, project_id = owner.id, project.id
        now = datetime.now(timezone.utc)
        for _ in range(3):
            response = _add_response(db, question)
            db.add(
                MakerFeedbackEvent(
                    response_id=response.id,
                    project_id=project.id,
                    owner_id=owner.id,
                    created_at=now,
                )
            )
        db.commit()

        sql_log.clear()
        result = mark_feedback_read(db, project_id, owner_id)
        assert result == {
            "marked_read": 3,
            "unread_count": 0,
            "event_name": "maker_feedback_viewed",
        }
        lower_log = [stmt.lower() for stmt in sql_log]
        assert len(
            [
                stmt
                for stmt in lower_log
                if stmt.startswith("select") and "from maker_feedback_events" in stmt
            ]
        ) == 1
        assert len(
            [
                stmt
                for stmt in lower_log
                if stmt.startswith("update maker_feedback_events")
            ]
        ) == 1

        db.expire_all()
        assert (
            db.query(MakerFeedbackEvent)
            .filter(MakerFeedbackEvent.project_id == project_id)
            .filter(MakerFeedbackEvent.read_at.is_(None))
            .count()
            == 0
        )
        names = [
            row[0]
            for row in db.query(AnalyticsEvent.event_name)
            .filter(AnalyticsEvent.project_id == project_id)
            .all()
        ]
        assert names == ["maker_feedback_viewed"]

        # A later unread event changes the event name; an empty call is a no-op.
        response = _add_response(db, question)
        db.add(
            MakerFeedbackEvent(
                response_id=response.id,
                project_id=project.id,
                owner_id=owner.id,
                created_at=now,
            )
        )
        db.commit()
        assert mark_feedback_read(db, project_id, owner_id) == {
            "marked_read": 1,
            "unread_count": 0,
            "event_name": "maker_returned_to_feedback",
        }
        assert mark_feedback_read(db, project_id, owner_id) == {
            "marked_read": 0,
            "unread_count": 0,
            "event_name": None,
        }
        names = [
            row[0]
            for row in db.query(AnalyticsEvent.event_name)
            .filter(AnalyticsEvent.project_id == project_id)
            .order_by(AnalyticsEvent.id.asc())
            .all()
        ]
        assert names == ["maker_feedback_viewed", "maker_returned_to_feedback"]
    finally:
        db.close()
        _cleanup(project_id, owner_id)


def test_mark_feedback_read_preserves_ownership_check():
    db = SessionLocal()
    try:
        owner, project, _ = _seed_project(db, "perm")
        other = User(username=f"other_{uuid.uuid4().hex[:12]}")
        db.add(other)
        db.commit()
        owner_id, project_id, other_id = owner.id, project.id, other.id
        try:
            with pytest.raises(PermissionError):
                mark_feedback_read(db, project_id, other_id)
        finally:
            db.query(User).filter(User.id == other_id).delete()
            db.commit()
    finally:
        db.close()
        _cleanup(project_id, owner_id)


def test_stats_counts_use_one_sql_statement_and_preserve_response_shape(sql_log):
    clear_stats_cache()
    client = TestClient(app)
    try:
        sql_log.clear()
        response = client.get("/api/stats")
        assert response.status_code == 200
        data = response.json()
        assert set(data) == {
            "total_builders",
            "total_projects",
            "total_questions",
            "total_responses",
            "builders",
            "public_members",
        }
        for key in (
            "total_builders",
            "total_projects",
            "total_questions",
            "total_responses",
        ):
            assert isinstance(data[key], int)
        count_statements = [
            stmt for stmt in sql_log if "count(" in stmt.lower()
        ]
        assert len(count_statements) == 1
    finally:
        clear_stats_cache()
