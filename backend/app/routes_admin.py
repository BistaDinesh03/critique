"""Owner-only admin moderation API endpoints."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import settings
from app.csrf import require_csrf
from app.database import get_db
from app.models import (
    AnalyticsEvent,
    EmailLoginToken,
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationAttempt,
    Project,
    ProjectView,
    Question,
    Response,
    User,
)

logger = logging.getLogger("app.admin")

router = APIRouter(prefix="/api/admin", tags=["admin"])


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.username not in settings.ANALYTICS_OWNER_USERNAMES:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


def _delete_project_cascade(db: Session, project_id: int) -> None:
    question_ids = [
        row.id
        for row in db.query(Question.id).filter(Question.project_id == project_id).all()
    ]
    if question_ids:
        db.query(Response).filter(Response.question_id.in_(question_ids)).delete(
            synchronize_session=False
        )
    db.query(Question).filter(Question.project_id == project_id).delete(
        synchronize_session=False
    )
    db.query(AnalyticsEvent).filter(AnalyticsEvent.project_id == project_id).delete(
        synchronize_session=False
    )
    db.query(ProjectView).filter(ProjectView.project_id == project_id).delete(
        synchronize_session=False
    )
    notif_ids = [
        row.id
        for row in db.query(MakerNotification.id)
        .filter(MakerNotification.project_id == project_id)
        .all()
    ]
    if notif_ids:
        db.query(MakerNotificationAttempt).filter(
            MakerNotificationAttempt.notification_id.in_(notif_ids)
        ).delete(synchronize_session=False)
    db.query(MakerFeedbackEvent).filter(
        MakerFeedbackEvent.project_id == project_id
    ).delete(synchronize_session=False)
    db.query(MakerNotification).filter(
        MakerNotification.project_id == project_id
    ).delete(synchronize_session=False)
    db.query(Project).filter(Project.id == project_id).delete(synchronize_session=False)


@router.get("/overview")
def admin_overview(
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    users = db.query(User).order_by(User.id.desc()).limit(100).all()
    projects = db.query(Project).order_by(Project.id.desc()).limit(100).all()
    responses = db.query(Response).order_by(Response.id.desc()).limit(100).all()
    return {
        "metrics": {
            "users": db.query(User).count(),
            "projects": db.query(Project).count(),
            "responses": db.query(Response).count(),
        },
        "users": [
            {
                "id": u.id,
                "username": u.username,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
            for u in users
        ],
        "projects": [
            {
                "id": p.id,
                "title": p.title,
                "owner_id": p.owner_id,
                "feedback_count": p.feedback_count,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in projects
        ],
        "responses": [
            {
                "id": r.id,
                "question_id": r.question_id,
                "clarity": r.clarity,
                "would_use": r.would_use,
                "suggestion": r.suggestion,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in responses
        ],
    }


@router.delete("/projects/{project_id}")
def admin_delete_project(
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    _: None = Depends(require_csrf),
):
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    _delete_project_cascade(db, project_id)
    db.commit()
    logger.info("admin_delete_project actor=%s project_id=%s", admin.username, project_id)
    return {"ok": True, "deleted_project_id": project_id}


@router.delete("/responses/{response_id}")
def admin_remove_feedback(
    response_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    _: None = Depends(require_csrf),
):
    resp = db.query(Response).filter(Response.id == response_id).first()
    if not resp:
        raise HTTPException(status_code=404, detail="Feedback not found")
    question = db.query(Question).filter(Question.id == resp.question_id).first()
    if question:
        project = db.query(Project).filter(Project.id == question.project_id).first()
        if project and project.feedback_count > 0:
            project.feedback_count -= 1
    db.query(MakerFeedbackEvent).filter(
        MakerFeedbackEvent.response_id == response_id
    ).delete(synchronize_session=False)
    db.delete(resp)
    db.commit()
    logger.info("admin_remove_feedback actor=%s response_id=%s", admin.username, response_id)
    return {"ok": True, "deleted_response_id": response_id}


@router.post("/users/{user_id}/ban")
def admin_ban_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    _: None = Depends(require_csrf),
):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot ban yourself")
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    project_ids = [
        row.id for row in db.query(Project.id).filter(Project.owner_id == user_id).all()
    ]
    for pid in project_ids:
        _delete_project_cascade(db, pid)
    user_responses = db.query(Response).filter(Response.user_id == user_id).all()
    if user_responses:
        resp_ids = [r.id for r in user_responses]
        db.query(MakerFeedbackEvent).filter(
            MakerFeedbackEvent.response_id.in_(resp_ids)
        ).delete(synchronize_session=False)
        for r in user_responses:
            q = db.query(Question).filter(Question.id == r.question_id).first()
            if q:
                proj = db.query(Project).filter(Project.id == q.project_id).first()
                if proj and proj.feedback_count > 0:
                    proj.feedback_count -= 1
        db.query(Response).filter(Response.id.in_(resp_ids)).delete(
            synchronize_session=False
        )
    db.query(AnalyticsEvent).filter(AnalyticsEvent.user_id == user_id).update(
        {AnalyticsEvent.user_id: None}, synchronize_session=False
    )
    db.query(EmailLoginToken).filter(EmailLoginToken.user_id == user_id).update(
        {EmailLoginToken.user_id: None}, synchronize_session=False
    )
    db.query(ProjectView).filter(ProjectView.user_id == user_id).delete(synchronize_session=False)
    db.delete(target)
    db.commit()
    logger.info("admin_ban_user actor=%s target_user_id=%s", admin.username, user_id)
    return {"ok": True, "banned_user_id": user_id}
