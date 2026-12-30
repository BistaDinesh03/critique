from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.analytics import resolve_event_person_id
from app.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.models import AnalyticsEvent, AnalyticsIdentityLink, User

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

# Owner usernames allowed to view dashboard
OWNER_USERNAMES = settings.ANALYTICS_OWNER_USERNAMES


_SERVER_LIFECYCLE_EVENTS = {
    "first_feedback_received",
    "feedback_notification_queued",
    "feedback_notification_sent",
    "feedback_notification_failed",
}


def _compute_maker_return_cohort(
    db: Session,
    start_dt: Optional[datetime],
    end_dt: Optional[datetime],
) -> dict:
    """Compute 7-13 day maker return cohort for users publishing in range.

    Attribution prefers ``event.user_id`` and falls back to the lowest
    ``user_id`` identity link for a ``visitor_id``.
    """
    links = (
        db.query(AnalyticsIdentityLink.visitor_id, AnalyticsIdentityLink.user_id)
        .order_by(AnalyticsIdentityLink.user_id.asc())
        .all()
    )
    visitor_to_user = {}
    for v, u in links:
        visitor_to_user.setdefault(v, u)

    start_cmp = start_dt.replace(tzinfo=None) if start_dt else None
    end_cmp = end_dt.replace(tzinfo=None) if end_dt else None

    pub_query = db.query(
        AnalyticsEvent.user_id,
        AnalyticsEvent.visitor_id,
        AnalyticsEvent.created_at,
    ).filter(AnalyticsEvent.event_name == "project_published")
    if end_cmp:
        pub_query = pub_query.filter(AnalyticsEvent.created_at < end_cmp)
    pub_events = pub_query.order_by(AnalyticsEvent.created_at.asc()).all()

    first_publish_by_user = {}
    for uid_raw, vid, created_at in pub_events:
        uid = uid_raw if uid_raw is not None else visitor_to_user.get(vid)
        if uid is None:
            continue
        if uid not in first_publish_by_user or created_at < first_publish_by_user[uid]:
            first_publish_by_user[uid] = created_at

    cohort_users = {}
    for uid, pub_at in first_publish_by_user.items():
        if start_cmp and pub_at < start_cmp:
            continue
        if end_cmp and pub_at >= end_cmp:
            continue
        cohort_users[uid] = pub_at

    cohort_size = len(cohort_users)
    if cohort_size == 0:
        return {
            "cohort_size": 0,
            "returning_users": 0,
            "return_rate_pct": None,
            "is_mature": False,
        }

    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    earliest_pub = min(cohort_users.values())
    latest_pub = max(cohort_users.values())
    is_mature = now_naive >= latest_pub + timedelta(days=14)

    window_start = earliest_pub + timedelta(days=7)
    window_end = latest_pub + timedelta(days=14)
    all_events = (
        db.query(
            AnalyticsEvent.user_id,
            AnalyticsEvent.visitor_id,
            AnalyticsEvent.created_at,
        )
        .filter(
            ~AnalyticsEvent.event_name.in_(_SERVER_LIFECYCLE_EVENTS),
            AnalyticsEvent.created_at >= window_start,
            AnalyticsEvent.created_at < window_end,
        )
        .all()
    )
    returning_users = set()
    for uid_raw, vid, created_at in all_events:
        uid = uid_raw if uid_raw is not None else visitor_to_user.get(vid)
        if uid not in cohort_users:
            continue
        delta = created_at - cohort_users[uid]
        if timedelta(days=7) <= delta < timedelta(days=14):
            returning_users.add(uid)

    return {
        "cohort_size": cohort_size,
        "returning_users": len(returning_users),
        "return_rate_pct": _pct(len(returning_users), cohort_size) if is_mature else None,
        "is_mature": is_mature,
    }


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


def _range_metadata(start_dt: Optional[datetime], end_dt: Optional[datetime]) -> dict:
    """Describe the selected window without inferring an unstated period."""
    if start_dt is None and end_dt is None:
        return {
            "start": None,
            "end": None,
            "label": "All time",
            "is_all_time": True,
            "timezone": "UTC",
        }

    start_iso = start_dt.isoformat() if start_dt is not None else None
    end_iso = end_dt.isoformat() if end_dt is not None else None
    if start_dt is not None and end_dt is not None:
        label = f"{start_iso} to {end_iso} (UTC; start inclusive, end exclusive)"
    elif start_dt is not None:
        label = f"From {start_iso} (UTC) onward"
    else:
        label = f"Before {end_iso} (UTC)"
    return {
        "start": start_iso,
        "end": end_iso,
        "label": label,
        "is_all_time": False,
        "timezone": "UTC",
    }


def _pct(numerator: int, denominator: int) -> Optional[str]:
    """Return an event-count ratio, or None when the denominator is empty."""
    if denominator <= 0:
        return None
    return f"{round((numerator / denominator) * 100, 1)}%"


@router.get("/dashboard")
def get_analytics_dashboard(
    start: Optional[str] = Query(None, description="Start datetime in ISO 8601 (inclusive)"),
    end: Optional[str] = Query(None, description="End datetime in ISO 8601 (exclusive)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Owner-only analytics dashboard with optional date range filtering.

    All reads are aggregate SELECTs. No event row is created, changed, or
    deleted by this endpoint.
    """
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

    # One grouped count query for every event total, using the same range
    # filters throughout. Missing event names default to zero.
    counts_q = db.query(AnalyticsEvent.event_name, func.count(AnalyticsEvent.id))
    for f in filters:
        counts_q = counts_q.filter(f)
    event_counts = {name: total for name, total in counts_q.group_by(AnalyticsEvent.event_name).all()}

    def count_event(name: str) -> int:
        return event_counts.get(name, 0)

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
    total_discover_search_completed = count_event("discover_search_completed")
    total_discover_search_zero_results = count_event("discover_search_zero_results")
    total_login_succeeded = count_event("login_succeeded")
    total_account_created = count_event("account_created")
    total_email_link_opened = count_event("email_link_opened")
    total_email_link_expired = count_event("email_link_expired")
    total_email_link_invalid = count_event("email_link_invalid")
    total_email_link_failed = count_event("email_link_failed")

    # Project-level cohort metrics. Published projects and the paired
    # first-feedback events are both restricted to the same selected range.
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

    # Raw distinct visitor IDs, not verified people: client cookies can be
    # replaced and server-side events use one-off random system IDs.
    q_visitor_ids = db.query(func.count(func.distinct(AnalyticsEvent.visitor_id)))
    for f in filters:
        q_visitor_ids = q_visitor_ids.filter(f)
    distinct_visitor_ids = q_visitor_ids.scalar() or 0

    auth_selections_total = total_auth_method_github + total_auth_method_email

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
        "range": _range_metadata(start_dt, end_dt),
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
            "distinct_visitor_ids": distinct_visitor_ids,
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
            "login_succeeded": total_login_succeeded,
            "account_created": total_account_created,
            "email_link_opened": total_email_link_opened,
            "email_link_expired": total_email_link_expired,
            "email_link_invalid": total_email_link_invalid,
            "email_link_failed": total_email_link_failed,
            "share_ui_shown": total_share_ui_shown,
            "share_copy_link": total_share_copy_link,
            "share_copy_post": total_share_copy_post,
            "share_option_clicked": total_share_option_clicked,
            "discover_search_completed": total_discover_search_completed,
            "discover_search_zero_results": total_discover_search_zero_results,
            "published_projects": len(published_project_ids),
            "published_projects_with_any_share": len(shared_project_ids),
            "published_projects_with_first_feedback": len(first_feedback_project_ids),
            "avg_seconds_to_first_feedback": avg_seconds_to_first_feedback,
            "median_seconds_to_first_feedback": median_seconds_to_first_feedback,
        },
        # Each value is an event-count ratio for the same selected window or
        # null when the denominator is empty or the populations/instrumentation
        # are not comparable enough to present a percentage.
        "event_ratios": {
            # trackPageView emits page_view, discover_view, or project_view as
            # mutually exclusive page classes; this is not a share of all views.
            "project_views_per_page_view": None,
            "feedback_starts_per_project_view": _pct(total_feedback_starts, total_project_views),
            "feedback_submits_per_feedback_start": _pct(total_feedback_submits, total_feedback_starts),
            # Unrelated actions; not a project-creation/feedback funnel.
            "project_submits_per_feedback_submit": None,
            # Event ratios (count-to-count), NOT unique-user conversion rates.
            # feedback_submit_attempt began 2026-09-23, after feedback_start and
            # feedback_submit (2026-09-08); all-time or earlier ranges would
            # combine different instrumentation eras.
            "feedback_submit_attempts_per_feedback_start": None,
            "feedback_submits_per_feedback_submit_attempt": None,
            "feedback_submit_errors_per_feedback_submit_attempt": _pct(
                total_feedback_submit_errors, total_feedback_submit_attempts
            ),
            # Reason events postdate the attempt history; unavailable rather
            # than reporting uninstrumented periods as 0%.
            "feedback_already_responded_per_feedback_submit_attempt": None,
            # Outcome reconciliation totals are retained, but the numerator
            # mixes event eras (pre-attempt submits plus later reason events)
            # while the denominator is attempts; a rate is not comparable.
            "feedback_attempts_with_recorded_outcome_per_feedback_submit_attempt": None,
            "feedback_rate_limited_per_feedback_submit_attempt": None,
            "feedback_validation_failed_per_feedback_submit_attempt": None,
            "feedback_unauthorized_per_feedback_submit_attempt": None,
            "feedback_forbidden_per_feedback_submit_attempt": None,
            "feedback_project_missing_per_feedback_submit_attempt": None,
            "feedback_server_error_per_feedback_submit_attempt": None,
            "feedback_network_error_per_feedback_submit_attempt": None,
            "feedback_application_defects_per_feedback_submit_attempt": None,
            "feedback_rate_limited_per_feedback_submit_error": None,
            "github_auth_method_share": _pct(total_auth_method_github, auth_selections_total),
            "email_auth_method_share": _pct(total_auth_method_email, auth_selections_total),
            "email_verification_success_per_email_verification_sent": None,
            "login_success_legacy_per_login_started": None,
            "login_succeeded_per_login_started": None,
            "account_created_per_login_succeeded": _pct(total_account_created, total_login_succeeded),
            "email_link_opened_per_email_verification_sent": None,
            "email_link_expired_per_email_verification_sent": None,
            "email_link_invalid_per_email_verification_sent": None,
            "email_link_failed_per_email_verification_sent": None,
            "project_published_per_project_create_attempt": None,
            "project_create_failures_per_project_create_attempt": _pct(
                project_create_recorded_failures, total_project_create_attempts
            ),
            "project_create_validation_failed_per_project_create_attempt": _pct(
                total_project_create_validation_failed, total_project_create_attempts
            ),
            "project_create_rate_limited_per_project_create_attempt": _pct(
                total_project_create_rate_limited, total_project_create_attempts
            ),
            "project_create_unauthorized_per_project_create_attempt": _pct(
                total_project_create_unauthorized, total_project_create_attempts
            ),
            "project_create_forbidden_per_project_create_attempt": _pct(
                total_project_create_forbidden, total_project_create_attempts
            ),
            "project_create_server_error_per_project_create_attempt": _pct(
                total_project_create_server_error, total_project_create_attempts
            ),
            "project_create_network_error_per_project_create_attempt": _pct(
                total_project_create_network_error, total_project_create_attempts
            ),
            # Cohort-restricted: published in range and first feedback in range.
            "first_feedback_received_per_project_published": _pct(
                len(first_feedback_project_ids), len(published_project_ids)
            ),
            "maker_feedback_viewed_per_first_feedback_received": None,
            "maker_returned_to_feedback_per_maker_feedback_viewed": None,
            "feedback_notification_sent_per_feedback_notification_queued": None,
            "feedback_notification_failed_per_feedback_notification_queued": None,
            "published_projects_with_any_share_per_project_published": _pct(
                len(shared_project_ids), len(published_project_ids)
            ),
            "published_projects_with_first_feedback_per_project_published": _pct(
                len(first_feedback_project_ids), len(published_project_ids)
            ),
            "discover_search_zero_results_per_discover_search_completed": _pct(
                total_discover_search_zero_results,
                total_discover_search_completed,
            ),
        },
        "maker_return_cohort": _compute_maker_return_cohort(db, start_dt, end_dt),
        "labels": {
            "maker_return_cohort": (
                "Users whose first project_published falls in the selected range, "
                "and who have authenticated or linked-visitor activity 7 to 13 days "
                "after that publication (excluding server lifecycle events). "
                "return_rate_pct is null until the 14-day observation window is mature "
                "for all cohort members; anonymous/unlinked traffic is excluded."
            ),
            "event_ratios": (
                "Event counts divided by event counts within the selected range. "
                "These are not unique-user conversion rates. A null value means the "
                "ratio is unavailable because the denominator is zero or the "
                "underlying events are not comparable."
            ),
            "range": (
                "All time means no start or end filter was supplied. A selected range "
                "is interpreted in UTC, with start inclusive and end exclusive."
            ),
            "distinct_visitor_ids": (
                "Distinct raw visitor IDs recorded on events in the selected range. "
                "Includes server-generated random IDs and cookie resets; it is not a "
                "count of verified unique people."
            ),
            "login_success": "Legacy client-side resume event. It does not fire on ordinary sign-ins and is not authoritative.",
            "login_succeeded": "Authoritative server-side login success, recorded for every GitHub and email sign-in.",
            "account_created": "Authoritative server-side event for a newly created account, separate from login success.",
            "feedback_submit_error": "Legacy error event. It still includes intentional 429 throttling so historical counts stay comparable.",
            "feedback_submit_rate_limited": "Intentional HTTP 429 throttling, not an application defect.",
            "feedback_recorded_outcomes": "Submits plus already-responded, unauthorized, and error outcomes. For a new range, reason errors and legacy errors describe the same failures, so the larger count is used instead of summing both.",
            "feedback_application_defects": "Validation, forbidden, missing-project, server, and network failures. Excludes intentional rate limiting and the defensive 401 gate.",
            "project_submit": "Legacy client-side project submission success event. Kept as a raw count for historical continuity; it is never combined with project_published in a ratio because the instrumentation is not proven equivalent.",
            "project_published": "Authoritative server-side event emitted only after a project and its first question are committed successfully.",
            "first_feedback_received": "Server-side event emitted when a project receives its first stored feedback response.",
            "maker_feedback_viewed": "Recorded when a maker loads feedback and unread feedback is marked as read for the first time in that state.",
            "maker_returned_to_feedback": "Recorded when a maker returns and new unread feedback is marked as read after a prior read.",
            "project_create_recorded_failures": "Sum of project creation reason-specific failure events recorded by the client.",
            "maker_results_page_viewed": "Owner-only event recorded when an authenticated project owner loads the results page. Independent of mark-read transitions.",
            "maker_my_projects_viewed": "Owner-only event recorded when an authenticated maker loads My Projects successfully.",
            "discover_search_zero_results_per_discover_search_completed": "Event-count ratio of discover_search_zero_results to discover_search_completed in the selected range (null when denominator is zero; not a unique-person rate).",
            "published_projects_with_any_share": "Distinct published projects in range with at least one recorded share UI, copy, or click event. Seeing or opening share UI is not proof a share completed.",
            "avg_seconds_to_first_feedback": "Average seconds from project_published to first_feedback_received for published projects in range with both events (null when unavailable).",
            "median_seconds_to_first_feedback": "Median seconds from project_published to first_feedback_received for published projects in range with both events (null when unavailable).",
            "project_submits_per_feedback_submit": "Unavailable (null): project submissions and feedback submissions are unrelated actions, not a funnel. Legacy project_submit is not paired with authoritative project_published.",
            "project_views_per_page_view": "Unavailable (null): page_view, discover_view, and project_view are mutually exclusive page classes recorded by trackPageView; page_view is not a total of all views, so this is not a share.",
            "page_views": "Client-side page loads that are neither /discover nor a project page. Not a denominator for project views.",
            "feedback_submit_attempts_per_feedback_start": "Unavailable (null): feedback_submit_attempt began 2026-09-23, after feedback_start (2026-09-08); all-time or earlier ranges mix instrumentation eras.",
            "feedback_submits_per_feedback_submit_attempt": "Unavailable (null): feedback_submit began 2026-09-08, before feedback_submit_attempt (2026-09-23); all-time or earlier ranges mix instrumentation eras. Raw counts remain in totals.",
            "feedback_attempts_with_recorded_outcome_per_feedback_submit_attempt": "Unavailable (null): the recorded-outcomes numerator mixes pre-attempt submits and later reason events while the denominator is submit attempts; reconciliation totals remain in totals, but a rate is not comparable across eras.",
            "feedback_already_responded_per_feedback_submit_attempt": "Unavailable (null): the already-responded event was added after the submit-attempt history, so earlier periods would appear as zero.",
            "feedback_rate_limited_per_feedback_submit_attempt": "Unavailable (null): reason-specific feedback failure events were added after the submit-attempt history; raw counts remain in totals.",
            "feedback_validation_failed_per_feedback_submit_attempt": "Unavailable (null): reason-specific feedback failure events were added after the submit-attempt history; raw counts remain in totals.",
            "feedback_unauthorized_per_feedback_submit_attempt": "Unavailable (null): reason-specific feedback failure events were added after the submit-attempt history; raw counts remain in totals.",
            "feedback_forbidden_per_feedback_submit_attempt": "Unavailable (null): reason-specific feedback failure events were added after the submit-attempt history; raw counts remain in totals.",
            "feedback_project_missing_per_feedback_submit_attempt": "Unavailable (null): reason-specific feedback failure events were added after the submit-attempt history; raw counts remain in totals.",
            "feedback_server_error_per_feedback_submit_attempt": "Unavailable (null): reason-specific feedback failure events were added after the submit-attempt history; raw counts remain in totals.",
            "feedback_network_error_per_feedback_submit_attempt": "Unavailable (null): reason-specific feedback failure events were added after the submit-attempt history; raw counts remain in totals.",
            "feedback_application_defects_per_feedback_submit_attempt": "Unavailable (null): reason-specific feedback failure events were added after the submit-attempt history; raw counts remain in totals.",
            "feedback_rate_limited_per_feedback_submit_error": "Unavailable (null): pairs a newer reason event with the legacy error event, whose historical rows carry no reason.",
            "email_verification_success_per_email_verification_sent": "Unavailable (null): legacy client events cover different flows and do not measure verified email delivery.",
            "login_success_legacy_per_login_started": "Unavailable (null): legacy client login_success only fires on draft-resume paths, not every sign-in.",
            "login_succeeded_per_login_started": "Unavailable (null): combines authoritative server login_succeeded with legacy client login_started; the instrumentation is not comparable.",
            "account_created_per_login_succeeded": "Authoritative server account_created events divided by authoritative server login_succeeded events in the same range. Event counts, not unique users.",
            "email_link_opened_per_email_verification_sent": "Unavailable (null): combines authoritative server email-link events with legacy client email_verification_sent.",
            "email_link_expired_per_email_verification_sent": "Unavailable (null): combines authoritative server email-link events with legacy client email_verification_sent.",
            "email_link_invalid_per_email_verification_sent": "Unavailable (null): combines authoritative server email-link events with legacy client email_verification_sent.",
            "email_link_failed_per_email_verification_sent": "Unavailable (null): combines authoritative server email-link events with legacy client email_verification_sent.",
            "project_published_per_project_create_attempt": "Unavailable (null): combines authoritative server project_published with client-side project_create_attempt; client event loss and different instrumentation make a conversion rate unsupported. Legacy project_submit is not used as a substitute.",
            "first_feedback_received_per_project_published": "Published-in-range projects with a first_feedback_received event in range divided by published-in-range projects. Project-level event cohort, not unique users.",
            "maker_feedback_viewed_per_first_feedback_received": "Unavailable (null): maker_feedback_viewed is a mark-read transition that can repeat for later feedback, not one view per first feedback event.",
            "maker_returned_to_feedback_per_maker_feedback_viewed": "Unavailable (null): repeated mark-read transitions are not a viewer cohort and can exceed one return per first view.",
            "feedback_notification_queued": "Outbox notifications accepted for delivery (status pending), counted once when the outbox row is created. Queued is not sent.",
            "feedback_notification_sent": "Notifications the email provider accepted, counted once per notification at its terminal transition. Provider acceptance is not proof the recipient received or read the email; nothing here counts recipient-delivered mail.",
            "feedback_notification_failed": "Notifications whose delivery attempts were exhausted (dead-lettered), counted once per notification. Individual retryable attempt failures are recorded on the outbox attempt ledger, not here, so retries never inflate this count.",
            "feedback_notification_sent_per_feedback_notification_queued": "Unavailable (null): lifecycle events cannot be paired per notification and a queued notification may settle outside a filtered range.",
            "feedback_notification_failed_per_feedback_notification_queued": "Unavailable (null): lifecycle events cannot be paired per notification and a queued notification may settle outside a filtered range.",
            "published_projects_with_any_share_per_project_published": "Distinct published-in-range projects with any recorded share UI/action event in range divided by published-in-range projects. Not proof that a share completed.",
            "published_projects_with_first_feedback_per_project_published": "Distinct published-in-range projects with a first_feedback_received event in range divided by published-in-range projects. Event cohort, not unique people.",
        },
    }
