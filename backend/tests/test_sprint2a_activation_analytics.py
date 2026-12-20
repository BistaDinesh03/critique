import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.analytics import VISITOR_COOKIE_NAME
from app.auth import create_session_token, get_current_user
from app.csrf import CSRF_COOKIE_NAME
from app.database import SessionLocal
from app.main import app
from app.models import AnalyticsEvent, Project, Question, Response, User


@pytest.fixture
def client():
    app.dependency_overrides.clear()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _cleanup_user(user_id):
    db = SessionLocal()
    try:
        from app.models import MakerFeedbackEvent, MakerNotification, MakerNotificationAttempt
        db.query(AnalyticsEvent).filter(AnalyticsEvent.user_id == user_id).delete(synchronize_session=False)
        project_ids = [p.id for p in db.query(Project.id).filter(Project.owner_id == user_id).all()]
        if project_ids:
            db.query(AnalyticsEvent).filter(AnalyticsEvent.project_id.in_(project_ids)).delete(synchronize_session=False)
            notif_ids = [n.id for n in db.query(MakerNotification.id).filter(MakerNotification.project_id.in_(project_ids)).all()]
            if notif_ids:
                db.query(MakerNotificationAttempt).filter(MakerNotificationAttempt.notification_id.in_(notif_ids)).delete(synchronize_session=False)
            db.query(MakerFeedbackEvent).filter(MakerFeedbackEvent.project_id.in_(project_ids)).delete(synchronize_session=False)
            db.query(MakerNotification).filter(MakerNotification.project_id.in_(project_ids)).delete(synchronize_session=False)
            qids = [q.id for q in db.query(Question.id).filter(Question.project_id.in_(project_ids)).all()]
            if qids:
                db.query(Response).filter(Response.question_id.in_(qids)).delete(synchronize_session=False)
            db.query(Question).filter(Question.project_id.in_(project_ids)).delete(synchronize_session=False)
            db.query(Project).filter(Project.id.in_(project_ids)).delete(synchronize_session=False)
        db.query(MakerFeedbackEvent).filter(MakerFeedbackEvent.owner_id == user_id).delete(synchronize_session=False)
        db.query(MakerNotification).filter(MakerNotification.owner_id == user_id).delete(synchronize_session=False)
        db.query(Response).filter(Response.user_id == user_id).delete(synchronize_session=False)
        db.query(User).filter(User.id == user_id).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _make_user(prefix="s2a"):
    db = SessionLocal()
    try:
        u = User(
            username=f"{prefix}_{uuid.uuid4().hex[:10]}",
            email=f"{prefix}_{uuid.uuid4().hex[:10]}@example.com",
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        return u.id, u.username
    finally:
        db.close()


def _auth_client(user_id):
    c = TestClient(app)
    with SessionLocal() as db:
        token = create_session_token(db, user_id)
    c.cookies.set("critique_session", token)
    c.cookies.set(CSRF_COOKIE_NAME, "test-csrf")
    c.headers["X-CSRF-Token"] = "test-csrf"
    c.cookies.set(VISITOR_COOKIE_NAME, uuid.uuid4().hex)
    return c


def _project_payload():
    return {
        "project_data": {"title": "Sprint2A project", "description": "desc"},
        "question_data": {"text": "What do you think?"},
    }


def test_project_create_attempt_emitted_on_submit():
    # Client-side attempt event is emitted through analytics endpoint on submit.
    # This verifies the allowlist/event pipeline accepts it.
    client = TestClient(app)
    r = client.post("/api/analytics/track?event_name=project_create_attempt")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_project_published_recorded_server_side_on_success():
    user_id, _ = _make_user()
    c = _auth_client(user_id)
    try:
        r = c.post("/api/projects/", json=_project_payload())
        assert r.status_code == 201
        project_id = r.json()["project"]["id"]

        db = SessionLocal()
        try:
            events = db.query(AnalyticsEvent).filter(
                AnalyticsEvent.user_id == user_id,
                AnalyticsEvent.project_id == project_id,
                AnalyticsEvent.event_name == "project_published",
            ).all()
            assert len(events) == 1
        finally:
            db.close()
    finally:
        c.close()
        _cleanup_user(user_id)


def test_failed_project_create_does_not_record_published():
    user_id, _ = _make_user()
    c = _auth_client(user_id)
    try:
        bad = {"project_data": {"title": ""}, "question_data": {"text": "Q?"}}
        r = c.post("/api/projects/", json=bad)
        assert r.status_code in (400, 422)

        db = SessionLocal()
        try:
            count = db.query(AnalyticsEvent).filter(
                AnalyticsEvent.user_id == user_id,
                AnalyticsEvent.event_name == "project_published",
            ).count()
            assert count == 0
        finally:
            db.close()
    finally:
        c.close()
        _cleanup_user(user_id)


@pytest.mark.parametrize("event_name", [
    "project_create_validation_failed",
    "project_create_rate_limited",
    "project_create_unauthorized",
    "project_create_forbidden",
    "project_create_server_error",
    "project_create_network_error",
])
def test_project_create_reason_events_accepted(event_name):
    client = TestClient(app)
    r = client.post(f"/api/analytics/track?event_name={event_name}")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_dashboard_includes_activation_and_maker_cycle_fields(client):
    user_id, username = _make_user("owner")
    try:
        app.dependency_overrides[get_current_user] = lambda: SessionLocal().query(User).filter(User.id == user_id).first()
        # Make owner allowed by monkeypatching dashboard owner list through env/config is hard;
        # instead call route directly with dependency override and patch OWNER_USERNAMES.
        from app import routes_analytics_dashboard as dash
        original = dash.OWNER_USERNAMES
        dash.OWNER_USERNAMES = [username]
        try:
            r = client.get("/api/analytics/dashboard")
            assert r.status_code == 200
            data = r.json()
            totals = data["totals"]
            ratios = data["event_ratios"]
            for k in [
                "project_create_attempts", "project_published", "project_create_validation_failed",
                "project_create_rate_limited", "project_create_unauthorized", "project_create_forbidden",
                "project_create_server_error", "project_create_network_error", "project_create_recorded_failures",
                "first_feedback_received", "maker_feedback_viewed", "maker_returned_to_feedback",
                "feedback_notification_queued", "feedback_notification_sent", "feedback_notification_failed",
            ]:
                assert k in totals
            for k in [
                "project_published_per_project_create_attempt",
                "project_create_failures_per_project_create_attempt",
                "first_feedback_received_per_project_published",
                "maker_feedback_viewed_per_first_feedback_received",
                "maker_returned_to_feedback_per_maker_feedback_viewed",
            ]:
                assert k in ratios
            assert "event counts" in data["labels"]["event_ratios"].lower()
            assert "project_published" in data["labels"]
        finally:
            dash.OWNER_USERNAMES = original
    finally:
        app.dependency_overrides.clear()
        _cleanup_user(user_id)


def test_dashboard_activation_date_filtering(client):
    user_id, username = _make_user("owner2")
    try:
        from app import routes_analytics_dashboard as dash
        original = dash.OWNER_USERNAMES
        dash.OWNER_USERNAMES = [username]
        app.dependency_overrides[get_current_user] = lambda: SessionLocal().query(User).filter(User.id == user_id).first()

        db = SessionLocal()
        try:
            now = datetime.now(timezone.utc)
            old = now - timedelta(days=10)
            db.add(AnalyticsEvent(event_name="project_published", visitor_id="v"*32, user_id=user_id, created_at=old.replace(tzinfo=None)))
            db.add(AnalyticsEvent(event_name="project_published", visitor_id="w"*32, user_id=user_id, created_at=now.replace(tzinfo=None)))
            db.commit()
        finally:
            db.close()

        start = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        r = client.get(f"/api/analytics/dashboard?start={start}")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["totals"]["project_published"] == 1
        dash.OWNER_USERNAMES = original
    finally:
        app.dependency_overrides.clear()
        db = SessionLocal()
        try:
            db.query(AnalyticsEvent).filter(AnalyticsEvent.user_id == user_id).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()
        _cleanup_user(user_id)


def test_legacy_project_submit_still_accepted():
    client = TestClient(app)
    r = client.post("/api/analytics/track?event_name=project_submit")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_first_feedback_received_emitted_once_for_first_response():
    owner_id, _ = _make_user("owner3")
    reviewer_id, _ = _make_user("rev3")
    owner_c = _auth_client(owner_id)
    reviewer_c = _auth_client(reviewer_id)
    try:
        pr = owner_c.post("/api/projects/", json=_project_payload())
        assert pr.status_code == 201
        project_id = pr.json()["project"]["id"]

        rr = reviewer_c.post(f"/api/projects/{project_id}/responses", json={
            "clarity": "very_clear",
            "would_use": "yes",
            "suggestion": "nice"
        })
        assert rr.status_code == 201

        db = SessionLocal()
        try:
            events = db.query(AnalyticsEvent).filter(
                AnalyticsEvent.project_id == project_id,
                AnalyticsEvent.event_name == "first_feedback_received",
            ).all()
            assert len(events) == 1
            assert events[0].user_id == owner_id
        finally:
            db.close()
    finally:
        owner_c.close(); reviewer_c.close()
        _cleanup_user(reviewer_id)
        _cleanup_user(owner_id)


def test_maker_feedback_view_and_return_events_emitted():
    # Uses notifications.mark_feedback_read which records maker events.
    from app.notifications import mark_feedback_read
    from app.models import MakerFeedbackEvent, Project as P, Question as Q, Response as R

    owner_id, _ = _make_user("owner4")
    reviewer_id, _ = _make_user("rev4")
    db = SessionLocal()
    try:
        project = P(title="T", description=None, url=None, owner_id=owner_id)
        db.add(project); db.commit(); db.refresh(project)
        q = Q(text="Q", project_id=project.id, is_active=True)
        db.add(q); db.commit(); db.refresh(q)
        r1 = R(clarity="clear", would_use="yes", suggestion=None, question_id=q.id, user_id=reviewer_id, ip_hash="h"*64)
        db.add(r1); db.commit(); db.refresh(r1)
        db.add(MakerFeedbackEvent(response_id=r1.id, project_id=project.id, owner_id=owner_id, created_at=r1.created_at))
        db.commit()

        res1 = mark_feedback_read(db, project.id, owner_id)
        assert res1["event_name"] == "maker_feedback_viewed"

        r2 = R(clarity="clear", would_use="no", suggestion=None, question_id=q.id, user_id=None, ip_hash="i"*64)
        db.add(r2); db.commit(); db.refresh(r2)
        db.add(MakerFeedbackEvent(response_id=r2.id, project_id=project.id, owner_id=owner_id, created_at=r2.created_at))
        db.commit()

        res2 = mark_feedback_read(db, project.id, owner_id)
        assert res2["event_name"] == "maker_returned_to_feedback"

        names = [e.event_name for e in db.query(AnalyticsEvent).filter(AnalyticsEvent.project_id==project.id).all()]
        assert "maker_feedback_viewed" in names
        assert "maker_returned_to_feedback" in names
    finally:
        db.close()
        _cleanup_user(reviewer_id)
        _cleanup_user(owner_id)


def test_first_feedback_received_uses_system_visitor_not_reviewer_cookie():
    owner_id, _ = _make_user("owner_attr")
    reviewer_id, _ = _make_user("rev_attr")
    owner_c = _auth_client(owner_id)
    reviewer_c = _auth_client(reviewer_id)
    try:
        pr = owner_c.post("/api/projects/", json=_project_payload())
        assert pr.status_code == 201
        project_id = pr.json()["project"]["id"]
        reviewer_visitor = reviewer_c.cookies.get(VISITOR_COOKIE_NAME)

        rr = reviewer_c.post(f"/api/projects/{project_id}/responses", json={
            "clarity": "very_clear",
            "would_use": "yes",
            "suggestion": "nice"
        })
        assert rr.status_code == 201

        db = SessionLocal()
        try:
            ev = db.query(AnalyticsEvent).filter(
                AnalyticsEvent.project_id == project_id,
                AnalyticsEvent.event_name == "first_feedback_received",
            ).first()
            assert ev is not None
            assert ev.user_id == owner_id
            assert ev.visitor_id != reviewer_visitor
            assert len(ev.visitor_id) == 32
        finally:
            db.close()
    finally:
        owner_c.close(); reviewer_c.close()
        _cleanup_user(reviewer_id)
        _cleanup_user(owner_id)


def test_concurrent_first_feedback_emits_single_first_feedback_received_event():
    import threading

    owner_id, _ = _make_user("owner_conc")
    reviewer1_id, _ = _make_user("rev_conc1")
    reviewer2_id, _ = _make_user("rev_conc2")
    owner_c = _auth_client(owner_id)
    r1_c = _auth_client(reviewer1_id)
    r2_c = _auth_client(reviewer2_id)
    try:
        pr = owner_c.post("/api/projects/", json=_project_payload())
        assert pr.status_code == 201
        project_id = pr.json()["project"]["id"]

        results = {}

        def submit(c, key, suggestion):
            results[key] = c.post(f"/api/projects/{project_id}/responses", json={
                "clarity": "very_clear",
                "would_use": "yes",
                "suggestion": suggestion,
            })

        t1 = threading.Thread(target=submit, args=(r1_c, "r1", "a"))
        t2 = threading.Thread(target=submit, args=(r2_c, "r2", "b"))
        t1.start(); t2.start(); t1.join(); t2.join()

        codes = sorted([results["r1"].status_code, results["r2"].status_code])
        assert codes == [201, 201]

        db = SessionLocal()
        try:
            events = db.query(AnalyticsEvent).filter(
                AnalyticsEvent.project_id == project_id,
                AnalyticsEvent.event_name == "first_feedback_received",
            ).all()
            assert len(events) == 1
        finally:
            db.close()
    finally:
        owner_c.close(); r1_c.close(); r2_c.close()
        _cleanup_user(reviewer1_id)
        _cleanup_user(reviewer2_id)
        _cleanup_user(owner_id)
