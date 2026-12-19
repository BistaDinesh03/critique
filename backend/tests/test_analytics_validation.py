from fastapi.testclient import TestClient
from app.main import app
from app.database import SessionLocal
from app.models import AnalyticsEvent, User, Project
from app.rate_limit import reset_rate_limits
from app.routes_analytics import (
    CLIENT_TRACKABLE_EVENTS,
    SERVER_AUTHORITATIVE_EVENTS,
)


def cleanup_database():
    db = SessionLocal()
    try:
        # Delete in dependency order so foreign keys can be enforced.
        from app.models import AnalyticsEvent, ProjectView, Question, Response
        db.query(AnalyticsEvent).delete()
        db.query(ProjectView).delete()
        db.query(Response).delete()
        db.query(Question).delete()
        db.query(Project).delete()
        db.query(User).delete()
        db.commit()
    finally:
        db.close()


def test_valid_event_accepted():
    """Valid event name is accepted and recorded."""
    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)

    response = client.post("/api/analytics/track?event_name=page_view")
    assert response.status_code == 200
    assert response.json()["ok"] == True

    db = SessionLocal()
    count = db.query(AnalyticsEvent).filter(AnalyticsEvent.event_name == "page_view").count()
    db.close()
    assert count == 1
    cleanup_database()


def test_null_event_rejected():
    """Empty/null event name returns 400 and creates no row."""
    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)

    response = client.post("/api/analytics/track?event_name=")
    assert response.status_code == 400

    db = SessionLocal()
    count = db.query(AnalyticsEvent).count()
    db.close()
    assert count == 0
    cleanup_database()


def test_unknown_event_rejected():
    """Unknown event name returns 400 and creates no row."""
    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)

    response = client.post("/api/analytics/track?event_name=malicious_event")
    assert response.status_code == 400

    db = SessionLocal()
    count = db.query(AnalyticsEvent).count()
    db.close()
    assert count == 0
    cleanup_database()


def test_injection_attempt_rejected():
    """SQL injection-like strings are rejected."""
    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)

    response = client.post("/api/analytics/track?event_name='; DROP TABLE analytics_events; --")
    assert response.status_code == 400

    db = SessionLocal()
    count = db.query(AnalyticsEvent).count()
    db.close()
    assert count == 0
    cleanup_database()


def test_all_client_trackable_events_accepted():
    """Every client-trackable event is accepted and recorded exactly once."""
    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)

    for event in sorted(CLIENT_TRACKABLE_EVENTS):
        response = client.post(f"/api/analytics/track?event_name={event}")
        assert response.status_code == 200, f"Event {event} failed"
        assert response.json()["ok"] is True

    db = SessionLocal()
    count = db.query(AnalyticsEvent).count()
    db.close()
    assert count == len(CLIENT_TRACKABLE_EVENTS)
    cleanup_database()


def test_every_server_authoritative_event_rejected():
    """Server-confirmed outcomes are not writable through the public endpoint."""
    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)

    for event in sorted(SERVER_AUTHORITATIVE_EVENTS):
        response = client.post(f"/api/analytics/track?event_name={event}")
        assert response.status_code == 400, f"Event {event} was accepted"
        assert response.json()["detail"] == "Invalid event name"

    db = SessionLocal()
    count = db.query(AnalyticsEvent).count()
    db.close()
    assert count == 0
    cleanup_database()
