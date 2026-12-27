"""Tests for owner-only admin moderation dashboard and audit logging."""

import logging

from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.csrf import CSRF_COOKIE_NAME, generate_csrf_token
from app.database import SessionLocal
from app.main import app
from app.models import Project, Question, Response, User


def _make_client_for(user: User) -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)
    token = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, token)
    client.headers["X-CSRF-Token"] = token
    return client


def test_admin_access_control_rejects_unauthenticated_and_non_owner():
    db = SessionLocal()
    db.expire_on_commit = False
    try:
        non_owner = User(github_id=980001, username="regular_user")
        db.add(non_owner)
        db.commit()
        db.refresh(non_owner)
    finally:
        db.close()

    app.dependency_overrides.pop(get_current_user, None)
    anon = TestClient(app)
    assert anon.get("/admin").status_code == 401
    assert anon.get("/api/admin/overview").status_code == 401

    client = _make_client_for(non_owner)
    try:
        assert client.get("/admin").status_code == 403
        assert client.get("/api/admin/overview").status_code == 403
        assert client.delete("/api/admin/projects/1").status_code == 403
        assert client.delete("/api/admin/responses/1").status_code == 403
        assert client.post("/api/admin/users/1/ban").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_admin_moderation_actions_and_audit_logging(caplog):
    db = SessionLocal()
    db.expire_on_commit = False
    try:
        admin = db.query(User).filter(User.username == "BistaDinesh03").first()
        if not admin:
            admin = User(github_id=980002, username="BistaDinesh03")
            db.add(admin)
            db.flush()
        target_user = User(github_id=980003, username="spam_user")
        db.add(target_user)
        db.flush()

        p1 = Project(title="Spam Project", description="Bad", owner_id=target_user.id, feedback_count=1)
        p2 = Project(title="Another Project", description="Keep", owner_id=target_user.id, feedback_count=0)
        db.add_all([p1, p2])
        db.flush()

        q1 = Question(text="Q?", project_id=p1.id, is_active=True)
        db.add(q1)
        db.flush()

        r1 = Response(clarity="very_clear", would_use="yes", suggestion="Spam note", question_id=q1.id, ip_hash="test_hash")
        db.add(r1)
        db.commit()
        p1_id, p2_id, r1_id, target_id = p1.id, p2.id, r1.id, target_user.id
    finally:
        db.close()

    client = _make_client_for(admin)
    caplog.set_level(logging.INFO, logger="app.admin")
    try:
        assert client.get("/admin").status_code == 200
        overview = client.get("/api/admin/overview")
        assert overview.status_code == 200
        body = overview.json()
        assert body["metrics"]["projects"] >= 2

        assert client.delete(f"/api/admin/responses/{r1_id}").status_code == 200
        assert client.delete(f"/api/admin/projects/{p1_id}").status_code == 200
        assert client.post(f"/api/admin/users/{admin.id}/ban").status_code == 400
        assert client.post(f"/api/admin/users/{target_id}/ban").status_code == 200

        messages = [rec.getMessage() for rec in caplog.records if rec.name == "app.admin"]
        assert any(f"admin_remove_feedback actor=BistaDinesh03 response_id={r1_id}" in m for m in messages)
        assert any(f"admin_delete_project actor=BistaDinesh03 project_id={p1_id}" in m for m in messages)
        assert any(f"admin_ban_user actor=BistaDinesh03 target_user_id={target_id}" in m for m in messages)
    finally:
        app.dependency_overrides.clear()
        cleanup_db = SessionLocal()
        try:
            cleanup_db.query(Project).filter(Project.id.in_([p1_id, p2_id])).delete(synchronize_session=False)
            cleanup_db.commit()
        finally:
            cleanup_db.close()
