"""Revocable server-side sessions (`UserSession`).

Covers the storage contract, bounded cleanup, session creation commit ordering,
database-backed authentication, CSRF-protected logout endpoints, login-flow
commit/rollback behaviour, rate limits, docs, and the shared frontend Logout
handler.
"""

import hashlib
import json
import re
import secrets
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from itsdangerous import (
    BadSignature,
    SignatureExpired,
    TimestampSigner,
    URLSafeTimedSerializer,
)
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable
from starlette.requests import Request

from app import auth as auth_module
from app.analytics import VISITOR_COOKIE_NAME
from app.auth import (
    SESSION_CLEANUP_BATCH_SIZE,
    SESSION_COOKIE_NAME,
    SESSION_ID_PATTERN,
    SESSION_RETENTION,
    cleanup_stale_sessions,
    create_session_token,
    get_current_user,
    get_current_user_optional,
    session_cookie_is_valid,
)
from app.config import settings
from app.csrf import CSRF_COOKIE_NAME, generate_csrf_token
from app.database import Base, SessionLocal, engine, get_db, init_db
from app.main import app
from app.models import AnalyticsEvent, EmailLoginToken, User, UserSession
from app.rate_limit import RATE_LIMITS

REPO_ROOT = Path(__file__).resolve().parents[2]
DOC_API = REPO_ROOT / "docs" / "api.md"
FRONTEND_DIR = REPO_ROOT / "frontend"
UI_JS = REPO_ROOT / "static" / "ui.js"
HARNESS = Path(__file__).resolve().parent / "frontend_render_harness.js"

LOGOUT_PAGES = [
    "404.html",
    "discover.html",
    "email_preferences.html",
    "index.html",
    "my_projects.html",
    "project_detail.html",
    "project_results.html",
]

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(
        shutil.which("node") is None,
        reason="node is required for the frontend rendering harness",
    ),
]

EXPECTED_INDEXES = {
    "ix_user_sessions_session_id_hash": (["session_id_hash"], True),
    "ix_user_sessions_user_id_revoked_at": (["user_id", "revoked_at"], False),
    "ix_user_sessions_expires_at": (["expires_at"], False),
}


# ---------------------------------------------------------------------------
# Helpers and fixtures
# ---------------------------------------------------------------------------


def _client(**kwargs):
    return TestClient(app, follow_redirects=False, **kwargs)


def _utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _request_with_cookie(token=None):
    headers = []
    if token is not None:
        headers.append(
            (b"cookie", f"{SESSION_COOKIE_NAME}={token}".encode("latin-1"))
        )
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": headers,
            "query_string": b"",
        }
    )


def _token_sid(token):
    data = auth_module.serializer.loads(
        token, max_age=settings.SESSION_COOKIE_MAX_AGE
    )
    assert isinstance(data, dict)
    assert set(data) == {"sid"}
    return data["sid"]


def _sid_hash(sid):
    return hashlib.sha256(sid.encode("utf-8")).hexdigest()


def _row_snapshot_by_sid(sid):
    """Return the stored row for a raw SID, hashing it the way the app does."""
    digest = _sid_hash(sid)
    with SessionLocal() as db:
        row = (
            db.query(UserSession)
            .filter(UserSession.session_id_hash == digest)
            .first()
        )
        if row is None:
            return None
        return {
            "id": row.id,
            "user_id": row.user_id,
            "session_id_hash": row.session_id_hash,
            "created_at": row.created_at,
            "expires_at": row.expires_at,
            "revoked_at": row.revoked_at,
        }


def _row_for_token(token):
    return _row_snapshot_by_sid(_token_sid(token))


def _snapshot_user_rows(user_id):
    with SessionLocal() as db:
        rows = (
            db.query(UserSession)
            .filter(UserSession.user_id == user_id)
            .order_by(UserSession.id)
            .all()
        )
        return [
            {
                "id": row.id,
                "user_id": row.user_id,
                "session_id_hash": row.session_id_hash,
                "created_at": row.created_at,
                "expires_at": row.expires_at,
                "revoked_at": row.revoked_at,
            }
            for row in rows
        ]


def _issue_session(user_id, *, now=None):
    with SessionLocal() as db:
        return create_session_token(db, user_id, now=now)


def _give_client_session(client, token, csrf="csrf-token"):
    client.cookies.set(SESSION_COOKIE_NAME, token)
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    client.headers["X-CSRF-Token"] = csrf
    return csrf


def _set_cookie_headers(response, name):
    return [
        header
        for header in response.headers.get_list("set-cookie")
        if header.startswith(f"{name}=")
    ]


def _assert_auth_cookies_cleared(response):
    for name in (SESSION_COOKIE_NAME, CSRF_COOKIE_NAME):
        headers = _set_cookie_headers(response, name)
        assert headers, f"expected {name} to be cleared"
        assert any("Max-Age=0" in header for header in headers), headers


def _flip_first_char(segment):
    replacement = "A" if segment[0] != "A" else "B"
    return replacement + segment[1:]


def _temp_engine(path, *, foreign_keys=False):
    temp = create_engine(f"sqlite:///{path.as_posix()}")
    if foreign_keys:

        @event.listens_for(temp, "connect")
        def _enable_fk(dbapi_conn, _connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return temp


@pytest.fixture(autouse=True)
def _clear_dependency_overrides():
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def users():
    """Create users through the test DB and remove them (and cascades) after."""
    created = []

    def _make(**overrides):
        ident = uuid.uuid4().hex[:12]
        data = {
            "username": f"usr_{ident}",
            "email": f"usr_{ident}@example.com",
        }
        data.update(overrides)
        with SessionLocal() as db:
            user = User(**data)
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.id
        created.append(user_id)
        return user_id

    yield _make

    if created:
        with SessionLocal() as db:
            db.query(AnalyticsEvent).filter(
                AnalyticsEvent.user_id.in_(created)
            ).delete(synchronize_session=False)
            db.query(User).filter(User.id.in_(created)).delete(
                synchronize_session=False
            )
            db.commit()


def _cleanup_github_user(github_id):
    with SessionLocal() as db:
        user = db.query(User).filter(User.github_id == github_id).first()
        if user is not None:
            db.query(AnalyticsEvent).filter(
                AnalyticsEvent.user_id == user.id
            ).delete(synchronize_session=False)
            db.delete(user)
            db.commit()


def _unique_email():
    return f"sess_{uuid.uuid4().hex[:12]}@example.com"


def _insert_magic_token(email, *, minutes_valid=15):
    raw = "raw_" + uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add(
            EmailLoginToken(
                email=email,
                token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                created_at=now,
                expires_at=now + timedelta(minutes=minutes_valid),
                used_at=None,
                requester_ip_hash="0" * 64,
                return_to=None,
                purpose="login",
                user_id=None,
            )
        )
        db.commit()
    return raw


def _cleanup_email(email, *, visitor_id=None):
    with SessionLocal() as db:
        user_ids = [
            row[0]
            for row in db.query(User.id).filter(User.email == email).all()
        ]
        if user_ids:
            db.query(AnalyticsEvent).filter(
                AnalyticsEvent.user_id.in_(user_ids)
            ).delete(synchronize_session=False)
        if visitor_id:
            db.query(AnalyticsEvent).filter(
                AnalyticsEvent.visitor_id == visitor_id
            ).delete(synchronize_session=False)
        db.query(EmailLoginToken).filter(
            EmailLoginToken.email == email
        ).delete(synchronize_session=False)
        db.query(User).filter(User.email == email).delete(
            synchronize_session=False
        )
        db.commit()


def _open_verify_page(client, raw):
    page = client.get(f"/auth/email/verify?token={raw}", follow_redirects=False)
    assert page.status_code == 200, page.text
    cookie = SimpleCookie()
    for header in page.headers.get_list("set-cookie"):
        cookie.load(header)
    csrf = cookie[CSRF_COOKIE_NAME].value
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    return csrf


def _session_cookie_from_response(response):
    cookie = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        cookie.load(header)
    return cookie[SESSION_COOKIE_NAME].value


class _FailingSession:
    """Real Session proxy that fails on the Nth query or on commit."""

    def __init__(self, inner, *, fail_query_at=None, fail_commit=False):
        self._inner = inner
        self._fail_query_at = fail_query_at
        self._fail_commit = fail_commit
        self.query_calls = 0
        self.rolled_back = False

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def query(self, *args, **kwargs):
        self.query_calls += 1
        if self._fail_query_at == self.query_calls:
            raise OperationalError(
                "SELECT 1", {}, Exception("simulated query failure")
            )
        return self._inner.query(*args, **kwargs)

    def commit(self):
        if self._fail_commit:
            raise OperationalError(
                "COMMIT", {}, Exception("simulated commit failure")
            )
        return self._inner.commit()

    def rollback(self):
        self.rolled_back = True
        return self._inner.rollback()


# ---------------------------------------------------------------------------
# Schema, indexes, create_all, cascade
# ---------------------------------------------------------------------------


def test_user_session_model_columns_foreign_key_and_indexes():
    table = UserSession.__table__
    assert table.name == "user_sessions"
    assert set(table.columns.keys()) == {
        "id",
        "user_id",
        "session_id_hash",
        "created_at",
        "expires_at",
        "revoked_at",
    }

    id_col = table.c.id
    assert id_col.primary_key is True
    assert id_col.nullable is False

    user_id = table.c.user_id
    assert user_id.nullable is False
    fks = list(user_id.foreign_keys)
    assert len(fks) == 1
    assert fks[0].target_fullname == "users.id"
    assert fks[0].ondelete == "CASCADE"

    hash_col = table.c.session_id_hash
    assert hash_col.nullable is False
    assert hash_col.type.length == 64

    for name in ("created_at", "expires_at"):
        col = table.c[name]
        assert col.nullable is False
        assert col.type.timezone is True

    revoked = table.c.revoked_at
    assert revoked.nullable is True
    assert revoked.type.timezone is True

    # Indexes are explicit and named; no redundant per-column indexes.
    assert all(not col.index for col in table.columns)
    indexes = {idx.name: idx for idx in table.indexes}
    assert set(indexes) == set(EXPECTED_INDEXES)
    for name, (columns, unique) in EXPECTED_INDEXES.items():
        idx = indexes[name]
        assert [col.name for col in idx.columns] == columns
        assert bool(idx.unique) is unique

    # No raw SID, IP, user-agent, or device metadata columns.
    forbidden = {
        "sid",
        "session_id",
        "raw_sid",
        "ip",
        "ip_address",
        "user_agent",
        "fingerprint",
        "device",
    }
    assert forbidden.isdisjoint(table.columns.keys())

    assert UserSession.user.property.mapper.class_ is User
    assert User.sessions.property.mapper.class_ is UserSession
    assert "delete-orphan" in User.sessions.property.cascade
    assert UserSession.__table__.c.user_id.foreign_keys.pop().ondelete == "CASCADE"


def test_postgresql_ddl_contains_cascade_timezone_and_named_indexes():
    dialect = postgresql.dialect()
    table_ddl = str(CreateTable(UserSession.__table__).compile(dialect=dialect))
    assert "CREATE TABLE user_sessions" in table_ddl
    assert "FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE" in table_ddl
    assert table_ddl.count("TIMESTAMP WITH TIME ZONE") == 3
    assert "session_id_hash VARCHAR(64) NOT NULL" in table_ddl
    assert "user_id INTEGER NOT NULL" in table_ddl

    for name, (columns, unique) in EXPECTED_INDEXES.items():
        idx = next(i for i in UserSession.__table__.indexes if i.name == name)
        index_ddl = str(CreateIndex(idx).compile(dialect=dialect))
        assert name in index_ddl
        assert ("UNIQUE " in index_ddl) is unique
        assert f"ON user_sessions ({', '.join(columns)})" in index_ddl


def test_create_all_fresh_and_existing_sqlite_database_with_idempotence(tmp_path):
    fresh = _temp_engine(tmp_path / "fresh.db")
    try:
        Base.metadata.create_all(fresh)
        Base.metadata.create_all(fresh)  # idempotent re-run
        insp = inspect(fresh)
        assert insp.has_table("user_sessions")
        indexes = {idx["name"]: idx for idx in insp.get_indexes("user_sessions")}
        assert set(indexes) == set(EXPECTED_INDEXES)
        for name, (columns, unique) in EXPECTED_INDEXES.items():
            assert indexes[name]["column_names"] == columns
            assert bool(indexes[name]["unique"]) is unique
    finally:
        fresh.dispose()

    existing = _temp_engine(tmp_path / "existing.db")
    try:
        # Simulate a pre-upgrade database: old tables exist, session table does not.
        User.__table__.create(existing)
        with existing.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (username, email, feedback_given_count, "
                    "feedback_helpful_count, feedback_score) "
                    "VALUES ('legacy_user', 'legacy@example.com', 0, 0, 0)"
                )
            )
        assert inspect(existing).has_table("user_sessions") is False
        Base.metadata.create_all(existing)
        Base.metadata.create_all(existing)
        insp = inspect(existing)
        assert insp.has_table("user_sessions")
        indexes = {idx["name"]: idx for idx in insp.get_indexes("user_sessions")}
        assert set(indexes) == set(EXPECTED_INDEXES)
        with existing.connect() as conn:
            assert (
                conn.execute(text("SELECT username FROM users")).scalar_one()
                == "legacy_user"
            )
    finally:
        existing.dispose()


def test_init_db_twice_keeps_user_session_table_and_indexes():
    init_db()
    init_db()
    insp = inspect(engine)
    assert insp.has_table("user_sessions")
    columns = {col["name"]: col for col in insp.get_columns("user_sessions")}
    assert set(columns) == {
        "id",
        "user_id",
        "session_id_hash",
        "created_at",
        "expires_at",
        "revoked_at",
    }
    assert columns["user_id"]["nullable"] is False
    assert columns["session_id_hash"]["nullable"] is False
    assert columns["revoked_at"]["nullable"] is True
    indexes = {idx["name"]: idx for idx in insp.get_indexes("user_sessions")}
    for name, (index_columns, unique) in EXPECTED_INDEXES.items():
        assert indexes[name]["column_names"] == index_columns
        assert bool(indexes[name]["unique"]) is unique


def test_sqlite_foreign_key_cascade_and_rejection(tmp_path):
    temp = _temp_engine(tmp_path / "cascade.db", foreign_keys=True)
    TempSession = sessionmaker(autocommit=False, autoflush=False, bind=temp)
    try:
        Base.metadata.create_all(temp)
        now = datetime.now(timezone.utc)
        with TempSession() as db:
            user = User(username="cascade_user", email="cascade@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            db.add(
                UserSession(
                    user_id=user.id,
                    session_id_hash="a" * 64,
                    created_at=now,
                    expires_at=now + timedelta(days=1),
                )
            )
            db.commit()

            db.add(
                UserSession(
                    user_id=9_999_999,
                    session_id_hash="b" * 64,
                    created_at=now,
                    expires_at=now + timedelta(days=1),
                )
            )
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

            # Database-level ON DELETE CASCADE.
            db.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
            db.commit()
            assert db.query(UserSession).count() == 0
            db.expunge_all()

            # ORM deletion also removes the user's sessions.
            orm_user = User(username="orm_user", email="orm@example.com")
            db.add(orm_user)
            db.commit()
            db.refresh(orm_user)
            db.add(
                UserSession(
                    user_id=orm_user.id,
                    session_id_hash="c" * 64,
                    created_at=now,
                    expires_at=now + timedelta(days=1),
                )
            )
            db.commit()
            assert db.query(UserSession).count() == 1
            db.delete(orm_user)
            db.commit()
            assert db.query(UserSession).count() == 0
    finally:
        temp.dispose()


# ---------------------------------------------------------------------------
# Session creation helper
# ---------------------------------------------------------------------------


def test_create_session_token_uses_injected_db_commits_hash_only(users):
    user_id = users()
    fixed_now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    with SessionLocal() as db:
        token = create_session_token(db, user_id, now=fixed_now)
        rows = db.query(UserSession).filter(UserSession.user_id == user_id).all()
        assert len(rows) == 1
        row = rows[0]
        # Same injected session sees the committed row, and a separate
        # connection sees it too: commit happened before returning.
        with SessionLocal() as other:
            committed = (
                other.query(UserSession)
                .filter(UserSession.user_id == user_id)
                .one()
            )
            assert committed.id == row.id

        data = auth_module.serializer.loads(
            token, max_age=settings.SESSION_COOKIE_MAX_AGE
        )
        assert isinstance(data, dict) and set(data) == {"sid"}
        sid = data["sid"]
        assert isinstance(sid, str)
        assert len(sid) == 43
        assert SESSION_ID_PATTERN.fullmatch(sid)

        serializer_salt = auth_module.serializer.salt
        if isinstance(serializer_salt, bytes):
            serializer_salt = serializer_salt.decode("utf-8")
        assert serializer_salt == "session_v2"
        assert len(row.session_id_hash) == 64
        assert row.session_id_hash == _sid_hash(sid)
        assert row.session_id_hash != sid
        assert sid not in row.session_id_hash
        assert token != sid
        assert _utc(row.created_at) == fixed_now
        assert _utc(row.expires_at) == fixed_now + timedelta(
            seconds=settings.SESSION_COOKIE_MAX_AGE
        )
        assert settings.SESSION_COOKIE_MAX_AGE == 7 * 24 * 60 * 60
        assert row.revoked_at is None

        # The old salt never accepts a session_v2 token.
        legacy_serializer = URLSafeTimedSerializer(
            settings.SECRET_KEY, salt="session"
        )
        with pytest.raises(BadSignature):
            legacy_serializer.loads(token)


def test_create_session_token_writes_only_to_injected_engine(tmp_path):
    temp = _temp_engine(tmp_path / "injected.db")
    TempSession = sessionmaker(autocommit=False, autoflush=False, bind=temp)
    try:
        Base.metadata.create_all(temp)
        with TempSession() as temp_db:
            temp_user = User(username="injected_user", email="injected@example.com")
            temp_db.add(temp_user)
            temp_db.commit()
            temp_db.refresh(temp_user)
            token = create_session_token(temp_db, temp_user.id)
            sid = _token_sid(token)
            digest = _sid_hash(sid)
            with TempSession() as check_db:
                row = (
                    check_db.query(UserSession)
                    .filter(UserSession.session_id_hash == digest)
                    .one()
                )
                assert row.user_id == temp_user.id
        with SessionLocal() as global_db:
            assert (
                global_db.query(UserSession)
                .filter(UserSession.session_id_hash == digest)
                .first()
                is None
            )
    finally:
        temp.dispose()


def test_create_session_token_generates_unique_sids_per_call(users):
    user_id = users()
    with SessionLocal() as db:
        first = create_session_token(db, user_id)
        second = create_session_token(db, user_id)
    assert first != second
    sids = {_token_sid(first), _token_sid(second)}
    assert len(sids) == 2
    rows = _snapshot_user_rows(user_id)
    assert len(rows) == 2
    assert {row["session_id_hash"] for row in rows} == {
        _sid_hash(sid) for sid in sids
    }


def test_create_session_token_fk_commit_failure_rolls_back(users):
    with SessionLocal() as db:
        with pytest.raises(IntegrityError):
            create_session_token(db, 9_999_999)
        # The session was rolled back and remains usable.
        assert db.query(UserSession).filter(UserSession.user_id == 9_999_999).count() == 0


def test_create_session_token_commit_failure_rolls_back_and_raises(users):
    user_id = users()
    with SessionLocal() as db:
        rolled_back = []
        real_rollback = db.rollback

        def spy_rollback():
            rolled_back.append(True)
            return real_rollback()

        def failing_commit():
            raise OperationalError("INSERT", {}, Exception("commit failed"))

        db.commit = failing_commit
        db.rollback = spy_rollback
        with pytest.raises(OperationalError):
            create_session_token(db, user_id)
        assert rolled_back == [True]
    assert _snapshot_user_rows(user_id) == []


def test_create_session_token_cleanup_runs_after_commit_and_failure_is_swallowed(
    users, monkeypatch
):
    user_id = users()
    fixed_now = datetime.now(timezone.utc)
    observed = {}

    def fake_cleanup(db, *, now=None, **kwargs):
        # Called only after the session commit: another connection sees the row.
        with SessionLocal() as other:
            observed["visible_rows"] = (
                other.query(UserSession)
                .filter(UserSession.user_id == user_id)
                .count()
            )
        observed["now"] = now
        raise RuntimeError("cleanup down")

    monkeypatch.setattr(auth_module, "cleanup_stale_sessions", fake_cleanup)
    with SessionLocal() as db:
        token = create_session_token(db, user_id, now=fixed_now)
    assert observed["visible_rows"] == 1
    assert observed["now"] == fixed_now
    assert _row_for_token(token) is not None


def test_successful_session_creation_cleans_only_stale_rows(users):
    user_id = users()
    other_id = users()
    now = datetime.now(timezone.utc)
    stale_hash = "1" * 64
    active_hash = "2" * 64
    with SessionLocal() as db:
        stale = UserSession(
            user_id=user_id,
            session_id_hash=stale_hash,
            created_at=now - timedelta(days=20),
            expires_at=now - timedelta(days=10),
            revoked_at=None,
        )
        active = UserSession(
            user_id=other_id,
            session_id_hash=active_hash,
            created_at=now - timedelta(days=30),
            expires_at=now + timedelta(days=7),
            revoked_at=None,
        )
        db.add_all([stale, active])
        db.commit()
        stale_id, active_id = stale.id, active.id
        token = create_session_token(db, user_id, now=now)
    with SessionLocal() as db:
        remaining_ids = {
            row[0]
            for row in db.query(UserSession.id)
            .filter(UserSession.id.in_([stale_id, active_id]))
            .all()
        }
        assert remaining_ids == {active_id}
        assert (
            db.query(UserSession)
            .filter(UserSession.session_id_hash == _sid_hash(_token_sid(token)))
            .count()
            == 1
        )


# ---------------------------------------------------------------------------
# Cleanup helper
# ---------------------------------------------------------------------------


def test_cleanup_retention_boundaries_and_active_rows(users):
    user_id = users()
    now = datetime.now(timezone.utc)
    keep = ["a", "b", "c"]
    delete = ["d", "e", "f", "g", "h"]
    rows = [
        # active + unexpired, even though created long ago: keep
        UserSession(
            user_id=user_id,
            session_id_hash="a" * 64,
            created_at=now - timedelta(days=90),
            expires_at=now + timedelta(hours=1),
            revoked_at=None,
        ),
        # expired 6 days ago: within 7-day retention, keep
        UserSession(
            user_id=user_id,
            session_id_hash="b" * 64,
            created_at=now - timedelta(days=13),
            expires_at=now - timedelta(days=6),
            revoked_at=None,
        ),
        # revoked 6 days ago, still unexpired: within retention, keep
        UserSession(
            user_id=user_id,
            session_id_hash="c" * 64,
            created_at=now - timedelta(days=6),
            expires_at=now + timedelta(days=1),
            revoked_at=now - timedelta(days=6),
        ),
        # expired 8 days ago: delete
        UserSession(
            user_id=user_id,
            session_id_hash="d" * 64,
            created_at=now - timedelta(days=15),
            expires_at=now - timedelta(days=8),
            revoked_at=None,
        ),
        # revoked 8 days ago: delete
        UserSession(
            user_id=user_id,
            session_id_hash="e" * 64,
            created_at=now - timedelta(days=8),
            expires_at=now + timedelta(days=1),
            revoked_at=now - timedelta(days=8),
        ),
        # both expired and revoked beyond retention: delete once
        UserSession(
            user_id=user_id,
            session_id_hash="f" * 64,
            created_at=now - timedelta(days=20),
            expires_at=now - timedelta(days=10),
            revoked_at=now - timedelta(days=8),
        ),
        # exactly at the expiry retention cutoff: delete
        UserSession(
            user_id=user_id,
            session_id_hash="g" * 64,
            created_at=now - timedelta(days=14),
            expires_at=now - SESSION_RETENTION,
            revoked_at=None,
        ),
        # exactly at the revocation retention cutoff: delete
        UserSession(
            user_id=user_id,
            session_id_hash="h" * 64,
            created_at=now - timedelta(days=7),
            expires_at=now + timedelta(days=1),
            revoked_at=now - SESSION_RETENTION,
        ),
    ]
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()
        deleted = cleanup_stale_sessions(db, now=now)
        assert deleted == len(delete)
        assert cleanup_stale_sessions(db, now=now) == 0
    remaining = _snapshot_user_rows(user_id)
    assert [row["session_id_hash"][0] for row in remaining] == sorted(keep)


def test_cleanup_batch_capped_at_500_and_idempotent(users):
    user_id = users()
    now = datetime.now(timezone.utc)
    active_hash = f"{10**6:064x}"
    with SessionLocal() as db:
        db.add_all(
            [
                UserSession(
                    user_id=user_id,
                    session_id_hash=f"{i:064x}",
                    created_at=now - timedelta(days=30),
                    expires_at=now - timedelta(days=10),
                    revoked_at=None,
                )
                for i in range(505)
            ]
            + [
                UserSession(
                    user_id=user_id,
                    session_id_hash=active_hash,
                    created_at=now - timedelta(days=1),
                    expires_at=now + timedelta(days=6),
                    revoked_at=None,
                )
            ]
        )
        db.commit()

    assert SESSION_CLEANUP_BATCH_SIZE == 500
    with SessionLocal() as db:
        assert cleanup_stale_sessions(db, now=now, limit=10_000) == 500
    with SessionLocal() as db:
        assert cleanup_stale_sessions(db, now=now, limit=10_000) == 5
    with SessionLocal() as db:
        assert cleanup_stale_sessions(db, now=now) == 0
    remaining = _snapshot_user_rows(user_id)
    assert [row["session_id_hash"] for row in remaining] == [active_hash]


def test_cleanup_limit_is_at_least_one(users):
    user_id = users()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add_all(
            [
                UserSession(
                    user_id=user_id,
                    session_id_hash=f"{i:064x}",
                    created_at=now - timedelta(days=30),
                    expires_at=now - timedelta(days=10),
                    revoked_at=None,
                )
                for i in range(2)
            ]
        )
        db.commit()
        assert cleanup_stale_sessions(db, now=now, limit=0) == 1
        assert cleanup_stale_sessions(db, now=now) == 1


def test_cleanup_commit_failure_rolls_back_and_reraises(users):
    user_id = users()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add(
            UserSession(
                user_id=user_id,
                session_id_hash="9" * 64,
                created_at=now - timedelta(days=30),
                expires_at=now - timedelta(days=10),
                revoked_at=None,
            )
        )
        db.commit()
    with SessionLocal() as db:
        rolled_back = []
        real_rollback = db.rollback

        def spy_rollback():
            rolled_back.append(True)
            return real_rollback()

        def failing_commit():
            raise OperationalError("DELETE", {}, Exception("commit failed"))

        db.commit = failing_commit
        db.rollback = spy_rollback
        with pytest.raises(OperationalError):
            cleanup_stale_sessions(db, now=now)
        assert rolled_back == [True]
    # Rollback restored the deleted row.
    assert len(_snapshot_user_rows(user_id)) == 1


def test_cleanup_on_empty_set_commits_and_returns_zero(users):
    user_id = users()
    with SessionLocal() as db:
        assert cleanup_stale_sessions(db, now=datetime.now(timezone.utc)) == 0
    assert _snapshot_user_rows(user_id) == []


# ---------------------------------------------------------------------------
# Session validation (get_current_user / optional / early-paint helper)
# ---------------------------------------------------------------------------


def test_missing_cookie_returns_not_authenticated():
    client = _client()
    response = client.get("/auth/check")
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.mark.parametrize(
    "case",
    [
        "malformed",
        "legacy_salt",
        "tampered_payload",
        "tampered_signature",
        "list_payload",
        "string_payload",
        "missing_sid",
        "non_string_sid",
        "short_sid",
        "long_sid",
        "bad_sid_chars",
    ],
)
def test_get_current_user_rejects_malformed_tampered_and_legacy_tokens(users, case):
    user_id = users()
    live_token = _issue_session(user_id)
    if case == "malformed":
        token = "not-a-session-token"
    elif case == "legacy_salt":
        token = URLSafeTimedSerializer(
            settings.SECRET_KEY, salt="session"
        ).dumps({"user_id": user_id})
    elif case == "tampered_payload":
        payload, signature = live_token.rsplit(".", 1)
        token = _flip_first_char(payload) + "." + signature
    elif case == "tampered_signature":
        payload, signature = live_token.rsplit(".", 1)
        token = payload + "." + _flip_first_char(signature)
    elif case == "list_payload":
        token = auth_module.serializer.dumps(["not", "a", "dict"])
    elif case == "string_payload":
        token = auth_module.serializer.dumps("not-a-dict")
    elif case == "missing_sid":
        token = auth_module.serializer.dumps({"user_id": user_id})
    elif case == "non_string_sid":
        token = auth_module.serializer.dumps({"sid": 12345})
    elif case == "short_sid":
        token = auth_module.serializer.dumps({"sid": "a" * 42})
    elif case == "long_sid":
        token = auth_module.serializer.dumps({"sid": "a" * 44})
    else:
        token = auth_module.serializer.dumps({"sid": "!" * 43})
    assert token != live_token

    client = _client()
    client.cookies.set(SESSION_COOKIE_NAME, token)
    response = client.get("/auth/check")
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid or expired session"}
    # The user's real live session was not disturbed by invalid cookies.
    good = _client()
    good.cookies.set(SESSION_COOKIE_NAME, live_token)
    assert good.get("/auth/check").status_code == 200


@pytest.mark.parametrize("state", ["unknown", "revoked", "expired", "expires_now"])
def test_get_current_user_rejects_signed_but_inactive_sessions(
    users, state, monkeypatch
):
    user_id = users()
    if state == "unknown":
        token = auth_module.serializer.dumps(
            {"sid": secrets.token_urlsafe(32)}
        )
    elif state == "revoked":
        token = _issue_session(user_id)
        sid = _token_sid(token)
        with SessionLocal() as db:
            row = (
                db.query(UserSession)
                .filter(UserSession.session_id_hash == _sid_hash(sid))
                .one()
            )
            row.revoked_at = datetime.now(timezone.utc)
            db.commit()
    elif state == "expired":
        token = _issue_session(user_id)
        sid = _token_sid(token)
        with SessionLocal() as db:
            row = (
                db.query(UserSession)
                .filter(UserSession.session_id_hash == _sid_hash(sid))
                .one()
            )
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
    else:
        real_now = datetime.now(timezone.utc)
        expiry = (real_now + timedelta(days=7)).replace(microsecond=0)
        token = _issue_session(
            user_id,
            now=expiry - timedelta(seconds=settings.SESSION_COOKIE_MAX_AGE),
        )

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return expiry.replace(tzinfo=None)
                return expiry.astimezone(tz)

        monkeypatch.setattr(auth_module, "datetime", FrozenDatetime)

    client = _client()
    client.cookies.set(SESSION_COOKIE_NAME, token)
    response = client.get("/auth/check")
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid or expired session"}


def test_live_session_authenticates_and_check_does_not_leak_token(users):
    user_id = users()
    token = _issue_session(user_id)
    client = _client()
    client.cookies.set(SESSION_COOKIE_NAME, token)
    response = client.get("/auth/check")
    assert response.status_code == 200
    data = response.json()
    assert data["authenticated"] is True
    assert data["id"] == user_id
    assert token not in response.text
    assert _token_sid(token) not in response.text
    assert "user_id" not in data  # response keeps its existing shape


def test_optional_auth_returns_user_or_none_for_session_states(users):
    user_id = users()
    token = _issue_session(user_id)
    with SessionLocal() as db:
        assert get_current_user_optional(_request_with_cookie(None), db) is None
        invalid = auth_module.serializer.dumps(
            {"sid": secrets.token_urlsafe(32)}
        )
        assert get_current_user_optional(_request_with_cookie(invalid), db) is None
        legacy = URLSafeTimedSerializer(
            settings.SECRET_KEY, salt="session"
        ).dumps({"user_id": user_id})
        assert get_current_user_optional(_request_with_cookie(legacy), db) is None
        found = get_current_user_optional(_request_with_cookie(token), db)
        assert found is not None and found.id == user_id


def test_optional_auth_only_catches_401_http_exceptions(monkeypatch, users):
    def raise_exc(exc):
        def _raise(request, db):
            raise exc

        return _raise

    request = _request_with_cookie(None)
    monkeypatch.setattr(
        auth_module,
        "get_current_user",
        raise_exc(HTTPException(status_code=401, detail="expired")),
    )
    assert get_current_user_optional(request, None) is None

    for exc in (
        HTTPException(status_code=403, detail="forbidden"),
        HTTPException(status_code=500, detail="db unavailable"),
        OperationalError("SELECT 1", {}, Exception("db down")),
        RuntimeError("unexpected"),
    ):
        monkeypatch.setattr(
            auth_module, "get_current_user", raise_exc(exc)
        )
        with pytest.raises(type(exc)):
            get_current_user_optional(request, None)


def test_database_errors_propagate_and_fail_closed_at_http_layer(users):
    user_id = users()
    token = _issue_session(user_id)

    class BrokenDB:
        def query(self, *args, **kwargs):
            raise OperationalError("SELECT 1", {}, Exception("db down"))

        def rollback(self):
            pass

    broken = BrokenDB()
    with pytest.raises(OperationalError):
        get_current_user(_request_with_cookie(token), broken)
    with pytest.raises(OperationalError):
        get_current_user_optional(_request_with_cookie(token), broken)

    app.dependency_overrides[get_db] = lambda: broken
    client = _client(raise_server_exceptions=False)
    client.cookies.set(SESSION_COOKIE_NAME, token)

    required = client.get("/auth/check")
    assert required.status_code == 500
    assert required.json() == {"detail": "Internal server error"}

    # Optional-auth route must also fail closed, never as anonymous success.
    optional = client.get("/api/projects/1")
    assert optional.status_code == 500
    assert optional.json() == {"detail": "Internal server error"}


def test_session_cookie_is_valid_is_signature_and_age_only_cosmetic(users):
    user_id = users()
    live = _issue_session(user_id)
    # Revoke the DB row while keeping a fresh, valid signature.
    with SessionLocal() as db:
        sid = _token_sid(live)
        row = (
            db.query(UserSession)
            .filter(UserSession.session_id_hash == _sid_hash(sid))
            .one()
        )
        row.revoked_at = datetime.now(timezone.utc)
        db.commit()

    assert session_cookie_is_valid(_request_with_cookie(live)) is True
    client = _client()
    client.cookies.set(SESSION_COOKIE_NAME, live)
    assert client.get("/auth/check").status_code == 401
    # Cosmetic first-paint stamp only; the authoritative check still says no.
    page = client.get("/")
    assert page.status_code == 200
    assert 'data-auth="in"' in page.text

    # Unknown, but properly signed sid: same cosmetic-only behavior.
    unknown = auth_module.serializer.dumps(
        {"sid": secrets.token_urlsafe(32)}
    )
    assert session_cookie_is_valid(_request_with_cookie(unknown)) is True
    client_unknown = _client()
    client_unknown.cookies.set(SESSION_COOKIE_NAME, unknown)
    assert client_unknown.get("/auth/check").status_code == 401

    # Legacy, malformed, tampered, and missing cookies are never even hints.
    legacy = URLSafeTimedSerializer(
        settings.SECRET_KEY, salt="session"
    ).dumps({"user_id": user_id})
    payload, signature = live.rsplit(".", 1)
    for bad in (
        None,
        "garbage",
        legacy,
        _flip_first_char(payload) + "." + signature,
    ):
        assert session_cookie_is_valid(_request_with_cookie(bad)) is False


def test_legacy_cookie_is_invalidated_everywhere_without_grace_period(users):
    user_id = users()
    legacy = URLSafeTimedSerializer(
        settings.SECRET_KEY, salt="session"
    ).dumps({"user_id": user_id})
    client = _client()
    client.cookies.set(SESSION_COOKIE_NAME, legacy)
    check = client.get("/auth/check")
    assert check.status_code == 401
    page = client.get("/")
    assert page.status_code == 200
    assert 'data-auth="in"' not in page.text


# ---------------------------------------------------------------------------
# POST /auth/logout and GET fallbacks
# ---------------------------------------------------------------------------


def test_post_logout_revokes_only_presented_session_and_clears_cookies(users):
    user_id = users()
    token_a = _issue_session(user_id)
    token_b = _issue_session(user_id)

    client = _client()
    _give_client_session(client, token_a)
    response = client.post("/auth/logout")

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    _assert_auth_cookies_cleared(response)

    # Commit is visible in a fresh session: A revoked, B untouched.
    row_a = _row_for_token(token_a)
    row_b = _row_for_token(token_b)
    assert row_a is not None and row_a["revoked_at"] is not None
    assert row_b is not None and row_b["revoked_at"] is None

    other = _client()
    other.cookies.set(SESSION_COOKIE_NAME, token_b)
    assert other.get("/auth/check").status_code == 200

    revoked = _client()
    revoked.cookies.set(SESSION_COOKIE_NAME, token_a)
    check = revoked.get("/auth/check")
    assert check.status_code == 401
    assert check.json() == {"detail": "Invalid or expired session"}


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "malformed",
        "legacy",
        "unknown",
        "tampered",
        "revoked",
        "old_signature",
    ],
)
def test_post_logout_is_idempotent_across_cookie_states(
    users, kind, monkeypatch
):
    user_id = users()
    client = _client()
    csrf = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    client.headers["X-CSRF-Token"] = csrf

    old_revoked_at = None
    sid = None
    untouched_sid = None

    if kind == "missing":
        pass
    elif kind == "malformed":
        client.cookies.set(SESSION_COOKIE_NAME, "not-a-token")
    elif kind == "legacy":
        legacy = URLSafeTimedSerializer(
            settings.SECRET_KEY, salt="session"
        ).dumps({"user_id": user_id})
        client.cookies.set(SESSION_COOKIE_NAME, legacy)
    elif kind == "unknown":
        client.cookies.set(
            SESSION_COOKIE_NAME,
            auth_module.serializer.dumps(
                {"sid": secrets.token_urlsafe(32)}
            ),
        )
    elif kind == "tampered":
        good = _issue_session(user_id)
        untouched_sid = _token_sid(good)
        payload, signature = good.rsplit(".", 1)
        client.cookies.set(
            SESSION_COOKIE_NAME, _flip_first_char(payload) + "." + signature
        )
    elif kind == "revoked":
        token = _issue_session(user_id)
        sid = _token_sid(token)
        old_revoked_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        with SessionLocal() as db:
            row = (
                db.query(UserSession)
                .filter(UserSession.session_id_hash == _sid_hash(sid))
                .one()
            )
            row.revoked_at = old_revoked_at
            db.commit()
        client.cookies.set(SESSION_COOKIE_NAME, token)
    else:  # old_signature
        sid = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        with SessionLocal() as db:
            db.add(
                UserSession(
                    user_id=user_id,
                    session_id_hash=_sid_hash(sid),
                    created_at=now - timedelta(days=8),
                    expires_at=now + timedelta(days=1),
                    revoked_at=None,
                )
            )
            db.commit()
        with monkeypatch.context() as patch:
            old_ts = int(time.time()) - settings.SESSION_COOKIE_MAX_AGE - 3600
            patch.setattr(
                TimestampSigner, "get_timestamp", lambda self: old_ts
            )
            expired_token = auth_module.serializer.dumps({"sid": sid})
        with pytest.raises(SignatureExpired):
            auth_module.serializer.loads(
                expired_token, max_age=settings.SESSION_COOKIE_MAX_AGE
            )
        client.cookies.set(SESSION_COOKIE_NAME, expired_token)
        untouched_sid = sid

    response = client.post("/auth/logout")
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    _assert_auth_cookies_cleared(response)

    if kind == "revoked":
        row = _row_snapshot_by_sid(sid)
        assert row is not None
        # The already-revoked row keeps its original revocation time.
        assert _utc(row["revoked_at"]) == _utc(old_revoked_at)
    elif untouched_sid is not None:
        row = _row_snapshot_by_sid(untouched_sid)
        assert row is not None
        if kind == "old_signature":
            # Signature valid (without max-age) even though the cookie aged out.
            assert row["revoked_at"] is not None
        else:
            # Tampered signature is rejected and the real row is untouched.
            assert row["revoked_at"] is None


def test_post_logout_requires_csrf_and_preserves_session_and_cookies(users):
    user_id = users()
    token = _issue_session(user_id)
    cases = [
        (None, None),  # neither cookie nor header
        ("only-cookie", None),  # cookie set, header missing
        ("cookie-token", "wrong-token"),  # mismatched header
    ]
    for cookie, header in cases:
        client = _client()
        client.cookies.set(SESSION_COOKIE_NAME, token)
        if cookie is not None:
            client.cookies.set(CSRF_COOKIE_NAME, cookie)
        if header is not None:
            client.headers["X-CSRF-Token"] = header
        response = client.post("/auth/logout")
        assert response.status_code == 403
        assert response.json() == {"detail": "Invalid or missing CSRF token"}
        assert response.headers.get_list("set-cookie") == []
        assert client.cookies.get(SESSION_COOKIE_NAME) == token
        assert _row_for_token(token)["revoked_at"] is None

    good = _client()
    good.cookies.set(SESSION_COOKIE_NAME, token)
    assert good.get("/auth/check").status_code == 200


@pytest.mark.parametrize("mode", ["query", "commit"])
def test_post_logout_failure_returns_503_and_keeps_cookies_intact(users, mode):
    user_id = users()
    token = _issue_session(user_id)
    csrf = "csrf-value"
    inner = SessionLocal()
    proxy = _FailingSession(
        inner,
        fail_query_at=1 if mode == "query" else None,
        fail_commit=(mode == "commit"),
    )
    app.dependency_overrides[get_db] = lambda: proxy
    try:
        client = _client()
        client.cookies.set(SESSION_COOKIE_NAME, token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        client.headers["X-CSRF-Token"] = csrf
        response = client.post("/auth/logout")
        assert response.status_code == 503
        assert response.json() == {
            "detail": "Unable to log out. Please try again."
        }
        assert response.headers.get_list("set-cookie") == []
        assert client.cookies.get(SESSION_COOKIE_NAME) == token
        assert client.cookies.get(CSRF_COOKIE_NAME) == csrf
        assert proxy.rolled_back is True
    finally:
        inner.close()

    # Nothing was committed; the session is still valid.
    assert _row_for_token(token)["revoked_at"] is None
    good = _client()
    good.cookies.set(SESSION_COOKIE_NAME, token)
    assert good.get("/auth/check").status_code == 200


def test_post_logout_is_rate_limited_to_10_per_minute():
    client = _client()
    client.cookies.set(CSRF_COOKIE_NAME, "rl-csrf")
    client.headers["X-CSRF-Token"] = "rl-csrf"
    for index in range(10):
        # A success clears the CSRF cookie; restore it for the next request.
        client.cookies.set(CSRF_COOKIE_NAME, "rl-csrf")
        response = client.post("/auth/logout")
        assert response.status_code == 303
        assert response.headers["RateLimit-Limit"] == "10"
        assert response.headers["RateLimit-Remaining"] == str(9 - index)
    client.cookies.set(CSRF_COOKIE_NAME, "rl-csrf")
    limited = client.post("/auth/logout")
    assert limited.status_code == 429
    assert limited.json() == {
        "detail": "Too many requests. Please slow down."
    }
    assert limited.headers["RateLimit-Limit"] == "10"
    assert limited.headers["RateLimit-Remaining"] == "0"
    assert limited.headers.get_list("set-cookie") == []


def test_get_logout_is_405_and_logout_confirm_is_safe_read_only(users):
    user_id = users()
    token = _issue_session(user_id)
    client = _client()
    _give_client_session(client, token)

    get_logout = client.get("/auth/logout")
    assert get_logout.status_code == 405
    assert get_logout.headers.get_list("set-cookie") == []
    assert _row_for_token(token)["revoked_at"] is None
    assert client.get("/auth/check").status_code == 200

    confirm = client.get("/auth/logout-confirm")
    assert confirm.status_code == 200
    assert "text/html" in confirm.headers["content-type"]
    assert "no-store" in confirm.headers["cache-control"]
    assert confirm.headers["referrer-policy"] == "no-referrer"
    assert "JavaScript is required to log out" in confirm.text
    assert "No session was changed by opening this page" in confirm.text
    assert 'href="/"' in confirm.text
    assert token not in confirm.text
    assert confirm.headers.get_list("set-cookie") == []
    assert _row_for_token(token)["revoked_at"] is None
    assert client.get("/auth/check").status_code == 200


# ---------------------------------------------------------------------------
# POST /auth/logout-all
# ---------------------------------------------------------------------------


def test_logout_all_revokes_all_sessions_for_current_user_only(users):
    user_a = users()
    user_b = users()
    token_a1 = _issue_session(user_a)
    token_a2 = _issue_session(user_a)
    token_a_old = _issue_session(user_a)
    token_b = _issue_session(user_b)

    old_revoked_at = datetime.now(timezone.utc) - timedelta(days=2)
    with SessionLocal() as db:
        row = (
            db.query(UserSession)
            .filter(UserSession.session_id_hash == _sid_hash(_token_sid(token_a_old)))
            .one()
        )
        row.revoked_at = old_revoked_at
        db.commit()

    before = datetime.now(timezone.utc)
    client = _client()
    _give_client_session(client, token_a1)
    response = client.post("/auth/logout-all")
    after = datetime.now(timezone.utc)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    _assert_auth_cookies_cleared(response)

    for token in (token_a1, token_a2):
        row = _row_for_token(token)
        assert row["revoked_at"] is not None
        assert before <= _utc(row["revoked_at"]) <= after

    old_row = _row_for_token(token_a_old)
    assert _utc(old_row["revoked_at"]) == _utc(old_revoked_at)

    b_row = _row_for_token(token_b)
    assert b_row["revoked_at"] is None

    for token in (token_a1, token_a2):
        browser = _client()
        browser.cookies.set(SESSION_COOKIE_NAME, token)
        check = browser.get("/auth/check")
        assert check.status_code == 401
        assert check.json() == {"detail": "Invalid or expired session"}

    browser_b = _client()
    browser_b.cookies.set(SESSION_COOKIE_NAME, token_b)
    assert browser_b.get("/auth/check").status_code == 200


def test_logout_all_requires_auth_and_csrf(users):
    user_id = users()
    token = _issue_session(user_id)

    anonymous = _client()
    anonymous.cookies.set(CSRF_COOKIE_NAME, "csrf-value")
    anonymous.headers["X-CSRF-Token"] = "csrf-value"
    no_session = anonymous.post("/auth/logout-all")
    assert no_session.status_code == 401
    assert no_session.json() == {"detail": "Not authenticated"}
    assert no_session.headers.get_list("set-cookie") == []

    for cookie, header in ((None, None), ("csrf-value", "wrong")):
        client = _client()
        client.cookies.set(SESSION_COOKIE_NAME, token)
        if cookie is not None:
            client.cookies.set(CSRF_COOKIE_NAME, cookie)
        if header is not None:
            client.headers["X-CSRF-Token"] = header
        response = client.post("/auth/logout-all")
        assert response.status_code == 403
        assert response.json() == {"detail": "Invalid or missing CSRF token"}
        assert response.headers.get_list("set-cookie") == []
        assert client.cookies.get(SESSION_COOKIE_NAME) == token
        assert _row_for_token(token)["revoked_at"] is None


@pytest.mark.parametrize("mode", ["query", "commit"])
def test_logout_all_failure_returns_503_and_keeps_cookies_intact(users, mode):
    user_id = users()
    token = _issue_session(user_id)
    csrf = "csrf-value"
    inner = SessionLocal()
    proxy = _FailingSession(
        inner,
        fail_query_at=2 if mode == "query" else None,
        fail_commit=(mode == "commit"),
    )
    app.dependency_overrides[get_db] = lambda: proxy
    try:
        client = _client()
        client.cookies.set(SESSION_COOKIE_NAME, token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        client.headers["X-CSRF-Token"] = csrf
        response = client.post("/auth/logout-all")
        assert response.status_code == 503
        assert response.json() == {
            "detail": "Unable to log out. Please try again."
        }
        assert response.headers.get_list("set-cookie") == []
        assert client.cookies.get(SESSION_COOKIE_NAME) == token
        assert client.cookies.get(CSRF_COOKIE_NAME) == csrf
        assert proxy.rolled_back is True
    finally:
        inner.close()

    assert _row_for_token(token)["revoked_at"] is None
    good = _client()
    good.cookies.set(SESSION_COOKIE_NAME, token)
    assert good.get("/auth/check").status_code == 200


def test_logout_all_is_rate_limited_to_5_per_5_minutes(users):
    from types import SimpleNamespace

    user_id = users()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user_id)
    client = _client()
    client.headers["X-CSRF-Token"] = "rl-all-csrf"
    for index in range(5):
        client.cookies.set(CSRF_COOKIE_NAME, "rl-all-csrf")
        response = client.post("/auth/logout-all")
        assert response.status_code == 303
        assert response.headers["RateLimit-Limit"] == "5"
        assert response.headers["RateLimit-Remaining"] == str(4 - index)
    client.cookies.set(CSRF_COOKIE_NAME, "rl-all-csrf")
    limited = client.post("/auth/logout-all")
    assert limited.status_code == 429
    assert limited.json() == {
        "detail": "Too many requests. Please slow down."
    }
    assert limited.headers["RateLimit-Limit"] == "5"
    assert limited.headers["RateLimit-Remaining"] == "0"
    assert limited.headers.get_list("set-cookie") == []


# ---------------------------------------------------------------------------
# GitHub OAuth callback
# ---------------------------------------------------------------------------


class _FakeGithubResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _GithubStub:
    def __init__(self, github_id, login):
        self.github_id = github_id
        self.login = login
        self.token_calls = 0

    def install(self, monkeypatch):
        outer = self

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, **kwargs):
                outer.token_calls += 1
                return _FakeGithubResponse({"access_token": "ghs_test_token"})

            async def get(self, url, **kwargs):
                if url.rstrip("/").endswith("/user/emails"):
                    return _FakeGithubResponse([])
                return _FakeGithubResponse(
                    {
                        "id": outer.github_id,
                        "login": outer.login,
                        "avatar_url": "https://avatars.example/u.png",
                    }
                )

        monkeypatch.setattr("httpx.AsyncClient", FakeAsyncClient)


def _oauth_start(client):
    response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code in (302, 307)
    query = parse_qs(urlparse(response.headers["location"]).query)
    return query["state"][0]


def _oauth_callback(client, state):
    query = urlencode({"code": "test-code", "state": state})
    return client.get(f"/auth/callback?{query}", follow_redirects=False)


def test_github_callback_commits_session_before_cookie(monkeypatch):
    github_id = 900_000_000 + uuid.uuid4().int % 100_000_000
    stub = _GithubStub(github_id, f"gh_{uuid.uuid4().hex[:10]}")
    stub.install(monkeypatch)
    try:
        client = _client()
        state = _oauth_start(client)
        response = _oauth_callback(client, state)
        assert response.status_code in (302, 307)
        assert response.headers["location"] == "/"

        token = _session_cookie_from_response(response)
        sid = _token_sid(token)
        digest = _sid_hash(sid)
        with SessionLocal() as db:
            user = db.query(User).filter(User.github_id == github_id).one()
            row = (
                db.query(UserSession)
                .filter(UserSession.session_id_hash == digest)
                .one()
            )
            user_id = user.id
            assert row.user_id == user_id
            assert row.revoked_at is None
            assert row.session_id_hash != sid
            assert sid not in row.session_id_hash
            assert _utc(row.expires_at) - _utc(row.created_at) == timedelta(
                seconds=settings.SESSION_COOKIE_MAX_AGE
            )
            assert _utc(row.expires_at) > datetime.now(timezone.utc)

        browser = _client()
        browser.cookies.set(SESSION_COOKIE_NAME, token)
        check = browser.get("/auth/check")
        assert check.status_code == 200
        assert check.json()["id"] == user_id
        assert token not in check.text
    finally:
        _cleanup_github_user(github_id)


def test_github_callback_session_commit_failure_returns_controlled_500(monkeypatch):
    github_id = 900_000_000 + uuid.uuid4().int % 100_000_000
    stub = _GithubStub(github_id, f"gh_{uuid.uuid4().hex[:10]}")
    stub.install(monkeypatch)

    def fail_on_user_session(session):
        if any(isinstance(obj, UserSession) for obj in session.new):
            raise RuntimeError("simulated session commit failure")

    event.listen(OrmSession, "before_commit", fail_on_user_session)
    listener_installed = True
    try:
        client = _client()
        state = _oauth_start(client)
        response = _oauth_callback(client, state)
        assert response.status_code == 500
        assert response.json() == {"detail": "Internal server error"}
        assert "critique_session" not in response.cookies
        assert "critique_csrf" not in response.cookies
        header_text = ";".join(response.headers.get_list("set-cookie"))
        assert "critique_session=" not in header_text
        assert "critique_csrf=" not in header_text

        with SessionLocal() as db:
            user = db.query(User).filter(User.github_id == github_id).first()
            assert user is not None
            assert (
                db.query(UserSession)
                .filter(UserSession.user_id == user.id)
                .count()
                == 0
            )

        # The accepted OAuth state was consumed even though sign-in failed.
        calls_before = stub.token_calls
        replay = _oauth_callback(client, state)
        assert replay.status_code == 400
        assert replay.json() == {"detail": "Invalid or missing OAuth state"}
        assert stub.token_calls == calls_before

        event.remove(OrmSession, "before_commit", fail_on_user_session)
        listener_installed = False

        # A fresh login attempt still succeeds.
        state2 = _oauth_start(client)
        retry = _oauth_callback(client, state2)
        assert retry.status_code in (302, 307)
        assert _session_cookie_from_response(retry)
    finally:
        if listener_installed:
            event.remove(OrmSession, "before_commit", fail_on_user_session)
        _cleanup_github_user(github_id)


def test_github_callback_cleanup_failure_still_signs_in(monkeypatch):
    github_id = 900_000_000 + uuid.uuid4().int % 100_000_000
    stub = _GithubStub(github_id, f"gh_{uuid.uuid4().hex[:10]}")
    stub.install(monkeypatch)
    monkeypatch.setattr(
        auth_module,
        "cleanup_stale_sessions",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("cleanup failed")),
    )
    try:
        client = _client()
        state = _oauth_start(client)
        response = _oauth_callback(client, state)
        assert response.status_code in (302, 307)
        token = _session_cookie_from_response(response)
        row = _row_for_token(token)
        assert row is not None
        assert row["revoked_at"] is None
    finally:
        _cleanup_github_user(github_id)


# ---------------------------------------------------------------------------
# Magic-link verification
# ---------------------------------------------------------------------------


def test_magic_link_verify_commits_session_row_before_cookie():
    email = _unique_email()
    raw = _insert_magic_token(email)
    client = _client()
    visitor_id = None
    try:
        csrf = _open_verify_page(client, raw)
        visitor_id = client.cookies.get(VISITOR_COOKIE_NAME)
        before = datetime.now(timezone.utc)
        response = client.post(
            "/auth/email/verify",
            data={"token": raw, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code in (302, 303, 307)

        token = _session_cookie_from_response(response)
        sid = _token_sid(token)
        digest = _sid_hash(sid)
        with SessionLocal() as db:
            login_token = (
                db.query(EmailLoginToken)
                .filter(EmailLoginToken.email == email)
                .one()
            )
            assert login_token.used_at is not None
            user = db.query(User).filter(User.email == email).one()
            assert user.email_verified_at is not None
            row = (
                db.query(UserSession)
                .filter(UserSession.session_id_hash == digest)
                .one()
            )
            user_id = user.id
            assert row.user_id == user_id
            assert row.revoked_at is None
            assert row.session_id_hash != sid
            assert sid not in row.session_id_hash
            assert _utc(row.expires_at) - _utc(row.created_at) == timedelta(
                seconds=settings.SESSION_COOKIE_MAX_AGE
            )
            assert _utc(row.expires_at) > before

        browser = _client()
        browser.cookies.set(SESSION_COOKIE_NAME, token)
        check = browser.get("/auth/check")
        assert check.status_code == 200
        assert check.json()["id"] == user_id
        assert token not in check.text
    finally:
        _cleanup_email(email, visitor_id=visitor_id)


def test_magic_link_verify_commit_failure_rolls_back_token_and_session():
    email = _unique_email()
    raw = _insert_magic_token(email)
    client = _client(raise_server_exceptions=False)
    visitor_id = None

    with SessionLocal() as db:
        sessions_before = db.query(UserSession).count()

    def fail_on_user_session(session):
        if any(isinstance(obj, UserSession) for obj in session.new):
            raise RuntimeError("simulated session commit failure")

    event.listen(OrmSession, "before_commit", fail_on_user_session)
    listener_installed = True
    try:
        csrf = _open_verify_page(client, raw)
        visitor_id = client.cookies.get(VISITOR_COOKIE_NAME)
        response = client.post(
            "/auth/email/verify",
            data={"token": raw, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code == 500
        assert response.json() == {"detail": "Internal server error"}
        assert "critique_session" not in response.cookies
        assert "critique_csrf" not in response.cookies

        with SessionLocal() as db:
            login_token = (
                db.query(EmailLoginToken)
                .filter(EmailLoginToken.email == email)
                .one()
            )
            assert login_token.used_at is None
            assert db.query(User).filter(User.email == email).first() is None
            assert db.query(UserSession).count() == sessions_before

        event.remove(OrmSession, "before_commit", fail_on_user_session)
        listener_installed = False

        # The same link still works once the failure is gone.
        csrf2 = _open_verify_page(client, raw)
        retry = client.post(
            "/auth/email/verify",
            data={"token": raw, "csrf_token": csrf2},
            follow_redirects=False,
        )
        assert retry.status_code in (302, 303, 307)
        token = _session_cookie_from_response(retry)
        assert _row_for_token(token) is not None
    finally:
        if listener_installed:
            event.remove(OrmSession, "before_commit", fail_on_user_session)
        _cleanup_email(email, visitor_id=visitor_id)


def test_magic_link_verify_cleanup_failure_does_not_block_sign_in(monkeypatch):
    email = _unique_email()
    raw = _insert_magic_token(email)
    monkeypatch.setattr(
        auth_module,
        "cleanup_stale_sessions",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("cleanup failed")),
    )
    client = _client()
    visitor_id = None
    try:
        csrf = _open_verify_page(client, raw)
        visitor_id = client.cookies.get(VISITOR_COOKIE_NAME)
        response = client.post(
            "/auth/email/verify",
            data={"token": raw, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code in (302, 303, 307)
        token = _session_cookie_from_response(response)
        assert _row_for_token(token) is not None
        with SessionLocal() as db:
            login_token = (
                db.query(EmailLoginToken)
                .filter(EmailLoginToken.email == email)
                .one()
            )
            assert login_token.used_at is not None
    finally:
        _cleanup_email(email, visitor_id=visitor_id)


# ---------------------------------------------------------------------------
# Rate-limit configuration and documentation
# ---------------------------------------------------------------------------


def test_logout_rate_limit_configuration_and_api_docs():
    assert RATE_LIMITS["logout"] == {"max_requests": 10, "window": 60}
    assert RATE_LIMITS["logout_all"] == {"max_requests": 5, "window": 300}

    docs = DOC_API.read_text(encoding="utf-8")
    normalized = " ".join(docs.split())
    assert "| `logout` | 10 requests / 60 s |" in docs
    assert "| `logout_all` | 5 requests / 5 min |" in docs
    for phrase in (
        "`session_v2`",
        "user_sessions",
        "ON DELETE CASCADE",
        "7-day",
        "Per-session logout",
        "Logout all",
        "revokes every active session belonging to the authenticated user",
        "Unable to log out. Please try again.",
        "in process memory",
        "not shared across workers",
        "no dual-read grace period",
        "Expired or revoked rows are retained for 7 days",
        "at most 500 rows",
        "no scheduled cleanup job",
        "GET | `/auth/logout-confirm`",
        "POST | `/auth/logout`",
        "POST | `/auth/logout-all`",
    ):
        assert phrase.lower() in normalized.lower(), phrase


# ---------------------------------------------------------------------------
# Frontend logout behaviour (Node rendering harness)
# ---------------------------------------------------------------------------


def _run_page(tmp_path, page, calls, fetch=None, cookie=None):
    scenario = {
        "page": (FRONTEND_DIR / page).as_posix(),
        "calls": calls,
        "read": {"created": True},
        "fetch": fetch or {},
        "location": "/",
    }
    scenario_file = tmp_path / "scenario.json"
    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
    proc = subprocess.run(
        ["node", str(HARNESS), str(scenario_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, f"harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["errors"] == [], f"page script errors: {result['errors']}"
    return result


def test_every_logout_anchor_points_to_safe_confirm_page_and_keeps_markup():
    for page in LOGOUT_PAGES:
        html = (FRONTEND_DIR / page).read_text(encoding="utf-8")
        assert 'href="/auth/logout-confirm"' in html, page
        assert 'href="/auth/logout"' not in html, page
        logout_tag = re.search(r'<a[^>]*id="logout-btn"[^>]*>', html).group(0)
        assert 'href="/auth/logout-confirm"' in logout_tag, page
        assert 'class="btn-nav"' in logout_tag, page
        assert "/static/ui.js" in html, page


def test_ui_logout_code_never_clears_cookies_client_side():
    source = UI_JS.read_text(encoding="utf-8")
    start = source.index("function handleLogoutClick")
    end = source.index("function initSharedUI")
    snippet = source[start:end]
    assert "fetch('/auth/logout'" in snippet
    assert "method: 'POST'" in snippet
    assert "credentials: 'same-origin'" in snippet
    assert "'X-CSRF-Token': readCsrfToken()" in snippet
    assert "window.location.assign('/')" in snippet
    assert "Unable to log out. Please try again." in snippet
    assert "event.preventDefault()" in snippet
    assert "event.button" in snippet and "event.ctrlKey" in snippet
    assert "document.cookie" not in snippet
    assert "critique_session" not in snippet
    assert "critique_csrf" not in snippet


class TestLogoutFrontendUI:
    @pytest.mark.parametrize("page", LOGOUT_PAGES)
    @pytest.mark.parametrize("status", [200, 303])
    def test_ordinary_click_posts_with_csrf_and_navigates_home(
        self, tmp_path, page, status
    ):
        result = _run_page(
            tmp_path,
            page,
            [{"dispatchDocumentClickId": "logout-btn"}],
            fetch={"/auth/logout": {"status": status, "body": {}}},
        )
        assert result["locationAssignments"] == ["/"]
        assert result["navigations"] == ["/"]
        assert result["clicks"] == [
            {
                "id": "logout-btn",
                "tag": "A",
                "type": "click",
                "button": 0,
                "ctrlKey": False,
                "metaKey": False,
                "shiftKey": False,
                "altKey": False,
                "defaultPrevented": True,
                "propagationStopped": False,
            }
        ]
        logout_requests = [
            request
            for request in result["requests"]
            if request["url"] == "/auth/logout"
        ]
        assert logout_requests == [
            {
                "url": "/auth/logout",
                "method": "POST",
                "body": "",
                "credentials": "same-origin",
                "headers": {"X-CSRF-Token": "test-token"},
            }
        ]
        assert result["toasts"] == []

    @pytest.mark.parametrize(
        "route_spec",
        [
            {"status": 403, "body": {"detail": "Invalid or missing CSRF token"}},
            {
                "status": 503,
                "body": {"detail": "Unable to log out. Please try again."},
            },
            {"status": 500, "body": {"detail": "Internal server error"}},
            {"networkError": True},
        ],
    )
    def test_failure_shows_error_toast_keeps_cookies_and_stays(
        self, tmp_path, route_spec
    ):
        result = _run_page(
            tmp_path,
            "index.html",
            [
                {"dispatchDocumentClickId": "logout-btn"},
                {"evaluate": "document.cookie", "as": "cookieAfter"},
            ],
            fetch={"/auth/logout": route_spec},
        )
        assert result["locationAssignments"] == []
        assert result["toasts"] == [
            {
                "message": "Unable to log out. Please try again.",
                "type": "error",
            }
        ]
        assert result["values"]["cookieAfter"] == "critique_csrf=test-token"
        posts = [
            request
            for request in result["requests"]
            if request["url"] == "/auth/logout"
        ]
        assert len(posts) == 1
        assert posts[0]["method"] == "POST"
        assert posts[0]["credentials"] == "same-origin"
        assert posts[0]["headers"] == {"X-CSRF-Token": "test-token"}
        assert result["clicks"][0]["defaultPrevented"] is True

    def test_duplicate_clicks_while_in_flight_send_one_post(self, tmp_path):
        result = _run_page(
            tmp_path,
            "index.html",
            [
                {"dispatchDocumentClickId": "logout-btn"},
                {"dispatchDocumentClickId": "logout-btn"},
            ],
            fetch={"/auth/logout": {"pending": True}},
        )
        posts = [
            request
            for request in result["requests"]
            if request["url"] == "/auth/logout"
        ]
        assert len(posts) == 1
        assert result["locationAssignments"] == []
        assert len(result["clicks"]) == 2
        assert all(click["defaultPrevented"] for click in result["clicks"])
        assert result["toasts"] == []

    def test_guard_resets_after_failure_so_retry_succeeds(self, tmp_path):
        result = _run_page(
            tmp_path,
            "index.html",
            [
                {"dispatchDocumentClickId": "logout-btn"},
                {"dispatchDocumentClickId": "logout-btn"},
            ],
            fetch={
                "/auth/logout": [
                    {
                        "status": 503,
                        "body": {"detail": "Unable to log out. Please try again."},
                    },
                    {"status": 200, "body": {}},
                ]
            },
        )
        posts = [
            request
            for request in result["requests"]
            if request["url"] == "/auth/logout"
        ]
        assert len(posts) == 2
        assert result["toasts"] == [
            {"message": "Unable to log out. Please try again.", "type": "error"}
        ]
        assert result["locationAssignments"] == ["/"]

    @pytest.mark.parametrize(
        "options",
        [
            {"ctrlKey": True},
            {"metaKey": True},
            {"shiftKey": True},
            {"altKey": True},
            {"button": 1},
            {"button": 2},
        ],
    )
    def test_modified_or_non_left_click_is_not_intercepted(
        self, tmp_path, options
    ):
        call = {"dispatchDocumentClickId": "logout-btn"}
        call.update(options)
        result = _run_page(
            tmp_path,
            "index.html",
            [call],
            fetch={"/auth/logout": {"status": 200, "body": {}}},
        )
        posts = [
            request
            for request in result["requests"]
            if request["url"] == "/auth/logout"
        ]
        assert posts == []
        assert result["locationAssignments"] == []
        assert len(result["clicks"]) == 1
        click = result["clicks"][0]
        assert click["defaultPrevented"] is False
        for key, value in options.items():
            assert click[key] == value
        assert result["toasts"] == []

    def test_other_clicks_are_not_treated_as_logout(self, tmp_path):
        result = _run_page(
            tmp_path,
            "index.html",
            [{"dispatchDocumentClickId": "nav-my-projects"}],
            fetch={"/auth/logout": {"status": 200, "body": {}}},
        )
        posts = [
            request
            for request in result["requests"]
            if request["url"] == "/auth/logout"
        ]
        assert posts == []
        assert result["locationAssignments"] == []
        assert result["clicks"][0]["defaultPrevented"] is False
