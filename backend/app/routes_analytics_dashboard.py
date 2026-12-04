from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import func
from app.database import get_db
from app.models import AnalyticsEvent, User
from app.auth import get_current_user
from app.config import settings

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

# Owner usernames allowed to view dashboard
OWNER_USERNAMES = settings.ANALYTICS_OWNER_USERNAMES


def _parse_iso_datetime(value: Optional[str], param_name: str) -> Optional[datetime]:
    """Parse an ISO 8601 string into a UTC datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {param_name} date format. Expected ISO 8601 (e.g. YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ).",
        )


@router.get("/dashboard")
def get_analytics_dashboard(
    start: Optional[str] = Query(None, description="Start datetime in ISO 8601 (inclusive)"),
    end: Optional[str] = Query(None, description="End datetime in ISO 8601 (exclusive)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Owner-only analytics dashboard with optional date range filtering."""
    username = current_user.username.casefold()
    if not any(username == owner.casefold() for owner in OWNER_USERNAMES):
        raise HTTPException(status_code=403, detail="Not authorized")

    start_dt = _parse_iso_datetime(start, "start")
    end_dt = _parse_iso_datetime(end, "end")

    if start_dt and end_dt and start_dt >= end_dt:
        raise HTTPException(
            status_code=400,
            detail="Invalid date range: start must be earlier than end.",
        )

    filters = []
    if start_dt:
        filters.append(AnalyticsEvent.created_at >= start_dt.replace(tzinfo=None))
    if end_dt:
        filters.append(AnalyticsEvent.created_at < end_dt.replace(tzinfo=None))

    def count_event(name: str) -> int:
        q = db.query(func.count(AnalyticsEvent.id)).filter(AnalyticsEvent.event_name == name)
        for f in filters:
            q = q.filter(f)
        return q.scalar() or 0

    total_page_views = count_event("page_view")
    total_discover_views = count_event("discover_view")
    total_project_views = count_event("project_view")
    total_feedback_form_viewed = count_event("feedback_form_viewed")
    total_feedback_starts = count_event("feedback_start")
    total_feedback_submits = count_event("feedback_submit")
    total_project_submits = count_event("project_submit")
    total_project_create_attempts = count_event("project_create_attempt")
    total_project_published = count_event("project_published")
    total_project_create_validation_failed = count_event("project_create_validation_failed")
    total_project_create_rate_limited = count_event("project_create_rate_limited")
    total_project_create_unauthorized = count_event("project_create_unauthorized")
    total_project_create_forbidden = count_event("project_create_forbidden")
    total_project_create_server_error = count_event("project_create_server_error")
    total_project_create_network_error = count_event("project_create_network_error")
    total_first_feedback_received = count_event("first_feedback_received")
    total_maker_feedback_viewed = count_event("maker_feedback_viewed")
    total_maker_returned_to_feedback = count_event("maker_returned_to_feedback")
    total_maker_results_page_viewed = count_event("maker_results_page_viewed")
    total_maker_my_projects_viewed = count_event("maker_my_projects_viewed")
    total_feedback_notification_queued = count_event("feedback_notification_queued")
    total_feedback_notification_sent = count_event("feedback_notification_sent")
    total_feedback_notification_failed = count_event("feedback_notification_failed")
    total_login_prompts = count_event("login_prompt_shown")
    total_login_starts = count_event("login_started")
    total_login_successes = count_event("login_success")
    total_feedback_resumes = count_event("feedback_resume")
    total_feedback_submit_attempts = count_event("feedback_submit_attempt")
    total_feedback_submit_errors = count_event("feedback_submit_error")
    total_feedback_already_responded = count_event("feedback_already_responded")
    total_feedback_validation_failed = count_event("feedback_submit_validation_failed")
    total_feedback_rate_limited = count_event("feedback_submit_rate_limited")
    total_feedback_unauthorized = count_event("feedback_submit_unauthorized")
    total_feedback_forbidden = count_event("feedback_submit_forbidden")
    total_feedback_project_missing = count_event("feedback_submit_project_missing")
    total_feedback_server_error = count_event("feedback_submit_server_error")
    total_feedback_network_error = count_event("feedback_submit_network_error")
    total_auth_method_github = count_event("auth_method_selected_github")
    total_auth_method_email = count_event("auth_method_selected_email")
    total_email_verification_sent = count_event("email_verification_sent")
    total_email_verification_success = count_event("email_verification_success")
    total_share_ui_shown = count_event("share_ui_shown")
    total_share_copy_link = count_event("share_copy_link")
    total_share_copy_post = count_event("share_copy_post")
    total_share_option_clicked = count_event("share_option_clicked")

    # Funnel/timing (event data only; no schema changes). Use published events as the
    # cohort anchor when a range is supplied.
    pub_q = db.query(AnalyticsEvent.project_id, AnalyticsEvent.created_at).filter(
        AnalyticsEvent.event_name == "project_published",
        AnalyticsEvent.project_id.isnot(None),
    )
    for f in filters:
        pub_q = pub_q.filter(f)
    published_rows = pub_q.all()
    published_project_ids = {pid for pid, _ in published_rows if pid is not None}
    first_published_at = {}
    for pid, created_at in published_rows:
        if pid is None:
            continue
        if pid not in first_published_at or (created_at and created_at < first_published_at[pid]):
            first_published_at[pid] = created_at

    share_names = ("share_ui_shown", "share_copy_link", "share_copy_post", "share_option_clicked")
    shared_project_ids = set()
    first_feedback_project_ids = set()
    first_feedback_at = {}
    if published_project_ids:
        share_q = db.query(AnalyticsEvent.project_id).filter(
            AnalyticsEvent.event_name.in_(share_names),
            AnalyticsEvent.project_id.in_(published_project_ids),
        )
        for f in filters:
            share_q = share_q.filter(f)
        shared_project_ids = {pid for (pid,) in share_q.all() if pid is not None}

        ff_q = db.query(AnalyticsEvent.project_id, AnalyticsEvent.created_at).filter(
            AnalyticsEvent.event_name == "first_feedback_received",
            AnalyticsEvent.project_id.in_(published_project_ids),
        )
        for f in filters:
            ff_q = ff_q.filter(f)
        for pid, created_at in ff_q.all():
            if pid is None:
                continue
            first_feedback_project_ids.add(pid)
            if pid not in first_feedback_at or (created_at and created_at < first_feedback_at[pid]):
                first_feedback_at[pid] = created_at

    deltas_seconds = []
    for pid, pub_at in first_published_at.items():
        ff_at = first_feedback_at.get(pid)
        if pub_at is None or ff_at is None:
            continue
        delta = (ff_at - pub_at).total_seconds()
        if delta >= 0:
            deltas_seconds.append(delta)
    deltas_seconds.sort()
    avg_seconds_to_first_feedback = round(sum(deltas_seconds) / len(deltas_seconds), 1) if deltas_seconds else None
    if deltas_seconds:
        mid = len(deltas_seconds) // 2
        if len(deltas_seconds) % 2 == 1:
            median_seconds_to_first_feedback = round(deltas_seconds[mid], 1)
        else:
            median_seconds_to_first_feedback = round((deltas_seconds[mid - 1] + deltas_seconds[mid]) / 2, 1)
    else:
        median_seconds_to_first_feedback = None

    q_uv = db.query(func.count(func.distinct(AnalyticsEvent.visitor_id)))
    for f in filters:
        q_uv = q_uv.filter(f)
    unique_visitors = q_uv.scalar() or 0

    homepage_to_project = round((total_project_views / total_page_views) * 100, 1) if total_page_views > 0 else 0
    project_to_feedback = round((total_feedback_starts / total_project_views) * 100, 1) if total_project_views > 0 else 0
    feedback_to_submit = round((total_feedback_submits / total_feedback_starts) * 100, 1) if total_feedback_starts > 0 else 0
    feedback_to_project = round((total_project_submits / total_feedback_submits) * 100, 1) if total_feedback_submits > 0 else 0
    attempts_to_submit = round((total_feedback_submits / total_feedback_submit_attempts) * 100, 1) if total_feedback_submit_attempts > 0 else 0
    errors_to_attempts = round((total_feedback_submit_errors / total_feedback_submit_attempts) * 100, 1) if total_feedback_submit_attempts > 0 else 0
    attempts_per_start = round((total_feedback_submit_attempts / total_feedback_starts) * 100, 1) if total_feedback_starts > 0 else 0
    auth_selections_total = total_auth_method_github + total_auth_method_email
    github_share = round((total_auth_method_github / auth_selections_total) * 100, 1) if auth_selections_total > 0 else 0
    email_share = round((total_auth_method_email / auth_selections_total) * 100, 1) if auth_selections_total > 0 else 0
    email_success_rate = round((total_email_verification_success / total_email_verification_sent) * 100, 1) if total_email_verification_sent > 0 else 0

    def pct(numerator: int, denominator: int):
        return round((numerator / denominator) * 100, 1) if denominator > 0 else 0

    # The legacy error event still includes intentional 429 throttling so its
    # historical counts stay comparable. New reason events let the dashboard
    # separate throttling from defects without redefining that legacy metric.
    feedback_reason_errors = (
        total_feedback_validation_failed
        + total_feedback_rate_limited
        + total_feedback_forbidden
        + total_feedback_project_missing
        + total_feedback_server_error
        + total_feedback_network_error
    )
    feedback_application_defects = (
        total_feedback_validation_failed
        + total_feedback_forbidden
        + total_feedback_project_missing
        + total_feedback_server_error
        + total_feedback_network_error
    )
    project_create_recorded_failures = (
        total_project_create_validation_failed
        + total_project_create_rate_limited
        + total_project_create_unauthorized
        + total_project_create_forbidden
        + total_project_create_server_error
        + total_project_create_network_error
    )
    # For a new time range, reason errors and legacy errors describe the same
    # failures, so max() reconciles both without double counting. Historical
    # periods have only the legacy event, which keeps them reconcilable too.
    feedback_recorded_outcomes = (
        total_feedback_submits
        + total_feedback_already_responded
        + total_feedback_unauthorized
        + max(total_feedback_submit_errors, feedback_reason_errors)
    )

    return {
        "range": {
            "start": start_dt.isoformat() if start_dt else None,
            "end": end_dt.isoformat() if end_dt else None,
        },
        "totals": {
            "page_views": total_page_views,
            "discover_views": total_discover_views,
            "project_views": total_project_views,
            "feedback_form_viewed": total_feedback_form_viewed,
            "feedback_starts": total_feedback_starts,
            "feedback_submits": total_feedback_submits,
            "project_submits": total_project_submits,
            "project_create_attempts": total_project_create_attempts,
            "project_published": total_project_published,
            "project_create_validation_failed": total_project_create_validation_failed,
            "project_create_rate_limited": total_project_create_rate_limited,
            "project_create_unauthorized": total_project_create_unauthorized,
            "project_create_forbidden": total_project_create_forbidden,
            "project_create_server_error": total_project_create_server_error,
            "project_create_network_error": total_project_create_network_error,
            "project_create_recorded_failures": project_create_recorded_failures,
            "first_feedback_received": total_first_feedback_received,
            "maker_feedback_viewed": total_maker_feedback_viewed,
            "maker_returned_to_feedback": total_maker_returned_to_feedback,
            "maker_results_page_viewed": total_maker_results_page_viewed,
            "maker_my_projects_viewed": total_maker_my_projects_viewed,
            "feedback_notification_queued": total_feedback_notification_queued,
            "feedback_notification_sent": total_feedback_notification_sent,
            "feedback_notification_failed": total_feedback_notification_failed,
            "unique_visitors": unique_visitors,
            "login_prompts_shown": total_login_prompts,
            "login_started": total_login_starts,
            "login_success": total_login_successes,
            "feedback_resumes": total_feedback_resumes,
            "feedback_submit_attempts": total_feedback_submit_attempts,
            "feedback_submit_errors": total_feedback_submit_errors,
            "feedback_already_responded": total_feedback_already_responded,
            "feedback_submit_validation_failed": total_feedback_validation_failed,
            "feedback_submit_rate_limited": total_feedback_rate_limited,
            "feedback_submit_unauthorized": total_feedback_unauthorized,
            "feedback_submit_forbidden": total_feedback_forbidden,
            "feedback_submit_project_missing": total_feedback_project_missing,
            "feedback_submit_server_error": total_feedback_server_error,
            "feedback_submit_network_error": total_feedback_network_error,
            "feedback_recorded_outcomes": feedback_recorded_outcomes,
            "feedback_unaccounted_attempts": max(
                total_feedback_submit_attempts - feedback_recorded_outcomes, 0
            ),
            "feedback_application_defects": feedback_application_defects,
            "auth_method_selected_github": total_auth_method_github,
            "auth_method_selected_email": total_auth_method_email,
            "email_verification_sent": total_email_verification_sent,
            "email_verification_success": total_email_verification_success,
            "login_succeeded": count_event("login_succeeded"),
            "account_created": count_event("account_created"),
            "email_link_opened": count_event("email_link_opened"),
            "email_link_expired": count_event("email_link_expired"),
            "email_link_invalid": count_event("email_link_invalid"),
            "email_link_failed": count_event("email_link_failed"),
            "share_ui_shown": total_share_ui_shown,
            "share_copy_link": total_share_copy_link,
            "share_copy_post": total_share_copy_post,
            "share_option_clicked": total_share_option_clicked,
            "published_projects": len(published_project_ids),
            "published_projects_with_any_share": len(shared_project_ids),
            "published_projects_with_first_feedback": len(first_feedback_project_ids),
            "avg_seconds_to_first_feedback": avg_seconds_to_first_feedback,
            "median_seconds_to_first_feedback": median_seconds_to_first_feedback,
        },
        "event_ratios": {
            "project_views_per_page_view": f"{homepage_to_project}%",
            "feedback_starts_per_project_view": f"{project_to_feedback}%",
            "feedback_submits_per_feedback_start": f"{feedback_to_submit}%",
            "project_submits_per_feedback_submit": f"{feedback_to_project}%",
            # Event ratios (count-to-count), NOT unique-user conversion rates.
            "feedback_submit_attempts_per_feedback_start": f"{attempts_per_start}%",
            "feedback_submits_per_feedback_submit_attempt": f"{attempts_to_submit}%",
            "feedback_submit_errors_per_feedback_submit_attempt": f"{errors_to_attempts}%",
            "feedback_already_responded_per_feedback_submit_attempt": f"{pct(total_feedback_already_responded, total_feedback_submit_attempts)}%",
            "feedback_attempts_with_recorded_outcome_per_feedback_submit_attempt": f"{pct(min(feedback_recorded_outcomes, total_feedback_submit_attempts), total_feedback_submit_attempts)}%",
            "feedback_rate_limited_per_feedback_submit_attempt": f"{pct(total_feedback_rate_limited, total_feedback_submit_attempts)}%",
            "feedback_validation_failed_per_feedback_submit_attempt": f"{pct(total_feedback_validation_failed, total_feedback_submit_attempts)}%",
            "feedback_unauthorized_per_feedback_submit_attempt": f"{pct(total_feedback_unauthorized, total_feedback_submit_attempts)}%",
            "feedback_forbidden_per_feedback_submit_attempt": f"{pct(total_feedback_forbidden, total_feedback_submit_attempts)}%",
            "feedback_project_missing_per_feedback_submit_attempt": f"{pct(total_feedback_project_missing, total_feedback_submit_attempts)}%",
            "feedback_server_error_per_feedback_submit_attempt": f"{pct(total_feedback_server_error, total_feedback_submit_attempts)}%",
            "feedback_network_error_per_feedback_submit_attempt": f"{pct(total_feedback_network_error, total_feedback_submit_attempts)}%",
            "feedback_application_defects_per_feedback_submit_attempt": f"{pct(feedback_application_defects, total_feedback_submit_attempts)}%",
            "feedback_rate_limited_per_feedback_submit_error": f"{pct(total_feedback_rate_limited, total_feedback_submit_errors)}%",
            "github_auth_method_share": f"{github_share}%",
            "email_auth_method_share": f"{email_share}%",
            "email_verification_success_per_email_verification_sent": f"{email_success_rate}%",
            "login_success_legacy_per_login_started": f"{pct(total_login_successes, total_login_starts)}%",
            "login_succeeded_per_login_started": f"{pct(count_event('login_succeeded'), total_login_starts)}%",
            "account_created_per_login_succeeded": f"{pct(count_event('account_created'), count_event('login_succeeded'))}%",
            "email_link_opened_per_email_verification_sent": f"{pct(count_event('email_link_opened'), total_email_verification_sent)}%",
            "email_link_expired_per_email_verification_sent": f"{pct(count_event('email_link_expired'), total_email_verification_sent)}%",
            "email_link_invalid_per_email_verification_sent": f"{pct(count_event('email_link_invalid'), total_email_verification_sent)}%",
            "email_link_failed_per_email_verification_sent": f"{pct(count_event('email_link_failed'), total_email_verification_sent)}%",
            "project_published_per_project_create_attempt": f"{pct(total_project_published, total_project_create_attempts)}%",
            "project_create_failures_per_project_create_attempt": f"{pct(project_create_recorded_failures, total_project_create_attempts)}%",
            "project_create_validation_failed_per_project_create_attempt": f"{pct(total_project_create_validation_failed, total_project_create_attempts)}%",
            "project_create_rate_limited_per_project_create_attempt": f"{pct(total_project_create_rate_limited, total_project_create_attempts)}%",
            "project_create_unauthorized_per_project_create_attempt": f"{pct(total_project_create_unauthorized, total_project_create_attempts)}%",
            "project_create_forbidden_per_project_create_attempt": f"{pct(total_project_create_forbidden, total_project_create_attempts)}%",
            "project_create_server_error_per_project_create_attempt": f"{pct(total_project_create_server_error, total_project_create_attempts)}%",
            "project_create_network_error_per_project_create_attempt": f"{pct(total_project_create_network_error, total_project_create_attempts)}%",
            "first_feedback_received_per_project_published": f"{pct(total_first_feedback_received, total_project_published)}%",
            "maker_feedback_viewed_per_first_feedback_received": f"{pct(total_maker_feedback_viewed, total_first_feedback_received)}%",
            "maker_returned_to_feedback_per_maker_feedback_viewed": f"{pct(total_maker_returned_to_feedback, total_maker_feedback_viewed)}%",
            "feedback_notification_sent_per_feedback_notification_queued": f"{pct(total_feedback_notification_sent, total_feedback_notification_queued)}%",
            "feedback_notification_failed_per_feedback_notification_queued": f"{pct(total_feedback_notification_failed, total_feedback_notification_queued)}%",
            "maker_results_page_viewed_per_project_published": f"{pct(total_maker_results_page_viewed, total_project_published)}%",
            "maker_my_projects_viewed_per_project_published": f"{pct(total_maker_my_projects_viewed, total_project_published)}%",
            "published_projects_with_any_share_per_project_published": f"{pct(len(shared_project_ids), len(published_project_ids))}%",
            "published_projects_with_first_feedback_per_project_published": f"{pct(len(first_feedback_project_ids), len(published_project_ids))}%",
        },
        "labels": {
            "event_ratios": "Event counts divided by event counts. These are not unique-user conversion rates.",
            "login_success": "Legacy client-side resume event. It does not fire on ordinary sign-ins and is not authoritative.",
            "login_succeeded": "Authoritative server-side login success, recorded for every GitHub and email sign-in.",
            "account_created": "Authoritative server-side event for a newly created account, separate from login success.",
            "feedback_submit_error": "Legacy error event. It still includes intentional 429 throttling so historical counts stay comparable.",
            "feedback_submit_rate_limited": "Intentional HTTP 429 throttling, not an application defect.",
            "feedback_recorded_outcomes": "Submits plus already-responded, unauthorized, and error outcomes. For a new range, reason errors and legacy errors describe the same failures, so the larger count is used instead of summing both.",
            "feedback_application_defects": "Validation, forbidden, missing-project, server, and network failures. Excludes intentional rate limiting and the defensive 401 gate.",
            "project_submit": "Legacy client-side project submission success event. Kept for historical continuity; project_published is the authoritative server-side publication event.",
            "project_published": "Authoritative server-side event emitted only after a project and its first question are committed successfully.",
            "first_feedback_received": "Server-side event emitted when a project receives its first stored feedback response.",
            "maker_feedback_viewed": "Recorded when a maker loads feedback and unread feedback is marked as read for the first time in that state.",
            "maker_returned_to_feedback": "Recorded when a maker returns and new unread feedback is marked as read after a prior read.",
            "project_create_recorded_failures": "Sum of project creation reason-specific failure events recorded by the client.",
            "maker_results_page_viewed": "Owner-only event recorded when an authenticated project owner loads the results page. Independent of mark-read transitions.",
            "maker_my_projects_viewed": "Owner-only event recorded when an authenticated maker loads My Projects successfully.",
            "published_projects_with_any_share": "Distinct published projects in range with at least one share UI/copy/click event.",
            "avg_seconds_to_first_feedback": "Average seconds from project_published to first_feedback_received for published projects in range with both events (null when unavailable).",
            "median_seconds_to_first_feedback": "Median seconds from project_published to first_feedback_received for published projects in range with both events (null when unavailable).",
        },
    }
