import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response as FastAPIResponse
from sqlalchemy import and_, case, func
from sqlalchemy.orm import Session
from app.database import get_db, in_int64_range
from app.models import Project, Question, Response, User, ProjectView
from app.notifications import mark_feedback_read, unread_count as count_unread_feedback
from app.schemas import MarkFeedbackReadOut, ResponseOwnerOut
from app.stats import calculate_stats_from_counts
from app.auth import get_current_user, get_current_user_optional
from app.csrf import require_csrf
from app.rate_limit import rate_limit

router = APIRouter(prefix="/api/projects", tags=["results"])


def _sanitize_csv_cell(value: str) -> str:
    """Neutralize spreadsheet formula injection for CSV export."""
    if value and isinstance(value, str):
        if value[0] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + value
    return value if value is not None else ""


@router.post(
    "/{project_id}/feedback/mark-read", response_model=MarkFeedbackReadOut
)
def mark_project_feedback_read(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("feedback_mark_read")),
):
    """Mark this owner's unread feedback as read after a successful page load."""
    if not in_int64_range(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if project.owner_id != current_user.id:
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        return mark_feedback_read(db, project_id, current_user.id)
    except PermissionError:
        raise HTTPException(status_code=403, detail="Forbidden") from None


@router.get("/{project_id}/results.csv")
def export_project_results_csv(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Export project feedback to CSV. Owner only."""
    if not in_int64_range(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.owner_id != current_user.id:
        raise HTTPException(status_code=403, detail="Forbidden")

    question = (
        db.query(Question)
        .filter(Question.project_id == project_id, Question.is_active == True)
        .order_by(Question.created_at.desc())
        .first()
    )

    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(["created_at", "clarity", "would_use", "suggestion"])

    if question:
        responses = (
            db.query(Response)
            .filter(Response.question_id == question.id)
            .order_by(Response.created_at.desc())
            .all()
        )
        for r in responses:
            writer.writerow([
                r.created_at.isoformat() if r.created_at else "",
                _sanitize_csv_cell(r.clarity),
                _sanitize_csv_cell(r.would_use),
                _sanitize_csv_cell(r.suggestion or ""),
            ])

    return FastAPIResponse(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="project-{project_id}-feedback.csv"',
        },
    )


@router.get("/{project_id}/results")
def get_project_results(
    project_id: int,
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """Get aggregated results. Public stats; owner sees paginated written responses."""
    if not in_int64_range(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Server-side authorization: use authenticated session, NOT client headers
    is_owner = current_user is not None and project.owner_id == current_user.id
    discover_impressions = None
    views_count = None
    unread_feedback_count = 0
    if is_owner:
        unread_feedback_count = count_unread_feedback(db, project_id, current_user.id)
        discover_impressions = project.discover_impressions or 0
        views_count = (
            db.query(func.count(ProjectView.id))
            .filter(ProjectView.project_id == project_id)
            .scalar()
            or 0
        )

    question = (
        db.query(Question)
        .filter(Question.project_id == project_id, Question.is_active == True)
        .order_by(Question.created_at.desc())
        .first()
    )
    if not question:
        return {
            "project_id": project_id,
            "project_title": project.title,
            "question_text": None,
            "stats": calculate_stats_from_counts(0, {}, {}),
            "responses": [],
            "responses_total": 0,
            "written_total": 0,
            "limit": limit,
            "offset": offset,
            "has_more": False,
            "is_owner": is_owner,
            "discover_impressions": discover_impressions,
            "views_count": views_count,
            "unread_count": unread_feedback_count,
        }

    agg = (
        db.query(
            func.count(Response.id).label("total"),
            func.sum(case((Response.clarity == "very_clear", 1), else_=0)).label("very_clear"),
            func.sum(case((Response.clarity == "mostly_clear", 1), else_=0)).label("mostly_clear"),
            func.sum(case((Response.clarity == "confusing", 1), else_=0)).label("confusing"),
            func.sum(case((Response.would_use == "yes", 1), else_=0)).label("yes"),
            func.sum(case((Response.would_use == "maybe", 1), else_=0)).label("maybe"),
            func.sum(case((Response.would_use == "no", 1), else_=0)).label("no"),
            func.sum(
                case(
                    (and_(Response.suggestion.isnot(None), func.trim(Response.suggestion) != ""), 1),
                    else_=0,
                )
            ).label("written_total"),
        )
        .filter(Response.question_id == question.id)
        .one()
    )

    total = int(agg.total or 0)
    written_total = int(agg.written_total or 0)
    stats = calculate_stats_from_counts(
        total=total,
        clarity_counts={
            "very_clear": agg.very_clear or 0,
            "mostly_clear": agg.mostly_clear or 0,
            "confusing": agg.confusing or 0,
        },
        would_use_counts={
            "yes": agg.yes or 0,
            "maybe": agg.maybe or 0,
            "no": agg.no or 0,
        },
    )

    response_out = []
    if is_owner and total > 0:
        responses = (
            db.query(Response)
            .filter(Response.question_id == question.id)
            .order_by(Response.created_at.desc(), Response.id.desc())
            .limit(limit)
            .offset(offset)
            .all()
        )
        response_out = [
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

    has_more = is_owner and (offset + len(response_out) < total)

    return {
        "project_id": project_id,
        "project_title": project.title,
        "question_text": question.text,
        "stats": stats,
        "responses": response_out,
        "responses_total": total if is_owner else 0,
        "written_total": written_total if is_owner else 0,
        "limit": limit,
        "offset": offset,
        "has_more": has_more,
        "is_owner": is_owner,
        "discover_impressions": discover_impressions,
        "views_count": views_count,
        "unread_count": unread_feedback_count,
    }
