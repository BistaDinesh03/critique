from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from app.database import get_db
from app.analytics import track_event, get_or_create_visitor_id, set_visitor_cookie
from app.auth import get_current_user_optional
from app.models import User
from app.rate_limit import rate_limit

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

VALID_EVENTS = {
    "page_view",
    "discover_view",
    "project_view",
    "feedback_form_viewed",
    "feedback_start",
    "feedback_submit",
    "feedback_submit_attempt",
    "feedback_submit_error",
    "feedback_submit_validation_failed",
    "feedback_submit_rate_limited",
    "feedback_submit_unauthorized",
    "feedback_submit_forbidden",
    "feedback_submit_project_missing",
    "feedback_submit_server_error",
    "feedback_submit_network_error",
    "feedback_already_responded",
    "project_submit",
    "project_create_attempt",
    "project_create_validation_failed",
    "project_create_rate_limited",
    "project_create_unauthorized",
    "project_create_forbidden",
    "project_create_server_error",
    "project_create_network_error",
    "project_published",
    "first_feedback_received",
    "login_prompt_shown",
    "login_started",
    "login_success",
    "login_succeeded",
    "account_created",
    "feedback_resume",
    "auth_method_selected_github",
    "auth_method_selected_email",
    "email_verification_sent",
    "email_verification_success",
    "email_link_opened",
    "email_link_expired",
    "email_link_invalid",
    "email_link_failed",
    "share_ui_shown",
    "share_copy_link",
    "share_copy_post",
    "share_option_clicked",
    "feedback_notification_queued",
    "feedback_notification_sent",
    "feedback_notification_failed",
    "maker_feedback_viewed",
    "maker_returned_to_feedback",
    "maker_my_projects_viewed",
    "maker_results_page_viewed",
}


@router.post("/track")
def track(
    event_name: str,
    request: Request,
    project_id: int = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
    _: None = Depends(rate_limit("analytics")),
):
    """Track an analytics event with strict validation."""
    if not event_name or event_name not in VALID_EVENTS:
        raise HTTPException(status_code=400, detail="Invalid event name")

    visitor_id = get_or_create_visitor_id(request)
    user_id = current_user.id if current_user else None

    success = track_event(
        db=db,
        event_name=event_name,
        visitor_id=visitor_id,
        user_id=user_id,
        project_id=project_id,
    )

    response = JSONResponse({"ok": success})
    set_visitor_cookie(response, visitor_id)
    return response
