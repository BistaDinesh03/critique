from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship
from app.database import Base


def utc_now():
    """Return current UTC datetime."""
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    github_id = Column(Integer, unique=True, nullable=True)
    username = Column(String(100), unique=True, nullable=False)
    avatar_url = Column(String(500), nullable=True)
    email = Column(String(320), unique=True, nullable=True, index=True)
    # Set only when control of ``email`` has been proven: a GitHub-verified
    # address captured at sign-in, a consumed magic link for that address, or
    # a completed notification-email verification. Notification delivery
    # requires this; a stored-but-unverified address is never treated as
    # verified. Existing rows stay NULL (fail-safe) until one of those
    # proofs happens again -- no historical address is retroactively blessed.
    email_verified_at = Column(DateTime(timezone=True), nullable=True)
    # Digest delivery state. ``digest_last_response_id`` is a high-water mark
    # for observability and the pre-ledger upgrade path; the authoritative
    # record of what has been emailed is ``DigestDeliveredResponse``.
    digest_last_response_id = Column(Integer, nullable=True)
    digest_week = Column(Integer, nullable=True)
    digest_status = Column(String(16), nullable=True)
    digest_lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    digest_last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime, default=utc_now)

    feedback_given_count = Column(Integer, default=0, nullable=False)
    feedback_helpful_count = Column(Integer, default=0, nullable=False)
    feedback_score = Column(Integer, default=0, nullable=False)

    projects = relationship("Project", back_populates="owner", cascade="all, delete-orphan")
    project_views = relationship("ProjectView", back_populates="user", cascade="all, delete-orphan")
    sessions = relationship(
        "UserSession",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class UserSession(Base):
    """Server-side revocable login session.

    Only a SHA-256 digest of the random session id is stored. The signed
    cookie carries the raw id; IP addresses, user agents, and device
    fingerprints are never stored. Rows are revoked individually or en masse
    and cleaned up in bounded batches after they age out.
    """

    __tablename__ = "user_sessions"
    __table_args__ = (
        Index("ix_user_sessions_session_id_hash", "session_id_hash", unique=True),
        Index("ix_user_sessions_user_id_revoked_at", "user_id", "revoked_at"),
        Index("ix_user_sessions_expires_at", "expires_at"),
    )

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    session_id_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)

    user = relationship("User", back_populates="sessions")


class DigestDeliveredResponse(Base):
    """One response already included in an owner's weekly digest.

    Digest selection is driven by this ledger rather than by a maximum response
    ID. A transaction can allocate a low ID and commit it after a newer ID was
    already delivered; the explicit (owner_id, response_id) rows ensure that
    late response is still picked up on the next run. Rows are only written
    after a successful provider send, so a failed send remains retryable.

    The ledger grows with feedback received while weekly digests are enabled.
    It stores no recipient, content, or reviewer identity.
    """

    __tablename__ = "digest_delivered_responses"

    owner_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    response_id = Column(
        Integer,
        ForeignKey("responses.id", ondelete="CASCADE"),
        primary_key=True,
    )
    delivered_at = Column(DateTime, default=utc_now, nullable=False)


class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    url = Column(String(500), nullable=True)
    image_url = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=utc_now)

    feedback_count = Column(Integer, default=0, nullable=False)
    last_feedback_at = Column(DateTime, nullable=True)
    last_served_at = Column(DateTime, nullable=True)
    discover_impressions = Column(Integer, default=0, nullable=False)
    idempotency_key = Column(String(64), nullable=True)

    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_projects_owner_idempotency_key",
        ),
    )

    owner = relationship("User", back_populates="projects")
    questions = relationship("Question", back_populates="project", cascade="all, delete-orphan")
    views = relationship("ProjectView", back_populates="project", cascade="all, delete-orphan")


class Question(Base):
    __tablename__ = "questions"

    id = Column(Integer, primary_key=True, index=True)
    text = Column(String(500), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=utc_now)

    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)

    project = relationship("Project", back_populates="questions")
    responses = relationship("Response", back_populates="question", cascade="all, delete-orphan")


class Response(Base):
    __tablename__ = "responses"

    id = Column(Integer, primary_key=True, index=True)
    clarity = Column(String(20), nullable=False)
    would_use = Column(String(10), nullable=False)
    suggestion = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now)

    question_id = Column(Integer, ForeignKey("questions.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    ip_hash = Column(String(64), nullable=False)

    question = relationship("Question", back_populates="responses")
    user = relationship("User")


class ProjectView(Base):
    __tablename__ = "project_views"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    viewed_at = Column(DateTime, default=utc_now, nullable=False)

    user = relationship("User", back_populates="project_views")
    project = relationship("Project", back_populates="views")


class AnalyticsEvent(Base):
    __tablename__ = "analytics_events"

    id = Column(Integer, primary_key=True, index=True)
    event_name = Column(String(50), nullable=False, index=True)
    visitor_id = Column(String(64), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=True, index=True)
    created_at = Column(DateTime, default=utc_now, nullable=False, index=True)
    # SHA-256 of a random key the client sends with each event, so a retried
    # request is stored once. A digest, never text the client chose.
    event_key = Column(String(64), nullable=True, unique=True, index=True)


class AnalyticsIdentityLink(Base):
    __tablename__ = "analytics_identity_links"

    id = Column(Integer, primary_key=True, index=True)
    visitor_id = Column(String(64), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    linked_at = Column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "visitor_id",
            "user_id",
            name="uq_analytics_identity_links_visitor_user",
        ),
    )

class EmailLoginToken(Base):
    __tablename__ = "email_login_tokens"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(320), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    requester_ip_hash = Column(String(64), nullable=False)
    return_to = Column(String(500), nullable=True)
    # One token table, two purposes, never interchangeable: "login" tokens
    # sign the address's account in; "notification" tokens (bound to
    # ``user_id``) only prove control of the address for email delivery and
    # never create or sign into an account.
    purpose = Column(String(20), default="login", nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)


class MakerNotificationPreference(Base):
    """One lightweight email-preference row per maker.

    The raw preference token is never stored. It is derived from SECRET_KEY and
    a random nonce, so an email can carry a usable link while the database only
    keeps a SHA-256 digest. Rotating the nonce revokes old links.
    """

    __tablename__ = "maker_notification_preferences"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    feedback_emails_enabled = Column(Boolean, default=True, nullable=False)
    digest_enabled = Column(Boolean, default=True, nullable=False)
    token_nonce = Column(String(32), nullable=False)
    unsubscribe_token_hash = Column(String(64), nullable=False, unique=True, index=True)
    token_created_at = Column(DateTime, default=utc_now, nullable=False)
    created_at = Column(DateTime, default=utc_now, nullable=False)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)

    user = relationship("User")


class MakerNotification(Base):
    """Durable outbox row for one maker feedback email."""

    __tablename__ = "maker_notifications"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(20), nullable=False)
    response_count = Column(Integer, default=0, nullable=False)
    window_start = Column(DateTime, nullable=False)
    dedup_key = Column(String(200), nullable=False, unique=True, index=True)
    idempotency_key = Column(String(120), nullable=False, unique=True, index=True)
    scheduled_for = Column(DateTime, nullable=False, index=True)
    status = Column(String(16), default="pending", nullable=False, index=True)
    attempts = Column(Integer, default=0, nullable=False)
    next_attempt_at = Column(DateTime, nullable=True, index=True)
    last_error_code = Column(String(40), nullable=True)
    queued_event_recorded = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utc_now, nullable=False)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)
    sent_at = Column(DateTime, nullable=True)

    owner = relationship("User")
    project = relationship("Project")


class MakerFeedbackEvent(Base):
    """One tracked feedback response, its read state, and notification link.

    Rows only exist for feedback submitted after this feature was deployed, so
    historical feedback is never treated as unread and never triggers email.
    """

    __tablename__ = "maker_feedback_events"

    id = Column(Integer, primary_key=True, index=True)
    response_id = Column(Integer, ForeignKey("responses.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    notification_id = Column(Integer, ForeignKey("maker_notifications.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime, nullable=False)
    read_at = Column(DateTime, nullable=True, index=True)
    notified_at = Column(DateTime, nullable=True)

    response = relationship("Response")
    project = relationship("Project")
    owner = relationship("User")
    notification = relationship("MakerNotification")


class MakerNotificationAttempt(Base):
    """Append-only delivery-attempt record. Never stores recipient or content."""

    __tablename__ = "maker_notification_attempts"

    id = Column(Integer, primary_key=True, index=True)
    notification_id = Column(Integer, ForeignKey("maker_notifications.id", ondelete="CASCADE"), nullable=False, index=True)
    attempt_number = Column(Integer, nullable=False)
    status = Column(String(16), nullable=False)
    error_code = Column(String(40), nullable=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)

    notification = relationship("MakerNotification")
