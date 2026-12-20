import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import update
from sqlalchemy.orm import Session
from app.database import get_db, in_int64_range
from app.models import Project, Question, Response, User
from app.schemas import ResponseCreate, ResponseOut, ResponseOwnerOut
from app.analytics import record_first_feedback_event
from app.auth import get_current_user_optional
from app.csrf import require_csrf
from app.rate_limit import rate_limit
from app.client_ip import get_client_ip
from app.ip_hash import hash_ip as _hash_ip
from app.notifications import schedule_feedback_notification

router = APIRouter(prefix="/api/projects", tags=["responses"])
logger = logging.getLogger(__name__)


def hash_ip(ip: str) -> str:
    """Hash an IP address for privacy-preserving duplicate detection."""
    return _hash_ip(ip)


@router.post("/{project_id}/responses", response_model=ResponseOut, status_code=201)
def create_response(
    project_id: int,
    response_data: ResponseCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: Optional[User] = Depends(get_current_user_optional),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("response_submit")),
):
    """Submit a structured response. Supports guest and authenticated submissions."""
    if not in_int64_range(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    project = (
        db.query(Project)
        .filter(Project.id == project_id)
        .with_for_update()
        .first()
    )
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Prevent project owners from submitting feedback to themselves.
    if user is not None and user.id == project.owner_id:
        raise HTTPException(
            status_code=403,
            detail=(
                "You cannot respond to your own project. "
                "View aggregated results instead."
            ),
        )

    # Lock the active question for the duration of the duplicate check and the
    # insert. Two concurrent submissions for the same question are then
    # serialised on PostgreSQL, so the second one sees the first one's row and
    # answers 409 instead of inserting a duplicate. SQLite ignores
    # ``FOR UPDATE`` (it serialises writes itself), which keeps tests and local
    # development working unchanged.
    question = (
        db.query(Question)
        .filter(Question.project_id == project_id, Question.is_active == True)
        .order_by(Question.created_at.desc())
        .with_for_update()
        .first()
    )
    if not question:
        raise HTTPException(status_code=404, detail="No active question for this project")

    client_ip = get_client_ip(request)
    ip_hash = hash_ip(client_ip)

    # Duplicate check: authenticated users can only respond once per question.
    # Guest submissions are deduplicated by IP hash within a short window.
    if user is not None:
        existing = (
            db.query(Response)
            .filter(Response.question_id == question.id, Response.user_id == user.id)
            .first()
        )
        if existing:
            raise HTTPException(status_code=409, detail="You have already responded to this question")
    else:
        # Guest dedup: block only if the same IP hash responded within the
        # last hour. This prevents rapid duplicate submissions while reducing
        # false positives for shared IPs (offices, VPNs, etc.).
        cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
        recent_guest = (
            db.query(Response)
            .filter(
                Response.question_id == question.id,
                Response.user_id.is_(None),
                Response.ip_hash == ip_hash,
                Response.created_at >= cutoff,
            )
            .first()
        )
        if recent_guest:
            raise HTTPException(status_code=409, detail="You have already responded to this question")

    response = Response(
        clarity=response_data.clarity,
        would_use=response_data.would_use,
        suggestion=response_data.suggestion,
        question_id=question.id,
        user_id=user.id if user is not None else None,
        ip_hash=ip_hash,
    )
    db.add(response)

    # Atomically claim "first feedback" when counter is still 0. This prevents
    # duplicate first_feedback_received events under concurrent submissions.
    # The project row lock above serializes on Postgres; the conditional update
    # provides an atomic guard on SQLite as well.
    now = datetime.now(timezone.utc)
    first_claim = db.execute(
        update(Project)
        .where(Project.id == project.id)
        .where((Project.feedback_count == 0) | (Project.feedback_count.is_(None)))
        .values(feedback_count=1, last_feedback_at=now)
    )
    is_first_feedback = first_claim.rowcount == 1
    if not is_first_feedback:
        db.execute(
            update(Project)
            .where(Project.id == project.id)
            .values(
                feedback_count=Project.feedback_count + 1,
                last_feedback_at=now,
            )
        )

    # Increment user feedback counters (only for authenticated users)
    if user is not None:
        user.feedback_given_count = (user.feedback_given_count or 0) + 1
        user.feedback_score = (user.feedback_score or 0) + 1

    # The first-feedback analytics event is recorded *after* this transaction
    # commits, in its own session (see below). It used to be inserted here,
    # which meant a failing analytics write rolled back the stored response --
    # losing real feedback to protect a counter.
    db.commit()
    db.refresh(response)

    # The response is durable. Record the authoritative first-feedback event
    # independently: analytics storage must never decide whether feedback (or
    # the notification scheduling below) survives. The helper swallows and
    # logs its own failures; the guard here is defense-in-depth at the boundary.
    if is_first_feedback:
        try:
            record_first_feedback_event(project.id, project.owner_id)
        except Exception:
            logger.exception("first_feedback_received recording failed at route boundary")

    # The response is already durable. Scheduling uses its own session and
    # swallows every failure, so notification work can never turn a successful
    # 201 into an error for the reviewer. The extra guard here is deliberate
    # defense-in-depth at the API boundary.
    try:
        schedule_feedback_notification(
            response_id=response.id,
            project_id=project.id,
            owner_id=project.owner_id,
            created_at=response.created_at,
        )
    except Exception:
        logger.exception("feedback notification scheduling failed at route boundary")

    return response


@router.get("/{project_id}/responses")
def list_responses(
    project_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """List responses. Public sees stats only; owner sees written suggestions."""
    if not in_int64_range(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    question = (
        db.query(Question)
        .filter(Question.project_id == project_id, Question.is_active == True)
        .order_by(Question.created_at.desc())
        .first()
    )
    if not question:
        return []

    responses = (
        db.query(Response)
        .filter(Response.question_id == question.id)
        .order_by(Response.created_at.desc())
        .all()
    )

    # Server-side authorization: use authenticated session, NOT client headers
    is_owner = current_user is not None and project.owner_id == current_user.id

    if is_owner:
        return [
            ResponseOwnerOut(
                id=r.id,
                clarity=r.clarity,
                would_use=r.would_use,
                suggestion=r.suggestion,
                question_id=r.question_id,
                created_at=r.created_at,
            )
            for r in responses
        ]

    return [
        ResponseOut(
            id=r.id,
            clarity=r.clarity,
            would_use=r.would_use,
            question_id=r.question_id,
            created_at=r.created_at,
        )
        for r in responses
    ]
