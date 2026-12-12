"""Protected internal endpoint for weekly digest runs.

Delivery is intentionally at-least-once. The provider is given a stable
idempotency key per owner and ISO week, and a successful send is recorded only
after the provider accepts the message. A crash or timeout between the provider
call and that record can therefore cause a retry; the same-week idempotency key
lets the provider collapse the duplicate when it supports idempotent requests.
The endpoint never claims exactly-once delivery.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hmac
import logging
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Request
from sqlalchemy import and_, insert, or_, update
from sqlalchemy.orm import Session

from app import email as email_service
from app.config import settings
from app.database import SessionLocal
from app.digest import build_digest
from app.models import (
    DigestDeliveredResponse,
    MakerNotificationPreference,
    Project,
    Question,
    Response,
    User,
)
from app.notifications import current_preference_token, usable_email
from app.rate_limit import rate_limit
from app.stats import calculate_stats

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/internal/digests",
    tags=["digests"],
    include_in_schema=False,
)

# A claim stays exclusive long enough to cover the provider timeout. A worker
# that dies after claiming the week leaves this lease behind; another run can
# recover the claim only after the lease expires.
DIGEST_CLAIM_LEASE = timedelta(minutes=30)

STATUS_BASELINING = "baselining"
STATUS_BASELINED = "baselined"
STATUS_SENDING = "sending"
STATUS_SENT = "sent"
STATUS_FAILED = "failed"
STATUS_UNKNOWN = "unknown"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def current_iso_week(now: Optional[datetime] = None) -> int:
    """Return the UTC ISO week key encoded as ``iso_year * 100 + iso_week``."""
    utc_now = (now or _utcnow()).astimezone(timezone.utc)
    iso = utc_now.isocalendar()
    return iso.year * 100 + iso.week


def _verify_digest_secret(authorization: Optional[str]) -> None:
    """Require a configured DIGEST_RUN_SECRET (404 if unset) and matching Bearer token."""
    secret = (settings.DIGEST_RUN_SECRET or "").strip()
    if not secret:
        raise HTTPException(status_code=404, detail="Not found")

    token = ""
    if authorization:
        parts = authorization.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()

    if not token or not hmac.compare_digest(
        token.encode("utf-8"), secret.encode("utf-8")
    ):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _list_candidate_owner_ids() -> list[int]:
    """Return IDs of owners with digest preferences enabled and a non-empty email."""
    with SessionLocal() as db:
        rows = (
            db.query(User.id)
            .join(
                MakerNotificationPreference,
                MakerNotificationPreference.user_id == User.id,
            )
            .filter(
                MakerNotificationPreference.digest_enabled.is_(True),
                User.email.isnot(None),
                User.email != "",
            )
            .order_by(User.id.asc())
            .all()
        )
        return [row[0] for row in rows]


def _response_ids(
    db: Session,
    project_ids: list[int],
    *,
    max_id: Optional[int] = None,
) -> list[int]:
    """Return response IDs for the owner's projects, optionally bounded."""
    if not project_ids:
        return []
    query = (
        db.query(Response.id)
        .join(Question, Response.question_id == Question.id)
        .filter(Question.project_id.in_(project_ids))
    )
    if max_id is not None:
        query = query.filter(Response.id <= max_id)
    return [row[0] for row in query.order_by(Response.id.asc()).all()]


def _insert_delivered(
    db: Session,
    owner_id: int,
    response_ids: list[int],
    delivered_at: datetime,
) -> None:
    """Record exact response IDs as included in a digest.

    The caller owns the transaction so a failure can roll back both the ledger
    and the owner's cursor/state update. Duplicate IDs are ignored defensively.
    """
    ids = sorted({int(response_id) for response_id in response_ids})
    if not ids:
        return

    existing = {
        row[0]
        for row in db.query(DigestDeliveredResponse.response_id)
        .filter(
            DigestDeliveredResponse.owner_id == owner_id,
            DigestDeliveredResponse.response_id.in_(ids),
        )
        .all()
    }
    rows = [
        {
            "owner_id": owner_id,
            "response_id": response_id,
            "delivered_at": delivered_at,
        }
        for response_id in ids
        if response_id not in existing
    ]
    if rows:
        db.execute(insert(DigestDeliveredResponse), rows)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Normalize naive datetimes (SQLite) for safe Python-side comparison."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _baseline_owner(
    db: Session,
    owner_id: int,
    project_ids: list[int],
    week_key: int,
    now: datetime,
) -> str:
    """Record the first-run baseline in one transaction without sending email.

    The baseline marks only responses observed in this transaction as already
    known. Responses not observed (including late-committed lower-ID rows that
    become visible later) remain absent from the delivery ledger and will be
    selected on a subsequent run. The claim and baseline commit are atomic, so a
    crash cannot leave a recoverable state that expands the baseline to include
    responses that arrived during the crash window.
    """
    result = db.execute(
        update(User)
        .where(
            User.id == owner_id,
            User.digest_last_response_id.is_(None),
            or_(
                User.digest_status.is_(None),
                and_(
                    User.digest_status == STATUS_BASELINING,
                    or_(
                        User.digest_lease_expires_at.is_(None),
                        User.digest_lease_expires_at <= now,
                    ),
                ),
            ),
        )
        .values(
            digest_week=week_key,
            digest_status=STATUS_BASELINING,
            digest_lease_expires_at=now + DIGEST_CLAIM_LEASE,
            digest_last_attempt_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        return "skipped"

    existing_ids = _response_ids(db, project_ids)
    _insert_delivered(db, owner_id, existing_ids, now)
    baseline_id = max(existing_ids) if existing_ids else 0

    finalize = db.execute(
        update(User)
        .where(
            User.id == owner_id,
            User.digest_last_response_id.is_(None),
            User.digest_week == week_key,
            User.digest_status == STATUS_BASELINING,
        )
        .values(
            digest_last_response_id=baseline_id,
            digest_status=STATUS_BASELINED,
            digest_lease_expires_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    if finalize.rowcount != 1:
        db.rollback()
        return "skipped"
    db.commit()
    return "baselined"


def _seed_legacy_delivery_history(
    db: Session,
    owner_id: int,
    project_ids: list[int],
    cursor: int,
) -> None:
    """Backfill the ledger for an owner that predates the ledger.

    ``digest_last_response_id`` is kept as a high-water mark for compatibility.
    When a database already has that cursor but no ledger rows, everything at
    or below the cursor is historical and must not be re-sent.
    """
    if cursor <= 0:
        return
    has_rows = (
        db.query(DigestDeliveredResponse.owner_id)
        .filter(DigestDeliveredResponse.owner_id == owner_id)
        .first()
    )
    if has_rows is not None:
        return
    historical_ids = _response_ids(db, project_ids, max_id=cursor)
    _insert_delivered(db, owner_id, historical_ids, _utcnow())
    db.commit()


def _select_undelivered_rows(
    db: Session,
    owner_id: int,
    project_ids: list[int],
) -> list[tuple[Response, int]]:
    """Select responses not yet recorded in the owner's delivery ledger."""
    if not project_ids:
        return []
    return (
        db.query(Response, Question.project_id)
        .join(Question, Response.question_id == Question.id)
        .outerjoin(
            DigestDeliveredResponse,
            and_(
                DigestDeliveredResponse.response_id == Response.id,
                DigestDeliveredResponse.owner_id == owner_id,
            ),
        )
        .filter(
            Question.project_id.in_(project_ids),
            DigestDeliveredResponse.response_id.is_(None),
        )
        .order_by(Response.id.asc())
        .all()
    )


def _earlier_responses(
    db: Session,
    owner_id: int,
    project_id: int,
) -> list[Response]:
    """Return responses already delivered for one project, for trend context."""
    return (
        db.query(Response)
        .join(Question, Response.question_id == Question.id)
        .join(
            DigestDeliveredResponse,
            and_(
                DigestDeliveredResponse.response_id == Response.id,
                DigestDeliveredResponse.owner_id == owner_id,
            ),
        )
        .filter(Question.project_id == project_id)
        .all()
    )


def _build_owner_digests(
    db: Session,
    projects: list[Project],
    owner_id: int,
    new_rows: list[tuple[Response, int]],
    cursor: int,
) -> tuple[list[dict], list[int], int]:
    """Build per-project digests for exactly the undelivered response batch."""
    by_project: dict[int, list[Response]] = defaultdict(list)
    batch_ids: list[int] = []
    max_response_id = cursor
    for response, project_id in new_rows:
        by_project[project_id].append(response)
        batch_ids.append(response.id)
        if response.id > max_response_id:
            max_response_id = response.id

    digests: list[dict] = []
    for project in projects:
        project_responses = by_project.get(project.id)
        if not project_responses:
            continue
        earlier_distribution = calculate_stats(
            _earlier_responses(db, owner_id, project.id)
        )
        digest_data, _ = build_digest(
            project, project_responses, earlier_distribution, cursor
        )
        digests.append(digest_data)

    return digests, batch_ids, max_response_id


def _claim_week(db: Session, owner_id: int, week_key: int, now: datetime) -> bool:
    """Atomically claim a week, allowing recovery of an expired sender lease.

    A claim is exclusive while ``digest_status`` is ``sending`` and the lease is
    in the future. A crashed worker leaves that state behind; once the lease
    expires the next run may reclaim it. ``unknown`` (a timed-out provider call
    that may still complete) is deliberately not reclaimable in the same week.
    """
    result = db.execute(
        update(User)
        .where(
            User.id == owner_id,
            or_(
                User.digest_week.is_(None),
                User.digest_week < week_key,
                and_(
                    User.digest_week == week_key,
                    User.digest_status.in_((STATUS_SENDING, STATUS_FAILED)),
                    or_(
                        User.digest_lease_expires_at.is_(None),
                        User.digest_lease_expires_at <= now,
                    ),
                ),
            ),
        )
        .values(
            digest_week=week_key,
            digest_status=STATUS_SENDING,
            digest_lease_expires_at=now + DIGEST_CLAIM_LEASE,
            digest_last_attempt_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1


def _release_week_claim(
    db: Session,
    owner_id: int,
    week_key: int,
    previous_week: Optional[int],
) -> None:
    """Release a claim after a confirmed provider failure so it can retry."""
    db.execute(
        update(User)
        .where(
            User.id == owner_id,
            User.digest_week == week_key,
            User.digest_status == STATUS_SENDING,
        )
        .values(
            digest_week=previous_week,
            digest_status=STATUS_FAILED,
            digest_lease_expires_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _mark_delivery_unknown(db: Session, owner_id: int, week_key: int) -> None:
    """Keep the week claimed when a provider call timed out ambiguously.

    The request may still be in flight, so releasing the claim could send a
    second copy immediately. The next ISO week can retry with the undelivered
    responses; the same-week provider idempotency key is not reused across
    weeks, so a retry is honestly at-least-once rather than exactly-once.
    """
    db.execute(
        update(User)
        .where(
            User.id == owner_id,
            User.digest_week == week_key,
            User.digest_status == STATUS_SENDING,
        )
        .values(
            digest_status=STATUS_UNKNOWN,
            digest_lease_expires_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _finalize_delivery(
    db: Session,
    owner_id: int,
    week_key: int,
    batch_ids: list[int],
    max_response_id: int,
    now: datetime,
) -> None:
    """Atomically record delivered responses, advance the watermark, and mark sent.

    The caller has already received a successful provider response. If this
    transaction fails, nothing is marked delivered and the lease can expire so
    a later run retries. That retry may repeat content, which is why delivery
    semantics are documented as at-least-once.
    """
    owner = db.get(User, owner_id)
    if owner is None:
        raise RuntimeError("owner disappeared during digest finalization")
    cursor = max(owner.digest_last_response_id or 0, max_response_id)
    _insert_delivered(db, owner_id, batch_ids, now)

    result = db.execute(
        update(User)
        .where(
            User.id == owner_id,
            User.digest_week == week_key,
            User.digest_status == STATUS_SENDING,
        )
        .values(
            digest_last_response_id=cursor,
            digest_status=STATUS_SENT,
            digest_lease_expires_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        raise RuntimeError("digest claim was lost before finalization")
    db.commit()


def _process_owner_digest(owner_id: int, week_key: int) -> str:
    """Process one owner's weekly digest inside an isolated DB transaction boundary."""
    with SessionLocal() as db:
        try:
            owner = db.get(User, owner_id)
            pref = (
                db.query(MakerNotificationPreference)
                .filter(MakerNotificationPreference.user_id == owner_id)
                .first()
            )
            if owner is None or pref is None or not pref.digest_enabled:
                return "skipped"

            to_email = usable_email(owner)
            if to_email is None:
                return "skipped"

            projects = (
                db.query(Project)
                .filter(Project.owner_id == owner_id)
                .order_by(Project.id.asc())
                .all()
            )
            project_ids = [project.id for project in projects]
            now = _utcnow()

            # First-ever run: record history as already known, send nothing.
            if owner.digest_last_response_id is None:
                return _baseline_owner(db, owner_id, project_ids, week_key, now)

            cursor = int(owner.digest_last_response_id)
            _seed_legacy_delivery_history(db, owner_id, project_ids, cursor)

            new_rows = _select_undelivered_rows(db, owner_id, project_ids)
            if not new_rows:
                return "skipped"

            digests, batch_ids, max_response_id = _build_owner_digests(
                db, projects, owner_id, new_rows, cursor
            )
            if not digests:
                return "skipped"

            preferences_token = current_preference_token(db, owner_id)
            previous_week = owner.digest_week
            if not _claim_week(db, owner_id, week_key, now):
                return "skipped"

            outcome, error_code = email_service.send_weekly_digest(
                to_email,
                digests,
                preferences_token=preferences_token,
                idempotency_key=f"critique-digest:{owner_id}:{week_key}",
            )

            if outcome == "sent":
                _finalize_delivery(
                    db,
                    owner_id,
                    week_key,
                    batch_ids,
                    max_response_id,
                    now,
                )
                return "sent"

            if outcome == "timeout":
                # The provider request may still complete; do not release the
                # week or claim a confirmed failure.
                _mark_delivery_unknown(db, owner_id, week_key)
                return "unknown"

            logger.error(
                "digest_run: provider dispatch failed owner_id=%s error_code=%s",
                owner_id,
                error_code or "unknown",
            )
            _release_week_claim(db, owner_id, week_key, previous_week)
            return "failed"
        except Exception as exc:
            db.rollback()
            # Log only the exception class: provider messages/tracebacks can echo
            # request details, recipients, or credentials.
            logger.error(
                "digest_run: owner processing failed owner_id=%s error_type=%s",
                owner_id,
                type(exc).__name__,
            )
            return "failed"


@router.post("/run")
def run_weekly_digests(
    request: Request,
    authorization: Optional[str] = Header(default=None),
):
    """Trigger one weekly digest pass across opted-in owners with new feedback."""
    # The broad bucket protects the unauthenticated surface from brute force
    # and request floods. Only authenticated calls consume the tighter
    # digest_run bucket, so bad tokens cannot exhaust the scheduler's quota.
    rate_limit("digest_auth")(request)
    _verify_digest_secret(authorization)
    rate_limit("digest_run")(request)

    week_key = current_iso_week()
    owner_ids = _list_candidate_owner_ids()

    counts = {
        "sent": 0,
        "skipped": 0,
        "failed": 0,
        "unknown": 0,
        "baselined": 0,
    }
    for owner_id in owner_ids:
        status = _process_owner_digest(owner_id, week_key)
        counts[status] = counts.get(status, 0) + 1

    return {
        "week": week_key,
        "processed": len(owner_ids),
        **counts,
    }

