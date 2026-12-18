"""API contract and ownership tests for ``last_feedback_at`` on My Projects.

The database already stores ``Project.last_feedback_at`` and the response route
updates it on every feedback submission. These tests lock the additive API
surface: ``GET /api/projects/my/list`` exposes the timestamp (or null), keeps
every existing field, only lists the signed-in maker's projects, and never
includes private feedback suggestions.
"""

import json
import time
import uuid
from contextlib import contextmanager
from datetime import datetime

import pytest

from app.auth import get_current_user, get_current_user_optional
from app.database import SessionLocal
from app.main import app
from app.models import (
    AnalyticsEvent,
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
from app.schemas import ProjectListItem

MY_PROJECTS_URL = "/api/projects/my/list"
PRIVATE_SUGGESTION = "PRIVATE_SUGGESTION_DO_NOT_LEAK"

EXPECTED_ITEM_FIELDS = {
    "id",
    "title",
    "description",
    "url",
    "image_url",
    "owner_id",
    "created_at",
    "question_text",
    "response_count",
    "has_responded",
    "unread_count",
    "last_feedback_at",
}

PRESERVED_FIELDS = (
    "id",
    "title",
    "description",
    "url",
    "image_url",
    "owner_id",
    "created_at",
    "question_text",
    "has_responded",
)

_CREATED_PROJECT_IDS = []
_CREATED_USER_IDS = []


@pytest.fixture(autouse=True)
def _cleanup_created_rows():
    """Remove only rows this module created from the shared test SQLite DB."""
    _CREATED_PROJECT_IDS.clear()
    _CREATED_USER_IDS.clear()
    yield

    project_ids = list(_CREATED_PROJECT_IDS)
    user_ids = list(_CREATED_USER_IDS)
    _CREATED_PROJECT_IDS.clear()
    _CREATED_USER_IDS.clear()

    db = SessionLocal()
    try:
        owner_ids = set()
        if project_ids:
            owner_ids = {
                row[0]
                for row in db.query(Project.owner_id)
                .filter(Project.id.in_(project_ids))
                .all()
            }
            question_ids = [
                row[0]
                for row in db.query(Question.id)
                .filter(Question.project_id.in_(project_ids))
                .all()
            ]
            notification_ids = [
                row[0]
                for row in db.query(MakerNotification.id)
                .filter(MakerNotification.project_id.in_(project_ids))
                .all()
            ]
            if notification_ids:
                db.query(MakerNotificationAttempt).filter(
                    MakerNotificationAttempt.notification_id.in_(notification_ids)
                ).delete(synchronize_session=False)
            db.query(MakerFeedbackEvent).filter(
                MakerFeedbackEvent.project_id.in_(project_ids)
            ).delete(synchronize_session=False)
            if notification_ids:
                db.query(MakerNotification).filter(
                    MakerNotification.id.in_(notification_ids)
                ).delete(synchronize_session=False)
            db.query(AnalyticsEvent).filter(
                AnalyticsEvent.project_id.in_(project_ids)
            ).delete(synchronize_session=False)
            db.query(ProjectView).filter(
                ProjectView.project_id.in_(project_ids)
            ).delete(synchronize_session=False)
            if question_ids:
                db.query(Response).filter(
                    Response.question_id.in_(question_ids)
                ).delete(synchronize_session=False)
            db.query(Question).filter(
                Question.project_id.in_(project_ids)
            ).delete(synchronize_session=False)
            db.query(Project).filter(Project.id.in_(project_ids)).delete(
                synchronize_session=False
            )
        if user_ids:
            db.query(AnalyticsEvent).filter(
                AnalyticsEvent.user_id.in_(user_ids)
            ).delete(synchronize_session=False)
        pref_user_ids = owner_ids | set(user_ids)
        if pref_user_ids:
            db.query(MakerNotificationPreference).filter(
                MakerNotificationPreference.user_id.in_(pref_user_ids)
            ).delete(synchronize_session=False)
        if user_ids:
            db.query(User).filter(User.id.in_(user_ids)).delete(
                synchronize_session=False
            )
        db.commit()
    finally:
        db.close()


def _create_project(client, title="Feedback date project"):
    payload = {
        "project_data": {
            "title": title,
            "description": "A project used to check last feedback dates.",
            "url": "https://example.com/feedback-date",
            "image_url": None,
        },
        "question_data": {"text": "Is the feedback date clear?"},
    }
    response = client.post("/api/projects/", json=payload)
    assert response.status_code == 201, response.text
    project_id = response.json()["project"]["id"]
    _CREATED_PROJECT_IDS.append(project_id)
    return project_id, payload


def _create_user(prefix="reviewer"):
    db = SessionLocal()
    try:
        user = User(username=f"{prefix}_{uuid.uuid4().hex[:10]}")
        db.add(user)
        db.commit()
        db.refresh(user)
        _CREATED_USER_IDS.append(user.id)
        return user.id
    finally:
        db.close()


@contextmanager
def _as_user(user_id):
    """Temporarily authenticate the shared test client as another user."""
    saved = {
        get_current_user: app.dependency_overrides.get(get_current_user),
        get_current_user_optional: app.dependency_overrides.get(
            get_current_user_optional
        ),
    }

    def _load_user():
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.id == user_id).first()
            if user is not None:
                db.expunge(user)
            return user
        finally:
            db.close()

    app.dependency_overrides[get_current_user] = _load_user
    app.dependency_overrides[get_current_user_optional] = _load_user
    try:
        yield
    finally:
        for dependency, override in saved.items():
            if override is None:
                app.dependency_overrides.pop(dependency, None)
            else:
                app.dependency_overrides[dependency] = override


def _my_list(client):
    response = client.get(MY_PROJECTS_URL)
    assert response.status_code == 200, response.text
    return response.json(), response.text


def _my_item(client, project_id):
    items, raw = _my_list(client)
    matches = [item for item in items if item["id"] == project_id]
    assert len(matches) == 1, f"expected project {project_id} in {items!r}"
    return matches[0], items, raw


def _submit_feedback(client, project_id, reviewer_id, suggestion=PRIVATE_SUGGESTION):
    with _as_user(reviewer_id):
        response = client.post(
            f"/api/projects/{project_id}/responses",
            json={
                "clarity": "very_clear",
                "would_use": "yes",
                "suggestion": suggestion,
            },
        )
    assert response.status_code == 201, response.text
    return response


def _db_project(project_id):
    db = SessionLocal()
    try:
        project = db.query(Project).filter(Project.id == project_id).one()
        db.expunge(project)
        return project
    finally:
        db.close()


def test_project_list_item_serializes_nullable_last_feedback_at():
    created_at = datetime(2026, 12, 18, 9, 0, 0, 123456)
    base = {
        "id": 7,
        "title": "Serialization check",
        "description": "Checks the schema itself.",
        "url": None,
        "image_url": None,
        "owner_id": 3,
        "created_at": created_at,
    }

    without_feedback = ProjectListItem(**base)
    assert without_feedback.last_feedback_at is None
    payload = json.loads(without_feedback.model_dump_json())
    assert set(payload) == EXPECTED_ITEM_FIELDS
    assert payload["last_feedback_at"] is None

    feedback_at = datetime(2026, 12, 18, 9, 30, 15, 123456)
    with_feedback = ProjectListItem(**base, last_feedback_at=feedback_at)
    payload = json.loads(with_feedback.model_dump_json())
    assert payload["last_feedback_at"] == "2026-12-18T09:30:15.123456"


def test_my_list_returns_null_timestamp_and_preserved_fields_before_feedback(
    auth_client,
):
    project_id, payload = _create_project(auth_client)
    item, _, raw = _my_item(auth_client, project_id)

    assert set(item) == EXPECTED_ITEM_FIELDS
    assert item["last_feedback_at"] is None
    assert item["response_count"] == 0
    assert item["unread_count"] == 0
    assert item["has_responded"] is False
    assert item["title"] == payload["project_data"]["title"]
    assert item["description"] == payload["project_data"]["description"]
    assert item["url"] == payload["project_data"]["url"]
    assert item["image_url"] is None
    assert item["question_text"] == payload["question_data"]["text"]
    assert item["owner_id"] == _db_project(project_id).owner_id
    assert "suggestion" not in item
    assert PRIVATE_SUGGESTION not in raw


def test_feedback_submission_sets_and_updates_my_list_last_feedback_at(auth_client):
    project_id, _ = _create_project(auth_client)
    before, _, _ = _my_item(auth_client, project_id)
    assert before["last_feedback_at"] is None
    assert _db_project(project_id).last_feedback_at is None

    first_reviewer = _create_user("first_reviewer")
    first = _submit_feedback(
        auth_client, project_id, first_reviewer, suggestion=PRIVATE_SUGGESTION
    )
    assert first.status_code == 201

    after_first, _, raw_first = _my_item(auth_client, project_id)
    assert set(after_first) == EXPECTED_ITEM_FIELDS
    assert after_first["response_count"] == 1
    assert isinstance(after_first["last_feedback_at"], str)
    first_db_timestamp = _db_project(project_id).last_feedback_at
    assert first_db_timestamp is not None
    assert after_first["last_feedback_at"] == first_db_timestamp.isoformat()
    first_serialized = datetime.fromisoformat(after_first["last_feedback_at"])

    # Every pre-existing field that should not change did not change.
    assert {
        field: after_first[field] for field in PRESERVED_FIELDS
    } == {field: before[field] for field in PRESERVED_FIELDS}
    assert PRIVATE_SUGGESTION not in raw_first

    time.sleep(0.01)
    second_reviewer = _create_user("second_reviewer")
    second = _submit_feedback(
        auth_client, project_id, second_reviewer, suggestion="ANOTHER_PRIVATE_NOTE"
    )
    assert second.status_code == 201

    after_second, _, raw_second = _my_item(auth_client, project_id)
    assert after_second["response_count"] == 2
    assert isinstance(after_second["last_feedback_at"], str)
    second_serialized = datetime.fromisoformat(after_second["last_feedback_at"])
    assert second_serialized > first_serialized
    assert after_second["last_feedback_at"] == (
        _db_project(project_id).last_feedback_at.isoformat()
    )
    assert "ANOTHER_PRIVATE_NOTE" not in raw_second


def test_my_list_only_returns_the_signed_in_makers_projects(auth_client):
    owner_project, _ = _create_project(auth_client, title="Owner A project")

    other_user_id = _create_user("other_maker")
    with _as_user(other_user_id):
        other_project, _ = _create_project(auth_client, title="Owner B project")
        other_items, other_raw = _my_list(auth_client)

    other_ids = {item["id"] for item in other_items}
    assert other_project in other_ids
    assert owner_project not in other_ids
    assert "Owner A project" not in other_raw

    reviewer_id = _create_user("isolated_reviewer")
    _submit_feedback(auth_client, owner_project, reviewer_id)

    owner_items, owner_raw = _my_list(auth_client)
    owner_ids = {item["id"] for item in owner_items}
    assert owner_project in owner_ids
    assert other_project not in owner_ids
    assert "Owner B project" not in owner_raw
    # Responses are counted, but private suggestion text never reaches the list.
    listed_owner = next(item for item in owner_items if item["id"] == owner_project)
    assert listed_owner["response_count"] == 1
    assert listed_owner["last_feedback_at"] is not None
    assert PRIVATE_SUGGESTION not in owner_raw
