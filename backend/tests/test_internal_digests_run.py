"""Tests for POST /internal/digests/run weekly digest runner (#999)."""
from datetime import datetime, timedelta, timezone
import hmac
import logging
import uuid

from fastapi.testclient import TestClient
import pytest

from app import email as email_module
from app import routes_digests
from app.config import settings
from app.database import SessionLocal, init_db
from app.main import app
from app.models import (
    MakerNotificationPreference,
    Project,
    Question,
    Response,
    User,
)
from app.notifications import get_or_create_preferences


@pytest.fixture
def digest_env(monkeypatch):
    """Isolate seeded rows and stub app.email._build_client so no network call occurs."""
    init_db()
    created = {"users": [], "projects": [], "questions": [], "responses": []}
    sent_payloads = []
    next_id = [100]

    class FakeEmails:
        @staticmethod
        def send(payload):
            sent_payloads.append(payload)
            return {"id": f"digest-{len(sent_payloads)}"}

    monkeypatch.setattr(settings, "DIGEST_RUN_SECRET", "super-secret-digest-token-123")
    monkeypatch.setattr(settings, "RESEND_API_KEY", "re_test_digest_key")
    monkeypatch.setattr(settings, "NOTIFICATIONS_EMAIL_FROM", "notifications@critique.page")
    monkeypatch.setattr("app.email._build_client", lambda: FakeEmails)

    db = SessionLocal()

    def seed_owner(
        *,
        email: str | None = ...,
        digest_enabled: bool | None = True,
        digest_last_response_id: int | None = None,
        digest_week: int | None = None,
        project_title: str | None = None,
    ):
        uid = uuid.uuid4().hex[:10]
        resolved_email = f"owner-{uid}@example.com" if email is ... else email
        user = User(
            username=f"digest_owner_{uid}",
            email=resolved_email,
            digest_last_response_id=digest_last_response_id,
            digest_week=digest_week,
        )
        db.add(user)
        db.flush()
        created["users"].append(user.id)

        if digest_enabled is not None:
            pref = get_or_create_preferences(db, user.id)
            pref.digest_enabled = digest_enabled
            db.flush()

        project, question = add_project(user, title=project_title or f"Project {uid}")
        db.commit()
        return user, project, question

    def add_project(user: User, *, title: str = "Extra Project"):
        project = Project(
            title=title,
            description="Weekly digest test project",
            url="https://example.com",
            owner_id=user.id,
        )
        db.add(project)
        db.flush()
        created["projects"].append(project.id)

        question = Question(
            project_id=project.id,
            text="Is the value proposition clear?",
            is_active=True,
        )
        db.add(question)
        db.flush()
        created["questions"].append(question.id)
        db.commit()
        return project, question

    def add_response(
        question: Question,
        *,
        clarity: str = "very_clear",
        would_use: str = "yes",
        suggestion: str = "private feedback text",
        response_id: int | None = None,
        created_at: datetime | None = None,
    ):
        row = Response(
            question_id=question.id,
            clarity=clarity,
            would_use=would_use,
            suggestion=suggestion,
            ip_hash=uuid.uuid4().hex,
            created_at=created_at or datetime.now(timezone.utc),
        )
        if response_id is not None:
            row.id = response_id
        else:
            # Guard against explicit high IDs in custom out-of-order tests.
            next_id[0] += 1
        db.add(row)
        db.flush()
        created["responses"].append(row.id)
        db.commit()
        return row

    try:
        yield {
            "db": db,
            "client": TestClient(app),
            "sent": sent_payloads,
            "seed_owner": seed_owner,
            "add_project": add_project,
            "add_response": add_response,
            "auth_header": {"Authorization": f"Bearer {settings.DIGEST_RUN_SECRET}"},
        }
    finally:
        db.close()
        cleanup = SessionLocal()
        try:
            cleanup.query(Response).filter(
                Response.id.in_(created["responses"] or [0])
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


@pytest.mark.parametrize("secret", ["", "   "])
def test_digest_run_returns_404_when_secret_unset_or_empty(digest_env, monkeypatch, secret):
    monkeypatch.setattr(settings, "DIGEST_RUN_SECRET", secret)
    resp = digest_env["client"].post(
        "/internal/digests/run",
        headers={"Authorization": "Bearer anything"},
    )
    assert resp.status_code == 404
    assert digest_env["sent"] == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer wrong-token"},
        {"Authorization": "Bearer "},
    ],
)
def test_digest_run_rejects_missing_and_invalid_bearer_tokens(digest_env, headers):
    resp = digest_env["client"].post("/internal/digests/run", headers=headers)
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"
    assert settings.DIGEST_RUN_SECRET not in resp.text
    assert digest_env["sent"] == []


def test_digest_run_rejects_non_ascii_token_without_crashing(digest_env):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        routes_digests._verify_digest_secret("Bearer é-non-ascii-token")
    assert exc_info.value.status_code == 401


def test_digest_run_uses_constant_time_compare(digest_env, monkeypatch):
    calls = []
    real_compare = hmac.compare_digest

    def spy_compare(a, b):
        calls.append((a, b))
        return real_compare(a, b)

    monkeypatch.setattr(routes_digests.hmac, "compare_digest", spy_compare)
    resp = digest_env["client"].post(
        "/internal/digests/run",
        headers=digest_env["auth_header"],
    )
    assert resp.status_code == 200
    assert len(calls) == 1


def test_current_iso_week_uses_isocalendar_year_at_boundaries():
    assert routes_digests.current_iso_week(datetime(2025, 12, 29, 0, 0, tzinfo=timezone.utc)) == 202601
    assert routes_digests.current_iso_week(datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)) == 202653
    assert routes_digests.current_iso_week(datetime(2027, 1, 4, 12, 0, tzinfo=timezone.utc)) == 202701


def test_digest_run_happy_path_and_idempotent_same_week_and_next_week(digest_env, monkeypatch):
    db = digest_env["db"]
    client = digest_env["client"]
    headers = digest_env["auth_header"]

    user, proj1, q1 = digest_env["seed_owner"](project_title='Alpha <script>"1"</script>')
    proj2, q2 = digest_env["add_project"](user, title="Beta Two")

    earlier = digest_env["add_response"](q1, clarity="confusing", suggestion="do not leak earlier")
    user.digest_last_response_id = earlier.id
    db.commit()

    r1 = digest_env["add_response"](q1, clarity="very_clear", suggestion="private note 1")
    r2 = digest_env["add_response"](q2, clarity="mostly_clear", suggestion="private note 2")

    monkeypatch.setattr(routes_digests, "current_iso_week", lambda now=None: 202650)

    first = client.post("/internal/digests/run", headers=headers)
    assert first.status_code == 200
    body = first.json()
    assert body["week"] == 202650
    assert body["sent"] == 1
    assert body["failed"] == 0

    assert len(digest_env["sent"]) == 1
    payload = digest_env["sent"][0]
    assert payload["to"] == [user.email]
    assert "<script>" not in payload["html"]
    assert "Beta Two" in payload["html"]
    assert f"/project/{proj1.id}/results" in payload["text"]
    assert f"/project/{proj2.id}/results" in payload["text"]
    assert "private note 1" not in repr(payload)
    assert "private note 2" not in repr(payload)

    db.expire_all()
    refreshed = db.get(User, user.id)
    assert refreshed.digest_week == 202650
    assert refreshed.digest_last_response_id == max(r1.id, r2.id)

    # New feedback arriving after the weekly digest runs waits until next week.
    r3 = digest_env["add_response"](q1, clarity="very_clear", suggestion="late week feedback")
    second = client.post("/internal/digests/run", headers=headers)
    assert second.status_code == 200
    assert second.json()["sent"] == 0
    assert len(digest_env["sent"]) == 1

    db.expire_all()
    refreshed = db.get(User, user.id)
    assert refreshed.digest_last_response_id == max(r1.id, r2.id)

    # In the following ISO week, only responses after the stored cursor are included.
    monkeypatch.setattr(routes_digests, "current_iso_week", lambda now=None: 202651)
    third = client.post("/internal/digests/run", headers=headers)
    assert third.status_code == 200
    assert third.json()["sent"] == 1
    assert len(digest_env["sent"]) == 2
    assert "1 new response" in digest_env["sent"][1]["text"]

    db.expire_all()
    refreshed = db.get(User, user.id)
    assert refreshed.digest_week == 202651
    assert refreshed.digest_last_response_id == r3.id


def test_digest_run_skips_no_new_feedback_opted_out_no_pref_and_no_email(digest_env):
    db = digest_env["db"]
    headers = digest_env["auth_header"]

    # 1. Opted in, but all responses are at or below cursor.
    no_new_user, _p1, q1 = digest_env["seed_owner"](digest_enabled=True)
    old_resp = digest_env["add_response"](q1)
    no_new_user.digest_last_response_id = old_resp.id
    no_new_user.digest_week = 202640
    db.commit()

    # 2. Opted out explicitly with new response.
    opted_out_user, _p2, q2 = digest_env["seed_owner"](digest_enabled=False)
    digest_env["add_response"](q2)

    # 3. No preference row at all with new response.
    no_pref_user, _p3, q3 = digest_env["seed_owner"](digest_enabled=None)
    digest_env["add_response"](q3)

    # 4. Opted in, no usable email with new response.
    no_email_user, _p4, q4 = digest_env["seed_owner"](email=None, digest_enabled=True)
    digest_env["add_response"](q4)

    resp = digest_env["client"].post("/internal/digests/run", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["sent"] == 0
    assert resp.json()["failed"] == 0
    assert digest_env["sent"] == []

    db.expire_all()
    assert db.get(User, no_new_user.id).digest_week == 202640
    assert db.get(User, no_new_user.id).digest_last_response_id == old_resp.id

    for uid in (opted_out_user.id, no_pref_user.id, no_email_user.id):
        u = db.get(User, uid)
        assert u.digest_week is None
        assert u.digest_last_response_id is None


def test_digest_run_dispatch_failure_releases_claim_and_isolates_owners(digest_env, monkeypatch):
    db = digest_env["db"]
    headers = digest_env["auth_header"]

    owner1, _p1, q1 = digest_env["seed_owner"](digest_week=202648)
    r1 = digest_env["add_response"](q1)
    owner2, _p2, q2 = digest_env["seed_owner"]()
    r2 = digest_env["add_response"](q2)

    monkeypatch.setattr(routes_digests, "current_iso_week", lambda now=None: 202650)

    class FlakyEmails:
        @staticmethod
        def send(payload):
            if payload["to"] == [owner1.email]:
                raise RuntimeError("Resend timeout for owner1")
            digest_env["sent"].append(payload)
            return {"id": "ok-owner2"}

    monkeypatch.setattr("app.email._build_client", lambda: FlakyEmails)

    first = digest_env["client"].post("/internal/digests/run", headers=headers)
    assert first.status_code == 200
    assert first.json()["sent"] == 1
    assert first.json()["failed"] == 1
    assert [p["to"][0] for p in digest_env["sent"]] == [owner2.email]

    db.expire_all()
    u1 = db.get(User, owner1.id)
    u2 = db.get(User, owner2.id)
    # Owner 1's claim rolled back to its pre-run week so it retries next run; cursor stayed None.
    assert u1.digest_week == 202648
    assert u1.digest_last_response_id is None
    # Owner 2 committed cleanly inside its own boundary despite owner 1 failing.
    assert u2.digest_week == 202650
    assert u2.digest_last_response_id == r2.id

    # Recover provider and retry inside the same week: owner 1 succeeds, owner 2 does not duplicate.
    class HealthyEmails:
        @staticmethod
        def send(payload):
            digest_env["sent"].append(payload)
            return {"id": "retry-ok"}

    monkeypatch.setattr("app.email._build_client", lambda: HealthyEmails)

    second = digest_env["client"].post("/internal/digests/run", headers=headers)
    assert second.status_code == 200
    assert second.json()["sent"] == 1
    assert second.json()["failed"] == 0
    assert [p["to"][0] for p in digest_env["sent"]] == [owner2.email, owner1.email]

    db.expire_all()
    u1 = db.get(User, owner1.id)
    assert u1.digest_week == 202650
    assert u1.digest_last_response_id == r1.id


def test_digest_run_cursor_advances_to_max_id_with_out_of_order_batch(digest_env, monkeypatch):
    db = digest_env["db"]
    headers = digest_env["auth_header"]

    owner, _p1, q1 = digest_env["seed_owner"]()
    _p2, q2 = digest_env["add_project"](owner, title="Second Project")
    baseline = digest_env["add_response"](q1)
    owner.digest_last_response_id = baseline.id
    db.commit()

    # Assign explicit out-of-order timestamps & cross-project IDs strictly above baseline.id.
    high_id = baseline.id + 50
    low_id = baseline.id + 10
    now = datetime.now(timezone.utc)
    r_high = digest_env["add_response"](
        q1, response_id=high_id, created_at=now - timedelta(hours=5)
    )
    r_low = digest_env["add_response"](
        q2, response_id=low_id, created_at=now - timedelta(minutes=1)
    )
    assert r_high.id > r_low.id

    resp = digest_env["client"].post("/internal/digests/run", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["sent"] == 1
    assert len(digest_env["sent"]) == 1
    assert "2 new responses" in digest_env["sent"][0]["subject"]

    db.expire_all()
    assert db.get(User, owner.id).digest_last_response_id == high_id


def test_digest_run_enforces_rate_limit(digest_env):
    headers = digest_env["auth_header"]
    for _ in range(5):
        r = digest_env["client"].post("/internal/digests/run", headers=headers)
        assert r.status_code == 200

    limited = digest_env["client"].post("/internal/digests/run", headers=headers)
    assert limited.status_code == 429


def test_digest_run_never_logs_secret_or_private_feedback(digest_env, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    owner, _p1, q1 = digest_env["seed_owner"]()
    digest_env["add_response"](q1, suggestion="TOP_SECRET_REVIEWER_SUGGESTION")

    class ExplodingEmails:
        @staticmethod
        def send(_payload):
            raise RuntimeError("provider exploded")

    monkeypatch.setattr("app.email._build_client", lambda: ExplodingEmails)

    digest_env["client"].post(
        "/internal/digests/run",
        headers={"Authorization": "Bearer wrong-token"},
    )
    digest_env["client"].post("/internal/digests/run", headers=digest_env["auth_header"])

    combined_logs = "\n".join(record.getMessage() for record in caplog.records)
    assert settings.DIGEST_RUN_SECRET not in combined_logs
    assert "TOP_SECRET_REVIEWER_SUGGESTION" not in combined_logs
    assert owner.email not in combined_logs


def test_send_weekly_digest_times_out_when_provider_hangs(monkeypatch):
    import time

    class HangingEmails:
        @staticmethod
        def send(_payload):
            time.sleep(1.5)
            return {"id": "too-late"}

    monkeypatch.setattr(settings, "RESEND_API_KEY", "re_test_digest_key")
    monkeypatch.setattr(settings, "NOTIFICATIONS_EMAIL_FROM", "notifications@critique.page")
    monkeypatch.setattr("app.email._build_client", lambda: HangingEmails)

    start = time.monotonic()
    ok = email_module.send_weekly_digest(
        "maker@example.com",
        [{"project_id": 1, "project_title": "Timed", "total": 1, "clarity": {}}],
        timeout=0.1,
    )
    elapsed = time.monotonic() - start
    assert ok is False
    assert elapsed < 1.0
