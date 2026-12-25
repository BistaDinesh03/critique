import asyncio
from contextlib import contextmanager
import logging
import time
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker, declarative_base
from app.config import settings

logger = logging.getLogger(__name__)

# Idle pooled connections are released at this interval after the last checked
# out/in connection. This check is local only and executes no SQL.
POOL_REAP_INTERVAL_SECONDS = 30.0
_pool_last_activity = None


def get_engine_kwargs(database_url: str = None, config=None) -> dict:
    """Return engine keyword arguments based on the database URL and config settings."""
    cfg = config or settings
    url = database_url if database_url is not None else cfg.DATABASE_URL
    if url.startswith("sqlite"):
        return {"connect_args": {"check_same_thread": False}}
    return {
        "pool_size": getattr(cfg, "DB_POOL_SIZE", 5),
        "max_overflow": getattr(cfg, "DB_MAX_OVERFLOW", 10),
        "pool_timeout": getattr(cfg, "DB_POOL_TIMEOUT", 30),
        "pool_recycle": getattr(cfg, "DB_POOL_RECYCLE", 1800),
        "pool_pre_ping": True,
    }


if settings.DATABASE_URL.startswith("sqlite"):
    engine = create_engine(
        settings.DATABASE_URL,
        **get_engine_kwargs(settings.DATABASE_URL),
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_conn, connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
else:
    engine = create_engine(
        settings.DATABASE_URL,
        **get_engine_kwargs(settings.DATABASE_URL),
    )


def _record_pool_activity(*_args) -> None:
    """Track pool use in process memory only; never runs SQL."""
    global _pool_last_activity
    _pool_last_activity = time.monotonic()


event.listen(engine, "checkout", _record_pool_activity)
event.listen(engine, "checkin", _record_pool_activity)


def release_idle_pool_connections(now: float | None = None) -> bool:
    """Dispose idle pooled connections once the pool has been quiet long enough.

    ``engine.dispose()`` closes checked-in connections and replaces the pool;
    any connection checked out concurrently stays usable and closes when it is
    returned. The reaper never runs a query and skips active pools. Returns
    True only when a disposal ran successfully.
    """
    global _pool_last_activity

    timeout = int(getattr(settings, "DB_POOL_IDLE_TIMEOUT_SECONDS", 240))
    if timeout <= 0:
        return False
    last_activity = _pool_last_activity
    if last_activity is None:
        return False
    current = time.monotonic() if now is None else now
    if current - last_activity < timeout:
        return False
    try:
        checkedout = engine.pool.checkedout()
    except (AttributeError, NotImplementedError):
        checkedout = 0
    if checkedout > 0:
        return False
    try:
        engine.dispose()
    except Exception:
        logger.exception("could not dispose idle database pool")
        return False
    if _pool_last_activity == last_activity:
        _pool_last_activity = None
    return True


async def start_database_pool_reaper() -> asyncio.Task | None:
    """Start the query-free idle pool reaper for PostgreSQL deployments."""
    if settings.DATABASE_URL.startswith("sqlite"):
        return None
    if int(getattr(settings, "DB_POOL_IDLE_TIMEOUT_SECONDS", 240)) <= 0:
        return None

    stop_event = asyncio.Event()

    async def _loop() -> None:
        while not stop_event.is_set():
            try:
                release_idle_pool_connections()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("database pool idle reaper failed")
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=POOL_REAP_INTERVAL_SECONDS
                )
            except asyncio.TimeoutError:
                continue

    task = asyncio.create_task(_loop(), name="database-pool-idle-reaper")
    task._critique_stop_event = stop_event  # type: ignore[attr-defined]
    return task


async def stop_database_pool_reaper(task: asyncio.Task | None) -> None:
    """Signal and wait for the idle pool reaper to stop."""
    if task is None:
        return
    stop_event = getattr(task, "_critique_stop_event", None)
    if stop_event is not None:
        stop_event.set()
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("database pool idle reaper shutdown failed")


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    """Dependency that provides a database session, ensuring rollback and closure on exception."""
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def db_session():
    """Context manager that commits on clean exit, rolls back on error, and closes."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def in_int64_range(value: int) -> bool:
    """SQLite cannot bind integers outside its signed 64-bit range."""
    return -(2**63) <= value < 2**63


def _migrate_postgresql():
    """Add missing columns to existing tables on PostgreSQL."""
    inspector = inspect(engine)
    
    # Check users table
    user_cols = {c["name"] for c in inspector.get_columns("users")}
    with engine.begin() as conn:
        if "feedback_given_count" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN feedback_given_count INTEGER DEFAULT 0 NOT NULL"))
        if "feedback_helpful_count" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN feedback_helpful_count INTEGER DEFAULT 0 NOT NULL"))
        if "feedback_score" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN feedback_score INTEGER DEFAULT 0 NOT NULL"))
        if "email" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN email VARCHAR(320)"))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email)"))
        if "email_verified_at" not in user_cols:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN email_verified_at TIMESTAMP WITH TIME ZONE"
            ))
        if "digest_last_response_id" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN digest_last_response_id INTEGER"))
        if "digest_week" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN digest_week INTEGER"))
        if "digest_status" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN digest_status VARCHAR(16)"))
        if "digest_lease_expires_at" not in user_cols:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN digest_lease_expires_at TIMESTAMP WITH TIME ZONE"
            ))
        if "digest_last_attempt_at" not in user_cols:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN digest_last_attempt_at TIMESTAMP WITH TIME ZONE"
            ))
    
    # Check responses table - make user_id nullable for guest submissions.
    # This is a required migration: guest feedback submission depends on it.
    try:
        response_cols = {c["name"]: c for c in inspector.get_columns("responses")}
    except Exception as exc:
        import logging
        logging.getLogger(__name__).error(
            "FAILED to inspect responses table: %s", exc
        )
        raise RuntimeError(
            "Database migration failed: could not inspect responses table. "
            "Guest feedback submission requires a responses table with a user_id column."
        ) from exc

    user_id_col = response_cols.get("user_id")
    if user_id_col is None:
        # The responses table exists but user_id column is missing.
        # This indicates an incompatible schema - fail loudly.
        import logging
        logging.getLogger(__name__).error(
            "responses.user_id column is missing. "
            "Expected schema: responses(user_id INTEGER, nullable=True). "
            "Run migrations or recreate the table."
        )
        raise RuntimeError(
            "Database migration failed: responses.user_id column is missing. "
            "Guest feedback submission requires this column. "
            "The table may need to be recreated or migrated manually."
        )

    if not user_id_col.get("nullable", True):
        # Column exists and is NOT NULL - migrate it.
        try:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE responses ALTER COLUMN user_id DROP NOT NULL"))
        except Exception as exc:
            import logging
            logging.getLogger(__name__).error(
                "FAILED to make responses.user_id nullable for guest submissions: %s", exc
            )
            raise RuntimeError(
                "Database migration failed: could not make responses.user_id nullable. "
                "Guest feedback submission requires a nullable user_id column. "
                "See logs for details."
            ) from exc

    # Check projects table
    project_cols = {c["name"] for c in inspector.get_columns("projects")}
    with engine.begin() as conn:
        if "feedback_count" not in project_cols:
            conn.execute(text("ALTER TABLE projects ADD COLUMN feedback_count INTEGER DEFAULT 0 NOT NULL"))
        if "last_feedback_at" not in project_cols:
            conn.execute(text("ALTER TABLE projects ADD COLUMN last_feedback_at TIMESTAMP"))
        if "last_served_at" not in project_cols:
            conn.execute(text("ALTER TABLE projects ADD COLUMN last_served_at TIMESTAMP"))
        if "discover_impressions" not in project_cols:
            conn.execute(text("ALTER TABLE projects ADD COLUMN discover_impressions INTEGER DEFAULT 0 NOT NULL"))
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS analytics_identity_links ("
            "id SERIAL PRIMARY KEY, "
            "visitor_id VARCHAR(64) NOT NULL, "
            "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
            "linked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_analytics_identity_links_visitor_user "
            "ON analytics_identity_links (visitor_id, user_id)"
        ))
        if "idempotency_key" not in project_cols:
            conn.execute(text("ALTER TABLE projects ADD COLUMN idempotency_key VARCHAR(64)"))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_projects_owner_idempotency_key "
            "ON projects (owner_id, idempotency_key)"
        ))

    # Check email_login_tokens table (purpose-bound tokens, Phase 2). Existing
    # rows are login tokens, hence the 'login' default: nothing historical is
    # reinterpreted as a notification-verification token.
    if inspector.has_table("email_login_tokens"):
        token_cols = {c["name"] for c in inspector.get_columns("email_login_tokens")}
        with engine.begin() as conn:
            if "purpose" not in token_cols:
                conn.execute(text(
                    "ALTER TABLE email_login_tokens ADD COLUMN purpose "
                    "VARCHAR(20) DEFAULT 'login' NOT NULL"
                ))
            if "user_id" not in token_cols:
                conn.execute(text(
                    "ALTER TABLE email_login_tokens ADD COLUMN user_id INTEGER"
                ))

    # Check analytics_events table
    event_cols = {c["name"] for c in inspector.get_columns("analytics_events")}
    with engine.begin() as conn:
        if "event_key" not in event_cols:
            conn.execute(text("ALTER TABLE analytics_events ADD COLUMN event_key VARCHAR(64)"))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_analytics_events_event_key ON analytics_events (event_key)"
            ))


def _make_responses_user_id_nullable_sqlite():
    """Make responses.user_id nullable on SQLite.

    SQLite has no ``ALTER TABLE ... ALTER COLUMN ... DROP NOT NULL``, so a
    legacy NOT NULL column has to be rebuilt. This follows the standard SQLite
    table-rebuild procedure. Genuine failures raise ``RuntimeError``; an
    already-nullable column is a no-op.
    """
    import logging

    try:
        inspector = inspect(engine)
        response_cols = {c["name"]: c for c in inspector.get_columns("responses")}
    except Exception as exc:
        logging.getLogger(__name__).error(
            "FAILED to inspect responses table on SQLite: %s", exc
        )
        raise RuntimeError(
            "Database migration failed: could not inspect the responses table. "
            "Guest feedback submission requires a responses table with a "
            "user_id column."
        ) from exc

    if "user_id" not in response_cols:
        logging.getLogger(__name__).error(
            "responses.user_id column is missing on SQLite."
        )
        raise RuntimeError(
            "Database migration failed: responses.user_id column is missing. "
            "Guest feedback submission requires this column. The table may need "
            "to be recreated or migrated manually."
        )

    if response_cols["user_id"].get("nullable", True):
        return  # Already nullable - nothing to do.

    # Rebuild the table with a nullable user_id. Keep the column list in sync
    # with backend/app/models.py::Response.
    column_names = list(response_cols)
    common = [c for c in ("id", "clarity", "would_use", "suggestion",
                          "created_at", "question_id", "user_id", "ip_hash")
              if c in column_names]

    try:
        with engine.begin() as conn:
            # Defensive: a previous failed run should not have left this behind,
            # but dropping it first makes the rebuild re-runnable.
            conn.execute(text("DROP TABLE IF EXISTS responses_new"))
            conn.execute(text(
                "CREATE TABLE responses_new ("
                "id INTEGER PRIMARY KEY, "
                "clarity VARCHAR(20) NOT NULL, "
                "would_use VARCHAR(10) NOT NULL, "
                "suggestion TEXT, "
                "created_at DATETIME, "
                "question_id INTEGER NOT NULL REFERENCES questions(id), "
                "user_id INTEGER REFERENCES users(id), "
                "ip_hash VARCHAR(64) NOT NULL"
                ")"
            ))
            if common:
                cols = ", ".join(common)
                conn.execute(text(
                    "INSERT INTO responses_new (%s) SELECT %s FROM responses"
                    % (cols, cols)
                ))
            conn.execute(text("DROP TABLE responses"))
            conn.execute(text("ALTER TABLE responses_new RENAME TO responses"))
            # Recreate exactly the indexes a fresh `create_all` produces, so a
            # rebuilt legacy table matches a fresh one.
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_responses_id ON responses (id)"
            ))
    except Exception as exc:
        logging.getLogger(__name__).error(
            "FAILED to make responses.user_id nullable on SQLite: %s", exc
        )
        raise RuntimeError(
            "Database migration failed: could not make responses.user_id "
            "nullable on SQLite. Guest feedback submission requires a nullable "
            "user_id column. See logs for details."
        ) from exc


def _migrate_sqlite():
    """Add missing columns to existing tables on SQLite.

    Mirrors ``_migrate_postgresql`` so a legacy SQLite database ends up with
    the same shape. Statements are guarded on ``inspect()`` so a second run is
    a no-op, and genuine failures raise instead of being swallowed.
    """
    import logging

    try:
        inspector = inspect(engine)
    except Exception as exc:
        logging.getLogger(__name__).error(
            "FAILED to inspect SQLite database: %s", exc
        )
        raise RuntimeError(
            "Database migration failed: could not inspect the SQLite database."
        ) from exc

    # --- users table -------------------------------------------------------
    try:
        user_cols = {c["name"] for c in inspector.get_columns("users")}
    except Exception as exc:
        logging.getLogger(__name__).error(
            "FAILED to inspect users table on SQLite: %s", exc
        )
        raise RuntimeError(
            "Database migration failed: could not inspect the users table."
        ) from exc

    try:
        with engine.begin() as conn:
            if "feedback_given_count" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN feedback_given_count "
                    "INTEGER DEFAULT 0 NOT NULL"
                ))
            if "feedback_helpful_count" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN feedback_helpful_count "
                    "INTEGER DEFAULT 0 NOT NULL"
                ))
            if "feedback_score" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN feedback_score "
                    "INTEGER DEFAULT 0 NOT NULL"
                ))
            if "email" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN email VARCHAR(320)"
                ))
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email "
                    "ON users (email)"
                ))
            if "email_verified_at" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN email_verified_at DATETIME"
                ))
            if "digest_last_response_id" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN digest_last_response_id INTEGER"
                ))
            if "digest_week" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN digest_week INTEGER"
                ))
            if "digest_status" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN digest_status VARCHAR(16)"
                ))
            if "digest_lease_expires_at" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN digest_lease_expires_at DATETIME"
                ))
            if "digest_last_attempt_at" not in user_cols:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN digest_last_attempt_at DATETIME"
                ))
    except Exception as exc:
        logging.getLogger(__name__).error(
            "FAILED to migrate users table on SQLite: %s", exc
        )
        raise RuntimeError(
            "Database migration failed on the users table (SQLite)."
        ) from exc

    # --- responses table ---------------------------------------------------
    _make_responses_user_id_nullable_sqlite()

    # --- projects table ----------------------------------------------------
    try:
        project_cols = {c["name"] for c in inspector.get_columns("projects")}
    except Exception as exc:
        logging.getLogger(__name__).error(
            "FAILED to inspect projects table on SQLite: %s", exc
        )
        raise RuntimeError(
            "Database migration failed: could not inspect the projects table."
        ) from exc

    try:
        with engine.begin() as conn:
            if "feedback_count" not in project_cols:
                conn.execute(text(
                    "ALTER TABLE projects ADD COLUMN feedback_count "
                    "INTEGER DEFAULT 0 NOT NULL"
                ))
            if "last_feedback_at" not in project_cols:
                conn.execute(text(
                    "ALTER TABLE projects ADD COLUMN last_feedback_at TIMESTAMP"
                ))
            if "last_served_at" not in project_cols:
                conn.execute(text(
                    "ALTER TABLE projects ADD COLUMN last_served_at TIMESTAMP"
                ))
            if "discover_impressions" not in project_cols:
                conn.execute(text(
                    "ALTER TABLE projects ADD COLUMN discover_impressions "
                    "INTEGER DEFAULT 0 NOT NULL"
                ))
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS analytics_identity_links ("
                "id INTEGER PRIMARY KEY, "
                "visitor_id VARCHAR(64) NOT NULL, "
                "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
                "linked_at DATETIME NOT NULL)"
            ))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_analytics_identity_links_visitor_user "
                "ON analytics_identity_links (visitor_id, user_id)"
            ))
            if "idempotency_key" not in project_cols:
                conn.execute(text(
                    "ALTER TABLE projects ADD COLUMN idempotency_key VARCHAR(64)"
                ))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_projects_owner_idempotency_key "
                "ON projects (owner_id, idempotency_key)"
            ))
    except Exception as exc:
        logging.getLogger(__name__).error(
            "FAILED to migrate projects table on SQLite: %s", exc
        )
        raise RuntimeError(
            "Database migration failed on the projects table (SQLite)."
        ) from exc

    # --- email_login_tokens table -------------------------------------------
    # A database older than the token table gets it from create_all. Existing
    # rows are login tokens, hence the 'login' default (mirrors PostgreSQL).
    if inspector.has_table("email_login_tokens"):
        try:
            token_cols = {c["name"] for c in inspector.get_columns("email_login_tokens")}
            with engine.begin() as conn:
                if "purpose" not in token_cols:
                    conn.execute(text(
                        "ALTER TABLE email_login_tokens ADD COLUMN purpose "
                        "VARCHAR(20) DEFAULT 'login' NOT NULL"
                    ))
                if "user_id" not in token_cols:
                    conn.execute(text(
                        "ALTER TABLE email_login_tokens ADD COLUMN user_id INTEGER"
                    ))
        except Exception as exc:
            import logging
            logging.getLogger(__name__).error(
                "FAILED to migrate email_login_tokens table on SQLite: %s", exc
            )
            raise RuntimeError(
                "Database migration failed on the email_login_tokens table (SQLite)."
            ) from exc

    # --- analytics_events table --------------------------------------------
    # A database older than the analytics table gets it from create_all.
    if not inspector.has_table("analytics_events"):
        return
    try:
        event_cols = {c["name"] for c in inspector.get_columns("analytics_events")}
        with engine.begin() as conn:
            if "event_key" not in event_cols:
                conn.execute(text(
                    "ALTER TABLE analytics_events ADD COLUMN event_key VARCHAR(64)"
                ))
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_analytics_events_event_key "
                    "ON analytics_events (event_key)"
                ))
    except Exception as exc:
        logging.getLogger(__name__).error(
            "FAILED to migrate analytics_events table on SQLite: %s", exc
        )
        raise RuntimeError(
            "Database migration failed on the analytics_events table (SQLite)."
        ) from exc


def init_db():
    """Create all tables and run lightweight migrations."""
    from app import models  # noqa: F401
    Base.metadata.create_all(bind=engine)

    # Add missing columns on the appropriate backend. Failures are deliberate:
    # a silent pass here is exactly what let legacy schemas drift.
    if settings.DATABASE_URL.startswith("sqlite"):
        _migrate_sqlite()
    else:
        _migrate_postgresql()
