"""Owner-only project title editing via ``PATCH /api/projects/{id}``.

The endpoint must rename a project without touching its id (which is the
public URL), question, feedback, ownership, or timestamps.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.csrf import CSRF_COOKIE_NAME, generate_csrf_token
from app.database import SessionLocal
from app.main import app
from app.models import (
    AnalyticsEvent,
    MakerFeedbackEvent,
    MakerNotification,
    Project,
    ProjectView,
    Question,
    Response,
    User,
)

_CREATED_PROJECT_IDS = []


@pytest.fixture(autouse=True)
def _cleanup_created_projects():
    """Remove only the projects this module created.

    The suite shares one SQLite database; leaving rows behind would skew the
    discovery and stats tests that run later in the session.
    """
    _CREATED_PROJECT_IDS.clear()
    yield
    project_ids = list(_CREATED_PROJECT_IDS)
    _CREATED_PROJECT_IDS.clear()
    if not project_ids:
        return

    db = SessionLocal()
    try:
        question_ids = [
            row[0]
            for row in db.query(Question.id)
            .filter(Question.project_id.in_(project_ids))
            .all()
        ]
        if question_ids:
            db.query(Response).filter(
                Response.question_id.in_(question_ids)
            ).delete(synchronize_session=False)
        db.query(Question).filter(
            Question.project_id.in_(project_ids)
        ).delete(synchronize_session=False)
        db.query(ProjectView).filter(
            ProjectView.project_id.in_(project_ids)
        ).delete(synchronize_session=False)
        db.query(AnalyticsEvent).filter(
            AnalyticsEvent.project_id.in_(project_ids)
        ).delete(synchronize_session=False)
        db.query(MakerNotification).filter(
            MakerNotification.project_id.in_(project_ids)
        ).delete(synchronize_session=False)
        db.query(MakerFeedbackEvent).filter(
            MakerFeedbackEvent.project_id.in_(project_ids)
        ).delete(synchronize_session=False)
        db.query(Project).filter(Project.id.in_(project_ids)).delete(
            synchronize_session=False
        )
        db.commit()
    finally:
        db.close()


def _create_project(client, title="Original title"):
    payload = {
        "project_data": {
            "title": title,
            "description": "A project description",
            "url": "https://example.com/app",
            "image_url": None,
        },
        "question_data": {"text": "Does this solve a real problem?"},
    }
    response = client.post("/api/projects/", json=payload)
    assert response.status_code == 201, response.text
    project_id = response.json()["project"]["id"]
    _CREATED_PROJECT_IDS.append(project_id)
    return project_id


def _snapshot(project_id):
    """Capture every row the rename must leave alone."""
    db = SessionLocal()
    try:
        project = db.query(Project).filter(Project.id == project_id).one()
        question = db.query(Question).filter(Question.project_id == project_id).one()
        responses = (
            db.query(Response)
            .filter(Response.question_id == question.id)
            .order_by(Response.id)
            .all()
        )
        return {
            "id": project.id,
            "title": project.title,
            "description": project.description,
            "url": project.url,
            "image_url": project.image_url,
            "owner_id": project.owner_id,
            "created_at": project.created_at,
            "feedback_count": project.feedback_count,
            "last_feedback_at": project.last_feedback_at,
            "question_id": question.id,
            "question_text": question.text,
            "question_active": question.is_active,
            "question_created_at": question.created_at,
            "responses": [
                (
                    row.id,
                    row.clarity,
                    row.would_use,
                    row.suggestion,
                    row.created_at,
                    row.user_id,
                    row.ip_hash,
                )
                for row in responses
            ],
        }
    finally:
        db.close()


def _add_response(project_id, suggestion="Keep going"):
    db = SessionLocal()
    try:
        question = db.query(Question).filter(Question.project_id == project_id).one()
        db.add(
            Response(
                clarity="clear",
                would_use="yes",
                suggestion=suggestion,
                question_id=question.id,
                ip_hash="a" * 64,
            )
        )
        db.commit()
    finally:
        db.close()


def test_owner_can_update_title_without_touching_anything_else(auth_client):
    project_id = _create_project(auth_client)
    _add_response(project_id)
    before = _snapshot(project_id)

    response = auth_client.patch(
        f"/api/projects/{project_id}", json={"title": "  Renamed project  "}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == project_id
    assert body["title"] == "Renamed project"

    after = _snapshot(project_id)
    expected = dict(before)
    expected["title"] = "Renamed project"
    # Only the display title changed: id, description, URL, owner, created_at,
    # the question, and the existing feedback are all byte-for-byte identical.
    assert after == expected


def test_updated_title_reaches_my_projects_and_public_pages(auth_client):
    project_id = _create_project(auth_client)

    response = auth_client.patch(
        f"/api/projects/{project_id}", json={"title": "Renamed project"}
    )
    assert response.status_code == 200

    my_projects = auth_client.get("/api/projects/my/list")
    assert my_projects.status_code == 200
    listed = next(item for item in my_projects.json() if item["id"] == project_id)
    assert listed["title"] == "Renamed project"

    public_api = auth_client.get(f"/api/projects/{project_id}")
    assert public_api.status_code == 200
    assert public_api.json()["project"]["title"] == "Renamed project"

    public_page = auth_client.get(f"/project/{project_id}")
    assert public_page.status_code == 200
    # The URL is still the id-based one, and the page shows the new title.
    assert f"/project/{project_id}" in public_page.text
    assert "Renamed project" in public_page.text


def test_non_owner_cannot_update_title(auth_client):
    project_id = _create_project(auth_client)
    before = _snapshot(project_id)

    db = SessionLocal()
    other = User(github_id=uuid.uuid4().int % 1_000_000_000, username="title_other")
    db.add(other)
    db.commit()
    db.refresh(other)
    other_id = other.id
    db.close()

    def as_other():
        db2 = SessionLocal()
        try:
            user = db2.query(User).filter(User.id == other_id).one()
            db2.expunge(user)
            return user
        finally:
            db2.close()

    app.dependency_overrides[get_current_user] = as_other
    client = TestClient(app)
    token = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, token)
    client.headers["X-CSRF-Token"] = token
    try:
        response = client.patch(
            f"/api/projects/{project_id}", json={"title": "Hijacked title"}
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "You cannot edit this project"
    finally:
        app.dependency_overrides.clear()

    # The owner's title is untouched.
    assert _snapshot(project_id)["title"] == before["title"]


def test_unauthenticated_user_cannot_update_title():
    db = SessionLocal()
    user = User(github_id=uuid.uuid4().int % 1_000_000_000, username="title_owner")
    db.add(user)
    db.commit()
    db.refresh(user)
    project = Project(title="Owner title", owner_id=user.id)
    db.add(project)
    db.commit()
    db.refresh(project)
    project_id = project.id
    user_id = user.id
    db.close()

    client = TestClient(app)
    token = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, token)
    client.headers["X-CSRF-Token"] = token
    try:
        response = client.patch(
            f"/api/projects/{project_id}", json={"title": "Anonymous title"}
        )
        assert response.status_code == 401
    finally:
        db = SessionLocal()
        db.query(Project).filter(Project.id == project_id).delete()
        db.query(User).filter(User.id == user_id).delete()
        db.commit()
        db.close()

    assert response.status_code == 401


def test_csrf_token_is_required(auth_client):
    project_id = _create_project(auth_client)
    before = _snapshot(project_id)

    token = auth_client.headers.pop("X-CSRF-Token")
    try:
        response = auth_client.patch(
            f"/api/projects/{project_id}", json={"title": "No token"}
        )
    finally:
        auth_client.headers["X-CSRF-Token"] = token

    assert response.status_code == 403
    assert response.json()["detail"] == "Invalid or missing CSRF token"
    assert _snapshot(project_id)["title"] == before["title"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"title": ""},
        {"title": "   "},
        {"title": "\n\t "},
        {"title": "x" * 201},
        {"title": None},
        {"title": 123},
    ],
)
def test_invalid_title_is_rejected_and_original_preserved(auth_client, payload):
    project_id = _create_project(auth_client)
    before = _snapshot(project_id)

    response = auth_client.patch(f"/api/projects/{project_id}", json=payload)

    assert response.status_code == 422
    assert _snapshot(project_id)["title"] == before["title"]


@pytest.mark.parametrize(
    "project_id",
    [-(2**63) - 1, 2**63, -(10**30), 10**30, 99999999],
)
def test_missing_or_out_of_range_project_returns_not_found(auth_client, project_id):
    response = auth_client.patch(
        f"/api/projects/{project_id}", json={"title": "Renamed"}
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Project not found"}


def test_title_html_is_stored_as_data_and_escaped_when_rendered(auth_client):
    project_id = _create_project(auth_client)
    payload = "<script>alert(1)</script>"

    response = auth_client.patch(f"/api/projects/{project_id}", json={"title": payload})
    assert response.status_code == 200
    assert response.json()["title"] == payload

    page = auth_client.get(f"/project/{project_id}")
    assert page.status_code == 200
    # The raw tag never reaches the document; it is escaped.
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
