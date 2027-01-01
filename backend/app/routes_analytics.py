import logging
import re

from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from app.database import get_db
from app.analytics import track_event, get_or_create_visitor_id, set_visitor_cookie
from app.auth import get_current_user_optional
from app.models import Project, User
from app.rate_limit import rate_limit

router = APIRouter(prefix="/api/analytics", tags=["analytics"])
logger = logging.getLogger(__name__)

# A random key (crypto.randomUUID() or 32 hex digits), never text.
_EVENT_KEY_PATTERN = re.compile(r"^[0-9a-f-]{32,36}$")

# Same shape the request-id middleware accepts (backend/app/main.py). An
# analytics caller may echo the X-Request-ID of the request it is reporting on
# so the event and the server log line can be joined. It is logged, never
# stored, and never treated as an identifier of a person.
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,64}$")

# Public POST /api/analytics/track allowlist. These are events the browser can
# observe or initiate itself: page views, UI interactions, and client-observed
# request outcomes.
CLIENT_TRACKABLE_EVENTS = {
    "page_view",
    "discover_view",
    "discover_search_completed",
    "discover_search_zero_results",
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
    "login_prompt_shown",
    "login_started",
    "login_success",
    "feedback_resume",
    "auth_method_selected_github",
    "auth_method_selected_email",
    "email_verification_sent",
    "email_verification_success",
    "share_ui_shown",
    "share_copy_link",
    "share_copy_post",
    "share_option_clicked",
    "maker_my_projects_viewed",
    "maker_results_page_viewed",
}

# Outcomes confirmed by trusted server-side code only. They are recorded by
# direct track_event() calls in auth.py, analytics.py (via routes_responses.py),
# routes_projects.py, and notifications.py. The public /track endpoint rejects
# these names with 400 and stores nothing.
SERVER_AUTHORITATIVE_EVENTS = {
    "project_published",
    "first_feedback_received",
    "login_succeeded",
    "account_created",
    "email_link_opened",
    "email_link_expired",
    "email_link_invalid",
    "email_link_failed",
    "feedback_notification_queued",
    "feedback_notification_sent",
    "feedback_notification_failed",
    "maker_feedback_viewed",
    "maker_returned_to_feedback",
}


@router.post("/track")
def track(
    event_name: str,
    request: Request,
    project_id: int = None,
    event_key: str = None,
    request_id: str = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
    _: None = Depends(rate_limit("analytics")),
):
    """Track a client-observable analytics event with strict validation."""
    if not event_name or event_name not in CLIENT_TRACKABLE_EVENTS:
        raise HTTPException(status_code=400, detail="Invalid event name")
    if event_key is not None and not _EVENT_KEY_PATTERN.match(event_key):
        raise HTTPException(status_code=400, detail="Invalid event key")

    # An invalid correlation id is dropped rather than rejected: analytics must
    # not turn a reporting detail into a failed write. Only a validated id is
    # logged, which also keeps caller-controlled text out of the log.
    correlation_id = request_id if request_id and _REQUEST_ID_PATTERN.fullmatch(request_id) else None

    visitor_id = get_or_create_visitor_id(request)
    user_id = current_user.id if current_user else None

    if project_id is not None and db.query(Project.id).filter(Project.id == project_id).first() is None:
        # An unknown project is the caller's mistake, not a failed write:
        # 200 with ok false, as before, so the client does not retry it.
        success, status = False, 200
    else:
        success = track_event(
            db=db,
            event_name=event_name,
            visitor_id=visitor_id,
            user_id=user_id,
            project_id=project_id,
            event_key=event_key,
            project_verified=project_id is not None,
        )
        # A write that failed is not acknowledged: 503 tells the client to retry.
        status = 200 if success else 503

    if correlation_id is not None:
        # Joins this event to the feedback request that produced it. No visitor,
        # user, project, or free text is logged alongside it.
        logger.info("analytics_event name=%s request_id=%s", event_name, correlation_id)

    response = JSONResponse({"ok": success}, status_code=status)
    set_visitor_cookie(response, visitor_id)
    return response
