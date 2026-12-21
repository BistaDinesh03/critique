from fastapi.testclient import TestClient
import pytest
from app.auth import get_current_user, get_current_user_optional
from app.database import SessionLocal
from app.main import app
from app.models import Project, Question, Response, User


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

def create_user_and_client(github_id, username):
    db = SessionLocal()
    user = User(github_id=github_id, username=username)
    db.add(user)
    db.commit()
    db.refresh(user)
    db.close()

    db2 = SessionLocal()
    user = db2.query(User).filter(User.id == user.id).first()

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_user_optional] = lambda: user
    client = TestClient(app)
    client.cookies.set("critique_csrf", "response_test_token")
    client.headers["X-CSRF-Token"] = "response_test_token"
    return client, user


def create_test_project(client):
    """Helper to create a test project via authenticated client."""
    payload = {
        "project_data": {
            "title": "Test Project",
            "description": "A test project",
            "url": "https://example.com",
            "image_url": None,
        },
        "question_data": {
            "text": "Is this clear?",
        },
    }
    return client.post("/api/projects/", json=payload)


def test_submit_response(auth_client):
    """Test submitting a valid response."""
    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    payload = {
        "clarity": "very_clear",
        "would_use": "yes",
        "suggestion": "Looks great!",
    }

    app.dependency_overrides.clear()
    reviewer, user = create_user_and_client(111111, "reviewer")

    response = reviewer.post(f"/api/projects/{project_id}/responses", json=payload)

    assert response.status_code == 201
    data = response.json()
    assert data["clarity"] == "very_clear"
    assert data["would_use"] == "yes"
    assert "suggestion" not in data  # suggestion is private, only visible via results endpoint
    cleanup_database()


def test_submit_response_without_suggestion(auth_client):
    """Test submitting a response with optional suggestion omitted."""
    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    payload = {
        "clarity": "confusing",
        "would_use": "no",
        "suggestion": None,
    }

    app.dependency_overrides.clear()
    reviewer, user = create_user_and_client(111111, "reviewer")

    response = reviewer.post(f"/api/projects/{project_id}/responses", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert "suggestion" not in data  # public response has no suggestion field
    cleanup_database()


def test_duplicate_response_rejected(auth_client):
    """Test that duplicate response from same user is rejected."""
    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    payload = {
        "clarity": "very_clear",
        "would_use": "yes",
        "suggestion": "First",
    }

    app.dependency_overrides.clear()
    reviewer, user = create_user_and_client(111111, "reviewer")

    response1 = reviewer.post(f"/api/projects/{project_id}/responses", json=payload)
    
    assert response1.status_code == 201

    response2 = reviewer.post(f"/api/projects/{project_id}/responses", json=payload)
    assert response2.status_code == 409
    cleanup_database()


def test_owner_cannot_submit_response_to_own_project(auth_client):
    """Owner cannot submit feedback or change project/user counters."""
    cleanup_database()

    try:
        create_resp = create_test_project(auth_client)
        assert create_resp.status_code == 201
        project_id = create_resp.json()["project"]["id"]

        db = SessionLocal()
        try:
            project = db.query(Project).filter(
                Project.id == project_id
            ).first()
            question = db.query(Question).filter(
                Question.project_id == project_id
            ).first()

            assert project is not None
            assert question is not None

            before = {
                "rows": db.query(Response).filter(
                    Response.question_id == question.id
                ).count(),
                "feedback_count": project.feedback_count,
                "last_feedback_at": project.last_feedback_at,
                "given": project.owner.feedback_given_count,
                "score": project.owner.feedback_score,
            }
        finally:
            db.close()

        response = auth_client.post(
            f"/api/projects/{project_id}/responses",
            json={
                "clarity": "very_clear",
                "would_use": "yes",
                "suggestion": "Self-review",
            },
        )

        assert response.status_code == 403
        assert response.json()["detail"] == (
            "You cannot respond to your own project. "
            "View aggregated results instead."
        )

        db = SessionLocal()
        try:
            project = db.query(Project).filter(
                Project.id == project_id
            ).first()
            question = db.query(Question).filter(
                Question.project_id == project_id
            ).first()

            assert db.query(Response).filter(
                Response.question_id == question.id
            ).count() == before["rows"]

            assert project.feedback_count == before["feedback_count"]
            assert project.last_feedback_at == before["last_feedback_at"]
            assert project.owner.feedback_given_count == before["given"]
            assert project.owner.feedback_score == before["score"]
        finally:
            db.close()
    finally:
        cleanup_database()


def test_invalid_clarity_rejected(auth_client):
    """Test that invalid clarity value is rejected."""
    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    payload = {"clarity": "invalid_value", "would_use": "yes"}
    response = auth_client.post(f"/api/projects/{project_id}/responses", json=payload)
    assert response.status_code == 422
    cleanup_database()


def test_invalid_would_use_rejected(auth_client):
    """Test that invalid would_use value is rejected."""
    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    payload = {"clarity": "very_clear", "would_use": "invalid"}
    response = auth_client.post(f"/api/projects/{project_id}/responses", json=payload)
    assert response.status_code == 422
    cleanup_database()


def test_response_for_nonexistent_project(auth_client):
    """Test submitting response for a project that doesn't exist."""
    cleanup_database()
    payload = {"clarity": "very_clear", "would_use": "yes"}
    response = auth_client.post("/api/projects/99999/responses", json=payload)
    assert response.status_code == 404
    cleanup_database()


def test_list_responses(auth_client):
    """Test listing responses for a project."""
    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    payload = {"clarity": "very_clear", "would_use": "yes", "suggestion": "Nice!"}

    # Save the fixture's owner overrides so step 3 can restore them.
    saved = {
        get_current_user: app.dependency_overrides.pop(get_current_user, None),
        get_current_user_optional: app.dependency_overrides.pop(get_current_user_optional, None),
    }

    reviewer, user = create_user_and_client(111111, "reviewer")

    reviewer.post(f"/api/projects/{project_id}/responses", json=payload)

    for dep, mock in saved.items():
        if mock is None:
            app.dependency_overrides.pop(dep, None)
        else:
            app.dependency_overrides[dep] = mock

    response = auth_client.get(f"/api/projects/{project_id}/responses")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["clarity"] == "very_clear"
    cleanup_database()


def test_suggestion_length_validation(auth_client):
    """Test that overly long suggestion is rejected."""
    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    payload = {
        "clarity": "very_clear",
        "would_use": "yes",
        "suggestion": "x" * 2001,
    }
    response = auth_client.post(f"/api/projects/{project_id}/responses", json=payload)
    assert response.status_code == 422
    cleanup_database()


def test_anonymous_submit_with_valid_csrf_succeeds_as_guest(auth_client):
    """An anonymous visitor can submit feedback without an account.

    The endpoint now supports guest submissions: an unauthenticated request
    with a valid CSRF token creates a guest response (user_id is null).
    """
    from fastapi.testclient import TestClient
    from app.main import app
    from app.auth import get_current_user, get_current_user_optional
    from app.csrf import generate_csrf_token, CSRF_COOKIE_NAME

    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    # Drop the fixture's auth override so the request goes through as a guest.
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_current_user_optional, None)
    anon = TestClient(app)
    token = generate_csrf_token()
    anon.cookies.set(CSRF_COOKIE_NAME, token)
    anon.headers["X-CSRF-Token"] = token

    try:
        response = anon.post(
            f"/api/projects/{project_id}/responses",
            json={"clarity": "very_clear", "would_use": "yes"},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["clarity"] == "very_clear"
        assert data["would_use"] == "yes"

        # Verify guest response is stored with null user_id
        from app.database import SessionLocal
        from app.models import Response
        db = SessionLocal()
        try:
            resp = db.query(Response).filter(Response.question_id == 1).first()
            # Find the question for this project
            from app.models import Question
            q = db.query(Question).filter(Question.project_id == project_id).first()
            resp = db.query(Response).filter(Response.question_id == q.id).first()
            assert resp is not None
            assert resp.user_id is None
            assert resp.ip_hash is not None
        finally:
            db.close()
    finally:
        cleanup_database()



@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("   ", None),
        (" \n\t ", None),
        (None, None),
        ("  Spell out the pricing  ", "Spell out the pricing"),
        ("Spell out the pricing", "Spell out the pricing"),
    ],
)
def test_suggestion_is_trimmed_or_dropped(auth_client, raw, expected):
    """
    Whitespace-only suggestions must not reach the owner's results.

    Stored verbatim they render as an empty blockquote in the
    written-feedback list and make the response count look larger than
    the useful feedback.
    """
    cleanup_database()
    create_resp = create_test_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    payload = {"clarity": "confusing", "would_use": "no", "suggestion": raw}

    saved = {
        get_current_user: app.dependency_overrides.pop(get_current_user, None),
        get_current_user_optional: app.dependency_overrides.pop(get_current_user_optional, None),
    }

    reviewer, user = create_user_and_client(111111, "reviewer")    

    submit = reviewer.post(f"/api/projects/{project_id}/responses", json=payload)

    assert submit.status_code == 201

    for dep, mock in saved.items():
        if mock is None:
            app.dependency_overrides.pop(dep, None)
        else:
            app.dependency_overrides[dep] = mock  
    
    results = auth_client.get(f"/api/projects/{project_id}/results")
    assert results.status_code == 200
    suggestions = [item["suggestion"] for item in results.json()["responses"]]
    assert suggestions == [expected]
    cleanup_database()
def test_feedback_submit_outcome_is_logged_without_personal_data(auth_client, caplog):
    """The production failure classes must be countable from logs.

    Analytics only records that a submission failed. This log line carries the
    status and request id (never the body, email, IP, or suggestion) so 403 /
    422 / 429 / 5xx failures can be told apart in production.
    """
    import logging

    cleanup_database()
    project_id = create_test_project(auth_client).json()["project"]["id"]

    # The owner cannot review their own project, so submit as a second user.
    app.dependency_overrides.clear()
    reviewer, _ = create_user_and_client(111111, "reviewer")

    caplog.set_level(logging.INFO, logger="app.feedback")
    response = reviewer.post(
        f"/api/projects/{project_id}/responses",
        json={"clarity": "very_clear", "would_use": "yes", "suggestion": "private words"},
    )
    assert response.status_code == 201

    records = [r for r in caplog.records if r.name == "app.feedback"]
    assert records, "no feedback outcome was logged"
    message = records[-1].getMessage()
    assert "feedback_submit status=201" in message
    assert "request_id=" in message
    assert "private words" not in message
    assert "very_clear" not in message
    cleanup_database()


def test_duplicate_submit_outcome_is_logged_as_409(auth_client, caplog):
    """A duplicate is a completed state, but it still appears in the log."""
    import logging

    cleanup_database()
    project_id = create_test_project(auth_client).json()["project"]["id"]

    app.dependency_overrides.clear()
    reviewer, _ = create_user_and_client(111111, "reviewer")
    payload = {"clarity": "very_clear", "would_use": "yes"}

    first = reviewer.post(f"/api/projects/{project_id}/responses", json=payload)
    assert first.status_code == 201

    caplog.set_level(logging.INFO, logger="app.feedback")
    second = reviewer.post(f"/api/projects/{project_id}/responses", json=payload)
    assert second.status_code == 409

    messages = [r.getMessage() for r in caplog.records if r.name == "app.feedback"]
    assert any("feedback_submit status=409" in m for m in messages)
    cleanup_database()


def test_guest_dedup_uses_cf_connecting_ip(auth_client):
    """Distinct CF-Connecting-IPs succeed (201); same IP returns 409; XFF is ignored."""
    from fastapi.testclient import TestClient
    from app.main import app
    from app.auth import get_current_user, get_current_user_optional
    from app.csrf import generate_csrf_token, CSRF_COOKIE_NAME

    cleanup_database()
    project_id = create_test_project(auth_client).json()["project"]["id"]

    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_current_user_optional, None)
    anon = TestClient(app)
    token = generate_csrf_token()
    anon.cookies.set(CSRF_COOKIE_NAME, token)
    anon.headers["X-CSRF-Token"] = token
    payload = {"clarity": "very_clear", "would_use": "yes"}

    try:
        r1 = anon.post(
            f"/api/projects/{project_id}/responses",
            json=payload,
            headers={"CF-Connecting-IP": "203.0.113.10"},
        )
        assert r1.status_code == 201

        r2 = anon.post(
            f"/api/projects/{project_id}/responses",
            json=payload,
            headers={"CF-Connecting-IP": "203.0.113.11"},
        )
        assert r2.status_code == 201

        # Same CF-Connecting-IP with spoofed X-Forwarded-For must still 409.
        r3 = anon.post(
            f"/api/projects/{project_id}/responses",
            json=payload,
            headers={
                "CF-Connecting-IP": "203.0.113.10",
                "X-Forwarded-For": "198.51.100.99",
            },
        )
        assert r3.status_code == 409
    finally:
        cleanup_database()
