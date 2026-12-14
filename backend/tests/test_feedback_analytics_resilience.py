"""Feedback survives when analytics storage does not (Phase 0.1).

``first_feedback_received`` is authoritative, but it is a side effect of a
feedback submission -- it must never decide whether that submission survives.
These tests pin the transaction boundary:

* an analytics failure at the route boundary still returns 201 and stores the
  response,
* a failing analytics insert inside the helper is swallowed and logged,
* the normal path records exactly one first-feedback event, attributed to the
  maker, and a later response adds none.
"""

from fastapi.testclient import TestClient

from app.auth import get_current_user, get_current_user_optional
from app.csrf import CSRF_COOKIE_NAME, generate_csrf_token
from app.database import SessionLocal
from app.main import app
from app.models import AnalyticsEvent, Project, ProjectView, Question, Response, User


def cleanup_database():
    db = SessionLocal()
    try:
        db.query(AnalyticsEvent).delete()
        db.query(ProjectView).delete()
        db.query(Response).delete()
        db.query(Question).delete()
        db.query(Project).delete()
        db.query(User).delete()
        db.commit()
    finally:
        db.close()


def create_project(auth_client):
    payload = {
        "project_data": {
            "title": "Resilience project",
            "description": "Analytics must not break feedback",
            "url": "https://example.com",
            "image_url": None,
        },
        "question_data": {"text": "Is this clear?"},
    }
    response = auth_client.post("/api/projects/", json=payload)
    assert response.status_code == 201
    return response.json()["project"]["id"]


def guest_client():
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_current_user_optional, None)
    client = TestClient(app)
    token = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, token)
    client.headers["X-CSRF-Token"] = token
    return client


def authenticated_client(github_id, username):
    db = SessionLocal()
    user = User(github_id=github_id, username=username)
    db.add(user)
    db.commit()
    db.refresh(user)
    user_id = user.id
    db.close()

    db2 = SessionLocal()
    reviewer = db2.query(User).filter(User.id == user_id).first()
    app.dependency_overrides[get_current_user] = lambda: reviewer
    app.dependency_overrides[get_current_user_optional] = lambda: reviewer
    client = TestClient(app)
    token = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, token)
    client.headers["X-CSRF-Token"] = token
    return client, user_id


def counts(project_id):
    db = SessionLocal()
    try:
        question = db.query(Question).filter(Question.project_id == project_id).first()
        project = db.query(Project).filter(Project.id == project_id).first()
        return {
            "responses": db.query(Response).filter(Response.question_id == question.id).count(),
            "first_feedback_events": db.query(AnalyticsEvent).filter(
                AnalyticsEvent.project_id == project_id,
                AnalyticsEvent.event_name == "first_feedback_received",
            ).count(),
            "feedback_count": project.feedback_count,
            "owner_id": project.owner_id,
        }
    finally:
        db.close()


def test_analytics_failure_at_route_boundary_does_not_lose_feedback(auth_client, monkeypatch):
    """Even an exception from the analytics helper cannot undo the response."""
    cleanup_database()
    try:
        project_id = create_project(auth_client)

        def boom(*args, **kwargs):
            raise RuntimeError("analytics storage unavailable")

        monkeypatch.setattr("app.routes_responses.record_first_feedback_event", boom)

        response = guest_client().post(
            f"/api/projects/{project_id}/responses",
            json={"clarity": "very_clear", "would_use": "yes", "suggestion": "Keep it"},
        )

        assert response.status_code == 201
        state = counts(project_id)
        assert state["responses"] == 1
        assert state["feedback_count"] == 1
    finally:
        cleanup_database()


def test_a_failing_analytics_insert_is_swallowed(auth_client, monkeypatch):
    """The helper logs and returns False instead of raising into the request."""
    cleanup_database()
    try:
        project_id = create_project(auth_client)

        def failing_track_event(*args, **kwargs):
            raise RuntimeError("analytics insert failed")

        monkeypatch.setattr("app.analytics.track_event", failing_track_event)

        response = guest_client().post(
            f"/api/projects/{project_id}/responses",
            json={"clarity": "confusing", "would_use": "no"},
        )

        assert response.status_code == 201
        state = counts(project_id)
        assert state["responses"] == 1
        assert state["feedback_count"] == 1
        assert state["first_feedback_events"] == 0
    finally:
        cleanup_database()


def test_first_feedback_event_is_recorded_once_after_the_response_commit(auth_client, monkeypatch):
    """The normal path still records the authoritative event, exactly once."""
    cleanup_database()
    try:
        project_id = create_project(auth_client)
        owner_id = counts(project_id)["owner_id"]

        first = guest_client().post(
            f"/api/projects/{project_id}/responses",
            json={"clarity": "very_clear", "would_use": "yes"},
        )
        assert first.status_code == 201

        db = SessionLocal()
        try:
            events = db.query(AnalyticsEvent).filter(
                AnalyticsEvent.project_id == project_id,
                AnalyticsEvent.event_name == "first_feedback_received",
            ).all()
            assert len(events) == 1
            assert events[0].user_id == owner_id
            assert events[0].visitor_id != ""
        finally:
            db.close()

        # A later response updates the counter but adds no second first-event.
        second, _ = authenticated_client(222222, "second_reviewer")
        later = second.post(
            f"/api/projects/{project_id}/responses",
            json={"clarity": "mostly_clear", "would_use": "maybe"},
        )
        assert later.status_code == 201

        state = counts(project_id)
        assert state["responses"] == 2
        assert state["feedback_count"] == 2
        assert state["first_feedback_events"] == 1
    finally:
        cleanup_database()
