"""Protected internal endpoint for weekly digest runs."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hmac
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from app import email as email_service
from app.config import settings
from app.database import SessionLocal
from app.digest import build_digest
from app.models import MakerNotificationPreference, Project, Question, Response, User
from app.notifications import usable_email
from app.rate_limit import rate_limit
from app.stats import calculate_stats

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/digests", tags=["digests"])


def current_iso_week(now: Optional[datetime] = None) -> int:
    """Return the UTC ISO week key encoded as ``iso_year * 100 + iso_week``."""
    utc_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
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


def _build_owner_digests(
    db: Session,
    projects: list[Project],
    cursor: int,
) -> tuple[list[dict], int] | tuple[None, None]:
    """Select new responses after ``cursor`` and compute per-project digest payloads."""
    project_ids = [project.id for project in projects]
    if not project_ids:
        return None, None

    new_rows = (
        db.query(Response, Question.project_id)
        .join(Question, Response.question_id == Question.id)
        .filter(
            Question.project_id.in_(project_ids),
            Response.id > cursor,
        )
        .order_by(Response.id.asc())
        .all()
    )
    if not new_rows:
        return None, None

    by_project: dict[int, list[Response]] = defaultdict(list)
    max_response_id = cursor
    for resp, project_id in new_rows:
        by_project[project_id].append(resp)
        if resp.id > max_response_id:
            max_response_id = resp.id

    digests: list[dict] = []
    for project in projects:
        proj_responses = by_project.get(project.id)
        if not proj_responses:
            continue
        if cursor > 0:
            earlier_responses = (
                db.query(Response)
                .join(Question, Response.question_id == Question.id)
                .filter(
                    Question.project_id == project.id,
                    Response.id <= cursor,
                )
                .all()
            )
        else:
            earlier_responses = []
        earlier_distribution = calculate_stats(earlier_responses)
        digest_data, _ = build_digest(
            project, proj_responses, earlier_distribution, cursor
        )
        digests.append(digest_data)

    return digests, max_response_id


def _claim_week(db: Session, owner_id: int, week_key: int) -> bool:
    """Atomically claim ``week_key`` for ``owner_id`` if not already sent this week."""
    result = db.execute(
        update(User)
        .where(
            User.id == owner_id,
            or_(User.digest_week.is_(None), User.digest_week < week_key),
        )
        .values(digest_week=week_key)
    )
    db.commit()
    return result.rowcount == 1


def _release_week_claim(
    db: Session, owner_id: int, week_key: int, previous_week: Optional[int]
) -> None:
    """Release a week claim after dispatch failure so subsequent runs can retry."""
    db.execute(
        update(User)
        .where(User.id == owner_id, User.digest_week == week_key)
        .values(digest_week=previous_week)
    )
    db.commit()


def _advance_cursor(db: Session, owner_id: int, max_response_id: int) -> None:
    """Advance ``digest_last_response_id`` monotonically after successful dispatch."""
    db.execute(
        update(User)
        .where(
            User.id == owner_id,
            or_(
                User.digest_last_response_id.is_(None),
                User.digest_last_response_id < max_response_id,
            ),
        )
        .values(digest_last_response_id=max_response_id)
    )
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

            if owner.digest_week is not None and owner.digest_week >= week_key:
                return "skipped"

            cursor = owner.digest_last_response_id or 0
            previous_week = owner.digest_week

            projects = (
                db.query(Project)
                .filter(Project.owner_id == owner_id)
                .order_by(Project.id.asc())
                .all()
            )
            digests, max_response_id = _build_owner_digests(db, projects, cursor)
            if not digests or max_response_id is None:
                return "skipped"

            if not _claim_week(db, owner_id, week_key):
                return "skipped"

            try:
                dispatched = bool(email_service.send_weekly_digest(to_email, digests))
            except Exception:
                logger.exception(
                    "digest_run: dispatch raised unexpectedly for owner_id=%s",
                    owner_id,
                )
                dispatched = False

            if not dispatched:
                _release_week_claim(db, owner_id, week_key, previous_week)
                return "failed"

            _advance_cursor(db, owner_id, max_response_id)
            return "sent"
        except Exception:
            db.rollback()
            logger.exception("digest_run: isolated owner processing failed for owner_id=%s", owner_id)
            return "failed"


@router.post("/run", dependencies=[Depends(rate_limit("digest_run"))])
def run_weekly_digests(authorization: Optional[str] = Header(default=None)):
    """Trigger one weekly digest pass across opted-in owners with new feedback."""
    _verify_digest_secret(authorization)
    week_key = current_iso_week()
    owner_ids = _list_candidate_owner_ids()

    counts = {"sent": 0, "skipped": 0, "failed": 0}
    for owner_id in owner_ids:
        status = _process_owner_digest(owner_id, week_key)
        counts[status] += 1

    return {
        "week": week_key,
        "processed": len(owner_ids),
        **counts,
    }
