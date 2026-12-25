"""Privacy-conscious maker feedback notifications.

The outbox is the database. Nothing is kept in process memory except the single
dispatcher loop's sleep state, so a restart can safely re-claim due work.

Design constraints:
- Feedback submission never waits on this module's provider calls and never
  fails because scheduling failed.
- Only project title/count are stored with a notification. Recipient addresses
  are read from users at delivery time and never persisted here.
- Preference links carry an opaque HMAC-derived token; only its SHA-256 digest
  is stored. Rotating the nonce revokes every older link.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import hmac
import logging
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import case, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.analytics import track_event
from app.config import settings
from app.database import SessionLocal, db_session
from app.email import send_feedback_notification
from app.models import (
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationAttempt,
    MakerNotificationPreference,
    Project,
    User,
)

logger = logging.getLogger(__name__)

DIGEST_WINDOW = timedelta(hours=24)
CLAIM_LEASE = timedelta(minutes=5)
DISPATCH_BATCH_SIZE = 10
FIRST_NOTIFICATION_DELAY = timedelta(seconds=2)
MAX_BACKOFF = timedelta(hours=1)
MIN_DISPATCH_RETRY_SECONDS = 5


@dataclass
class _DispatcherState:
    """Process-local wake state for the single outbox dispatcher."""

    loop: asyncio.AbstractEventLoop
    stop_event: asyncio.Event
    wake_event: asyncio.Event
    task: Optional[asyncio.Task] = None


_dispatcher_state: Optional[_DispatcherState] = None
_dispatcher_state_lock = threading.Lock()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> datetime:
    """Normalize SQLite's naive datetimes to UTC for Python comparisons."""
    if value is None:
        return _utcnow()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ===== preference tokens =====

def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _derive_token(user_id: int, nonce: str) -> str:
    secret = str(getattr(settings, "SECRET_KEY", "") or "").encode("utf-8")
    message = f"critique-maker-notifications:v1:{user_id}:{nonce}".encode("utf-8")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def _rotate_preference_token(pref: MakerNotificationPreference) -> str:
    """Assign a fresh nonce/hash and return the new opaque token."""
    nonce = secrets.token_hex(16)
    token = _derive_token(pref.user_id, nonce)
    pref.token_nonce = nonce
    pref.unsubscribe_token_hash = _token_digest(token)
    pref.token_created_at = _utcnow()
    return token


def get_or_create_preferences(db: Session, user_id: int) -> MakerNotificationPreference:
    """Return one preference row per maker, enabling emails by default."""
    pref = (
        db.query(MakerNotificationPreference)
        .filter(MakerNotificationPreference.user_id == user_id)
        .first()
    )
    if pref is not None:
        return pref

    pref = MakerNotificationPreference(
        user_id=user_id,
        feedback_emails_enabled=True,
        digest_enabled=True,
        token_nonce="",
        unsubscribe_token_hash="",
        token_created_at=_utcnow(),
    )
    _rotate_preference_token(pref)
    db.add(pref)
    try:
        db.flush()
    except IntegrityError:
        # Another request created the row concurrently; reload the winner.
        db.rollback()
        pref = (
            db.query(MakerNotificationPreference)
            .filter(MakerNotificationPreference.user_id == user_id)
            .one()
        )
    return pref


def rotate_preference_token(db: Session, user_id: int) -> str:
    """Revoke all previous preference links and return a fresh token."""
    pref = get_or_create_preferences(db, user_id)
    token = _rotate_preference_token(pref)
    db.commit()
    return token


def get_preferences_by_token(
    db: Session, token: str
) -> tuple[Optional[MakerNotificationPreference], Optional[str]]:
    """Resolve a preference token to its row, or an ``invalid``/``expired`` reason."""
    if not token or len(token) > 128 or any(ch.isspace() for ch in token):
        return None, "invalid"
    pref = (
        db.query(MakerNotificationPreference)
        .filter(
            MakerNotificationPreference.unsubscribe_token_hash == _token_digest(token)
        )
        .first()
    )
    if pref is None:
        return None, "invalid"
    max_age = timedelta(days=max(1, settings.NOTIFICATION_PREFERENCE_TOKEN_MAX_AGE_DAYS))
    if _utcnow() - _as_utc(pref.token_created_at) > max_age:
        return None, "expired"
    return pref, None


def current_preference_token(db: Session, user_id: int) -> str:
    """Return the active token, rotating only if a row is unexpectedly missing it."""
    pref = get_or_create_preferences(db, user_id)
    if not pref.unsubscribe_token_hash or not pref.token_nonce:
        token = _rotate_preference_token(pref)
        db.commit()
        return token
    # A preference row may have been created in this session but not yet
    # committed (e.g. when called from a short-lived delivery session). Persist
    # it so the matching hashed token remains resolvable by preference links.
    db.commit()
    # The raw token is derived deterministically from the stored nonce and the
    # server secret; it is never read back from the database.
    return _derive_token(pref.user_id, pref.token_nonce)


def usable_email(user: Optional[User]) -> Optional[str]:
    """Return a normalized email only when it is usable for notifications.

    Usable means verified: a stored address whose control was proven (GitHub
    verified capture, consumed magic link, or completed notification-email
    verification). A stored-but-unverified address is never treated as
    verified, so it cannot enable delivery in scheduling, dispatch, digests,
    or the preference surface. Legacy rows with an address but no
    verification stamp fail safe (no delivery) until a proof happens again.
    """
    if user is None or getattr(user, "email_verified_at", None) is None:
        return None
    email = (user.email or "").strip().lower()
    if not email or len(email) > 320 or email.count("@") != 1:
        return None
    local, domain = email.split("@", 1)
    if not local or not domain or "." not in domain:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in email):
        return None
    return email


# ===== scheduling =====

def unread_count(db: Session, project_id: int, owner_id: int) -> int:
    return (
        db.query(func.count(MakerFeedbackEvent.id))
        .filter(
            MakerFeedbackEvent.project_id == project_id,
            MakerFeedbackEvent.owner_id == owner_id,
            MakerFeedbackEvent.read_at.is_(None),
        )
        .scalar()
        or 0
    )


def _record_event(event_name: str, user_id: int, project_id: int) -> None:
    """Record a server-side analytics event. Never raises into the app."""
    try:
        with db_session() as db:
            track_event(
                db=db,
                event_name=event_name,
                visitor_id=secrets.token_hex(16),
                user_id=user_id,
                project_id=project_id,
            )
    except Exception:
        logger.exception("notification analytics failed to record %s", event_name)


def _archive_dedup_key(kind: str, project_id: int, notification_id: int) -> str:
    """Free the pending-unique key once a notification reaches a final state."""
    return f"archive:{kind}:{project_id}:{notification_id}"


def _eligible_count_for_digest(db: Session, project_id: int) -> int:
    """Count unnotified events not already owned by a live outbox row."""
    live_statuses = ("pending", "processing")
    return (
        db.query(func.count(MakerFeedbackEvent.id))
        .outerjoin(
            MakerNotification,
            MakerNotification.id == MakerFeedbackEvent.notification_id,
        )
        .filter(
            MakerFeedbackEvent.project_id == project_id,
            MakerFeedbackEvent.notified_at.is_(None),
            or_(
                MakerFeedbackEvent.notification_id.is_(None),
                MakerNotification.id.is_(None),
                MakerNotification.status.is_(None),
                MakerNotification.status.notin_(live_statuses),
            ),
        )
        .scalar()
        or 0
    )


def schedule_feedback_notification(
    *,
    response_id: int,
    project_id: int,
    owner_id: int,
    created_at: Optional[datetime] = None,
) -> dict:
    """Track one new response and queue the appropriate maker notification.

    Opens its own session so any scheduling/provider problem is isolated from
    the already-committed feedback submission. Returns a small status dict for
    tests and callers; it never raises.
    """
    # Unread tracking always runs. The global switch only controls whether an
    # outbox row is created, so a staged rollout cannot build a backlog that
    # would later email real makers before the sender/test is approved.
    created_at = _as_utc(created_at)
    result: dict
    try:
        result = _schedule_in_session(
            response_id=response_id,
            project_id=project_id,
            owner_id=owner_id,
            created_at=created_at,
            retry=False,
        )
    except IntegrityError:
        # Two concurrent first responses can race on the unique first/digest
        # dedup key. The loser joins the winner's pending notification.
        try:
            result = _schedule_in_session(
                response_id=response_id,
                project_id=project_id,
                owner_id=owner_id,
                created_at=created_at,
                retry=True,
            )
        except Exception:
            logger.exception("feedback notification scheduling failed after retry")
            return {"status": "error"}
    except Exception:
        logger.exception("feedback notification scheduling failed")
        return {"status": "error"}

    # The outbox row is committed before this wake. The signal is best-effort:
    # if the dispatcher is not running (flag off, tests, or another process),
    # startup dispatch and due leases still recover the row.
    if result.get("status") == "queued":
        try:
            wake_notification_dispatcher()
        except Exception:
            logger.exception("could not wake notification dispatcher")
    return result


def _schedule_in_session(
    *,
    response_id: int,
    project_id: int,
    owner_id: int,
    created_at: datetime,
    retry: bool,
) -> dict:
    queued = False
    with db_session() as db:
        owner = db.get(User, owner_id)
        project = db.get(Project, project_id)
        if owner is None or project is None:
            return {"status": "skipped"}

        pref = get_or_create_preferences(db, owner_id)
        prior_events = (
            db.query(func.count(MakerFeedbackEvent.id))
            .filter(MakerFeedbackEvent.project_id == project_id)
            .scalar()
            or 0
        )
        will_be_first = prior_events == 0
        send_enabled = bool(settings.FEEDBACK_NOTIFICATIONS_ENABLED)
        eligible = (
            send_enabled
            and bool(pref.feedback_emails_enabled)
            and (will_be_first or bool(pref.digest_enabled))
            and usable_email(owner) is not None
        )

        event = MakerFeedbackEvent(
            response_id=response_id,
            project_id=project_id,
            owner_id=owner_id,
            created_at=created_at,
        )
        db.add(event)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            return {"status": "duplicate"}
        db.refresh(event)

        if not eligible:
            if not send_enabled:
                # Keep the unread badge, but mark this event as not needing an
                # email so a later rollout cannot digest suppressed feedback.
                event.notified_at = created_at
            return {
                "status": "disabled" if not send_enabled else "skipped",
                "prior_events": prior_events,
            }

        pending = (
            db.query(MakerNotification)
            .filter(
                MakerNotification.project_id == project_id,
                MakerNotification.status == "pending",
            )
            .order_by(MakerNotification.created_at.desc())
            .first()
        )
        if pending is not None:
            event.notification_id = pending.id
            pending.response_count = (pending.response_count or 0) + 1
            return {"status": "joined", "notification_id": pending.id}

        now = _utcnow()
        is_first_tracked = prior_events == 0
        kind = "first_response" if is_first_tracked else "digest"
        dedup_key = (
            f"first:{project_id}" if is_first_tracked else f"digest:{project_id}:pending"
        )
        count = 1 if is_first_tracked else max(1, _eligible_count_for_digest(db, project_id))
        scheduled_for = now + FIRST_NOTIFICATION_DELAY if is_first_tracked else created_at + DIGEST_WINDOW
        notification = MakerNotification(
            owner_id=owner_id,
            project_id=project_id,
            kind=kind,
            response_count=count,
            window_start=created_at,
            dedup_key=dedup_key,
            idempotency_key=f"maker-{secrets.token_hex(16)}",
            scheduled_for=scheduled_for,
            status="pending",
            attempts=0,
            next_attempt_at=None,
            last_error_code=None,
            queued_event_recorded=False,
        )
        db.add(notification)
        db.flush()
        event.notification_id = notification.id
        notification_id = notification.id
        queued = True

    if queued:
        _record_event("feedback_notification_queued", owner_id, project_id)
    return {"status": "queued", "notification_id": notification_id, "kind": kind}


def cancel_pending_notifications_for_user(
    db: Session, user_id: int, kinds: Optional[set[str]] = None
) -> int:
    """Immediately stop due work when a maker turns a notification type off."""
    query = db.query(MakerNotification).filter(
        MakerNotification.owner_id == user_id,
        MakerNotification.status.in_(["pending", "processing"]),
    )
    if kinds is not None:
        query = query.filter(MakerNotification.kind.in_(sorted(kinds)))
    rows = query.all()
    for row in rows:
        row.status = "skipped"
        row.last_error_code = "preferences_disabled"
        row.next_attempt_at = None
        row.dedup_key = _archive_dedup_key(row.kind, row.project_id, row.id)
    return len(rows)


def mark_feedback_read(db: Session, project_id: int, user_id: int) -> dict:
    """Mark an owner's unread feedback as read after a successful results load."""
    project = db.get(Project, project_id)
    if project is None:
        return {"marked_read": 0, "unread_count": 0, "event_name": None}
    if project.owner_id != user_id:
        raise PermissionError("Only the project owner can mark feedback as read")

    read_count, total_count = (
        db.query(
            func.count(case((MakerFeedbackEvent.read_at.is_not(None), 1))),
            func.count(MakerFeedbackEvent.id),
        )
        .filter(
            MakerFeedbackEvent.project_id == project_id,
            MakerFeedbackEvent.owner_id == user_id,
        )
        .one()
    )
    unread_count = (total_count or 0) - (read_count or 0)
    if unread_count == 0:
        return {"marked_read": 0, "unread_count": 0, "event_name": None}

    event_name = "maker_returned_to_feedback" if read_count else "maker_feedback_viewed"
    now = _utcnow()
    db.query(MakerFeedbackEvent).filter(
        MakerFeedbackEvent.project_id == project_id,
        MakerFeedbackEvent.owner_id == user_id,
        MakerFeedbackEvent.read_at.is_(None),
    ).update({MakerFeedbackEvent.read_at: now}, synchronize_session=False)
    db.commit()
    _record_event(event_name, user_id, project_id)
    return {"marked_read": unread_count, "unread_count": 0, "event_name": event_name}


# ===== outbox dispatcher =====

def next_notification_due_at() -> Optional[datetime]:
    """Return when the earliest pending/processing outbox row becomes due.

    The claim predicate needs both ``scheduled_for <= now`` and
    ``next_attempt_at <= now`` (when set), so the row's effective due time is
    the later of those two timestamps. Returning ``None`` means there is no
    live outbox work and the dispatcher can wait without touching the DB.
    """
    effective_due = case(
        (
            or_(
                MakerNotification.next_attempt_at.is_(None),
                MakerNotification.next_attempt_at <= MakerNotification.scheduled_for,
            ),
            MakerNotification.scheduled_for,
        ),
        else_=MakerNotification.next_attempt_at,
    )
    with db_session() as db:
        due = (
            db.query(effective_due)
            .filter(MakerNotification.status.in_(["pending", "processing"]))
            .order_by(effective_due.asc())
            .limit(1)
            .scalar()
        )
    return _as_utc(due) if due is not None else None


def claim_due_notifications(limit: int = DISPATCH_BATCH_SIZE) -> list[int]:
    """Atomically lease due outbox rows. Crash-left leases expire automatically.

    The conditional UPDATE is the claim: if two instances see the same due row,
    only the one whose UPDATE matches still-pending state wins the lease.
    """
    now = _utcnow()
    with db_session() as db:
        candidates = (
            db.query(MakerNotification.id)
            .filter(
                MakerNotification.status.in_(["pending", "processing"]),
                MakerNotification.scheduled_for <= now,
                or_(
                    MakerNotification.next_attempt_at.is_(None),
                    MakerNotification.next_attempt_at <= now,
                ),
            )
            .order_by(MakerNotification.scheduled_for.asc(), MakerNotification.id.asc())
            .limit(max(1, min(limit, 50)))
            .all()
        )
        ids = []
        for candidate in candidates:
            result = db.execute(
                update(MakerNotification)
                .where(MakerNotification.id == candidate.id)
                .where(MakerNotification.status.in_(["pending", "processing"]))
                .where(
                    or_(
                        MakerNotification.next_attempt_at.is_(None),
                        MakerNotification.next_attempt_at <= now,
                    )
                )
                .values(status="processing", next_attempt_at=now + CLAIM_LEASE)
            )
            if result.rowcount == 1:
                ids.append(candidate.id)
    return ids


async def dispatch_due_notifications(limit: int = DISPATCH_BATCH_SIZE) -> dict:
    """Claim and deliver one bounded batch of due notifications."""
    ids = claim_due_notifications(limit)
    result = {"claimed": len(ids), "sent": 0, "failed": 0, "skipped": 0}
    for notification_id in ids:
        outcome = await _deliver_notification(notification_id)
        result[outcome] = result.get(outcome, 0) + 1
    return result


def dispatch_due_notifications_sync(limit: int = DISPATCH_BATCH_SIZE) -> dict:
    """Synchronous wrapper for CLI use and tests."""
    return asyncio.run(dispatch_due_notifications(limit))


async def _deliver_notification(notification_id: int) -> str:
    """Deliver one claimed row. Never raises to the dispatcher loop."""
    if not settings.RESEND_API_KEY or not settings.NOTIFICATIONS_EMAIL_FROM:
        _release_unconfigured(notification_id)
        return "skipped"

    # Read only the minimum needed for the send, then close the session before
    # awaiting the provider.
    with SessionLocal() as db:
        notification = db.get(MakerNotification, notification_id)
        if notification is None or notification.status != "processing":
            return "skipped"
        owner = db.get(User, notification.owner_id)
        project = db.get(Project, notification.project_id)
        email = usable_email(owner)
        if owner is None or project is None:
            _finalize_without_send(notification_id, "missing_resource", skip=True)
            return "skipped"
        pref = (
            db.query(MakerNotificationPreference)
            .filter(MakerNotificationPreference.user_id == owner.id)
            .first()
        )
        disabled = pref is not None and (
            not pref.feedback_emails_enabled
            or (notification.kind == "digest" and not pref.digest_enabled)
        )
        if disabled or email is None:
            _finalize_without_send(
                notification_id,
                "preferences_disabled" if disabled else "missing_recipient",
                skip=True,
            )
            return "skipped"
        token = current_preference_token(db, owner.id)
        to_email = email
        project_title = project.title
        project_id = notification.project_id
        response_count = notification.response_count or 0
        kind = notification.kind
        idempotency_key = notification.idempotency_key

    # Re-read eligibility immediately before the provider call: a preference
    # change (or cancellation) that landed while this row was being prepared
    # must still stop the send. This narrows -- but cannot fully close -- the
    # race with a change made during the provider request itself.
    allowed = _delivery_still_allowed(notification_id)
    if allowed is None:
        # Could not re-check (e.g. transient DB error): release the claim for
        # a later retry rather than dropping the notification.
        _release_unconfigured(notification_id)
        return "skipped"
    if not allowed:
        _finalize_without_send(notification_id, "preferences_disabled", skip=True)
        return "skipped"

    delivered, error_code = await send_feedback_notification(
        to_email=to_email,
        project_id=project_id,
        project_title=project_title,
        response_count=response_count,
        preferences_token=token,
        kind=kind,
        idempotency_key=idempotency_key,
    )
    return _record_delivery_result(notification_id, delivered, error_code, project_id)


def _delivery_still_allowed(notification_id: int) -> Optional[bool]:
    """Re-check claim/preference state right before a provider call.

    True = still allowed, False = definitely not (cancelled/unclaimed or
    preferences now disallow), None = could not check (transient error);
    callers must not drop the notification on None.
    """
    try:
        with db_session() as db:
            row = db.get(MakerNotification, notification_id)
            if row is None or row.status != "processing":
                return False
            pref = (
                db.query(MakerNotificationPreference)
                .filter(MakerNotificationPreference.user_id == row.owner_id)
                .first()
            )
            if pref is not None and (
                not pref.feedback_emails_enabled
                or (row.kind == "digest" and not pref.digest_enabled)
            ):
                return False
            return True
    except Exception:
        logger.exception("could not recheck notification eligibility")
        return None


def _release_unconfigured(notification_id: int) -> None:
    """Leave work queued when notification sending is not configured yet."""
    try:
        with db_session() as db:
            row = db.get(MakerNotification, notification_id)
            if row is None or row.status != "processing":
                return
            row.status = "pending"
            row.next_attempt_at = _utcnow() + timedelta(minutes=1)
    except Exception:
        logger.exception("could not release unconfigured notification")


def _finalize_without_send(notification_id: int, error_code: str, *, skip: bool) -> None:
    try:
        with db_session() as db:
            row = db.get(MakerNotification, notification_id)
            if row is None or row.status != "processing":
                return
            row.status = "skipped" if skip else row.status
            row.last_error_code = error_code
            row.next_attempt_at = None
            row.dedup_key = _archive_dedup_key(row.kind, row.project_id, row.id)
    except Exception:
        logger.exception("could not finalize skipped notification")


def _record_delivery_result(
    notification_id: int, delivered: bool, error_code: Optional[str], project_id: int
) -> str:
    user_id: Optional[int] = None
    dead = False
    with db_session() as db:
        row = db.get(MakerNotification, notification_id)
        if row is None or row.status != "processing":
            return "skipped"
        user_id = row.owner_id
        project_id = row.project_id
        now = _utcnow()
        row.attempts = (row.attempts or 0) + 1
        db.add(
            MakerNotificationAttempt(
                notification_id=notification_id,
                attempt_number=row.attempts,
                status="sent" if delivered else "failed",
                error_code=None if delivered else error_code,
                created_at=now,
            )
        )
        row.last_error_code = None if delivered else error_code
        if delivered:
            row.status = "sent"
            row.sent_at = now
            row.next_attempt_at = None
            row.dedup_key = _archive_dedup_key(row.kind, row.project_id, row.id)
            events = (
                db.query(MakerFeedbackEvent)
                .filter(MakerFeedbackEvent.notification_id == notification_id)
                .all()
            )
            for event in events:
                if event.notified_at is None:
                    event.notified_at = now
        elif row.attempts >= max(1, settings.NOTIFICATION_MAX_ATTEMPTS):
            row.status = "dead"
            row.next_attempt_at = None
            row.dedup_key = _archive_dedup_key(row.kind, row.project_id, row.id)
            dead = True
        else:
            row.status = "pending"
            backoff_seconds = min(3600, 60 * (2 ** max(0, row.attempts - 1)))
            row.next_attempt_at = now + timedelta(seconds=backoff_seconds)

    # Analytics semantics: "sent" means the provider accepted this
    # notification exactly once (this terminal transition fires once per
    # notification, however many attempts preceded it). It is NOT proof the
    # recipient received or read the email -- no such evidence exists here,
    # so nothing is ever counted as recipient-delivered. "failed" fires only
    # at dead-letter exhaustion, not per retryable attempt.
    if user_id is not None:
        if delivered:
            _record_event("feedback_notification_sent", user_id, project_id)
        elif dead:
            _record_event("feedback_notification_failed", user_id, project_id)
    return "sent" if delivered else "failed"


def wake_notification_dispatcher() -> bool:
    """Interrupt the in-process dispatcher wait and recompute due work.

    Safe to call from synchronous FastAPI worker threads, idle when no
    dispatcher is active, and never raises into request handling. Returns
    whether a wake callback was successfully scheduled on the event loop.
    """
    with _dispatcher_state_lock:
        state = _dispatcher_state
    if state is None:
        return False
    loop = state.loop
    if loop.is_closed():
        return False
    try:
        loop.call_soon_threadsafe(state.wake_event.set)
        return True
    except RuntimeError:
        # The loop closed between the check and the callback enqueue.
        return False


def _dispatcher_retry_delay_seconds() -> float:
    """Delay before retrying after an unexpected dispatcher/database error."""
    return float(
        max(MIN_DISPATCH_RETRY_SECONDS, settings.NOTIFICATION_DISPATCH_INTERVAL_SECONDS)
    )


async def _run_notification_dispatcher(state: _DispatcherState) -> None:
    """Dispatch due work, then sleep until the next due time or a wake signal."""
    global _dispatcher_state

    stop_event = state.stop_event
    wake_event = state.wake_event
    try:
        while not stop_event.is_set():
            # Clear before touching the outbox so a schedule/wake that happens
            # during dispatch or next-due lookup leaves the event set and
            # prevents a lost wake-up before we sleep.
            wake_event.clear()
            retry_delay: Optional[float] = None
            try:
                await dispatch_due_notifications()
                next_due = next_notification_due_at()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("notification dispatcher iteration failed")
                next_due = None
                retry_delay = _dispatcher_retry_delay_seconds()

            if stop_event.is_set():
                break

            if retry_delay is not None:
                timeout: Optional[float] = retry_delay
            elif next_due is None:
                timeout = None
            else:
                timeout = max(0.0, (next_due - _utcnow()).total_seconds())
                if timeout == 0.0:
                    continue

            try:
                if timeout is None:
                    await wake_event.wait()
                else:
                    await asyncio.wait_for(wake_event.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                continue
    finally:
        with _dispatcher_state_lock:
            if _dispatcher_state is state:
                _dispatcher_state = None


async def start_notification_dispatcher() -> Optional[asyncio.Task]:
    """Start the single in-process outbox loop.

    The loop dispatches immediately, then waits until the earliest outbox due
    time. With no pending work it waits for an explicit wake (newly scheduled
    or cancelled work) instead of polling PostgreSQL.
    """
    global _dispatcher_state

    if not settings.FEEDBACK_NOTIFICATIONS_ENABLED:
        return None

    loop = asyncio.get_running_loop()
    with _dispatcher_state_lock:
        existing = _dispatcher_state
        if existing is not None and existing.task is not None and not existing.task.done():
            if existing.loop is loop:
                return existing.task
            raise RuntimeError(
                "notification dispatcher is already running on another event loop"
            )
        state = _DispatcherState(
            loop=loop,
            stop_event=asyncio.Event(),
            wake_event=asyncio.Event(),
        )
        _dispatcher_state = state

    task = asyncio.create_task(
        _run_notification_dispatcher(state),
        name="maker-notification-dispatcher",
    )
    state.task = task
    task._critique_stop_event = state.stop_event  # type: ignore[attr-defined]
    task._critique_wake_event = state.wake_event  # type: ignore[attr-defined]
    task._critique_dispatcher_state = state  # type: ignore[attr-defined]
    # A task cancelled before its coroutine ever starts never reaches the
    # coroutine's finally block, so clear our registration when the task ends.
    task.add_done_callback(_clear_dispatcher_state_on_done)
    return task


def _clear_dispatcher_state_on_done(task: asyncio.Task) -> None:
    """Drop dispatcher registration once its task is done (identity-safe)."""
    global _dispatcher_state
    state = getattr(task, "_critique_dispatcher_state", None)
    if state is None:
        return
    with _dispatcher_state_lock:
        if _dispatcher_state is state:
            _dispatcher_state = None


async def stop_notification_dispatcher(task: Optional[asyncio.Task]) -> None:
    """Signal the loop and wait for it to finish cleanly."""
    global _dispatcher_state

    if task is None:
        return
    stop_event = getattr(task, "_critique_stop_event", None)
    wake_event = getattr(task, "_critique_wake_event", None)
    state = getattr(task, "_critique_dispatcher_state", None)
    if stop_event is not None:
        stop_event.set()
    if wake_event is not None:
        wake_event.set()
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("notification dispatcher shutdown failed")
    finally:
        if state is not None:
            with _dispatcher_state_lock:
                if _dispatcher_state is state:
                    _dispatcher_state = None
