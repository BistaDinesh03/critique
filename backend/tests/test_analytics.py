import hashlib
from http.cookies import SimpleCookie

import pytest
from app.analytics import VISITOR_COOKIE_MAX_AGE, VISITOR_COOKIE_NAME
from app.config import settings
from app.database import SessionLocal
from app.main import app
from app.models import AnalyticsEvent, Project, User
from app.rate_limit import reset_rate_limits
from fastapi.testclient import TestClient


def cleanup_database():
    db = SessionLocal()
    try:
        # Delete in dependency order so foreign keys can be enforced.
        from app.models import AnalyticsEvent, ProjectView, Question, Response
        db.query(AnalyticsEvent).delete()
        db.query(ProjectView).delete()
        db.query(Response).delete()
        db.query(Question).delete()
        db.query(Project).delete()
        db.query(User).delete()
        db.commit()
    finally:
        db.close()


def test_page_view_tracked():
    reset_rate_limits()
    cleanup_database()

    client = TestClient(app)
    response = client.post("/api/analytics/track?event_name=page_view")

    assert response.status_code == 200
    assert response.json()["ok"] == True

    # Verify event was created
    db = SessionLocal()
    count = db.query(AnalyticsEvent).filter(AnalyticsEvent.event_name == "page_view").count()
    db.close()
    assert count == 1

    cleanup_database()


def test_feedback_submit_tracked():
    reset_rate_limits()
    cleanup_database()

    client = TestClient(app)
    response = client.post("/api/analytics/track?event_name=feedback_submit")

    assert response.status_code == 200
    db = SessionLocal()
    count = db.query(AnalyticsEvent).filter(AnalyticsEvent.event_name == "feedback_submit").count()
    db.close()
    assert count == 1

    cleanup_database()


def test_dashboard_requires_auth():
    reset_rate_limits()
    cleanup_database()

    client = TestClient(app)
    response = client.get("/api/analytics/dashboard")
    assert response.status_code in (401, 403)

    cleanup_database()


def test_dashboard_event_ratios_naming():
    from app.auth import get_current_user

    reset_rate_limits()
    cleanup_database()

    db = SessionLocal()
    owner = User(github_id=999999999, username="BistaDinesh03")
    db.add(owner)
    db.commit()
    db.refresh(owner)
    owner_id = owner.id
    db.close()

    db2 = SessionLocal()
    owner = db2.query(User).filter(User.id == owner_id).first()

    def mock_get_current_user():
        return owner

    app.dependency_overrides[get_current_user] = mock_get_current_user
    try:
        client = TestClient(app)
        response = client.get("/api/analytics/dashboard")
        assert response.status_code == 200

        data = response.json()
        assert "event_ratios" in data
        assert "conversion" not in data

        ratios = data["event_ratios"]
        expected_fields = {
            "project_views_per_page_view",
            "feedback_starts_per_project_view",
            "feedback_submits_per_feedback_start",
            "project_submits_per_feedback_submit",
            "feedback_submit_attempts_per_feedback_start",
            "feedback_submits_per_feedback_submit_attempt",
            "feedback_submit_errors_per_feedback_submit_attempt",
            "feedback_already_responded_per_feedback_submit_attempt",
            "feedback_attempts_with_recorded_outcome_per_feedback_submit_attempt",
            "feedback_rate_limited_per_feedback_submit_attempt",
            "feedback_validation_failed_per_feedback_submit_attempt",
            "feedback_unauthorized_per_feedback_submit_attempt",
            "feedback_forbidden_per_feedback_submit_attempt",
            "feedback_project_missing_per_feedback_submit_attempt",
            "feedback_server_error_per_feedback_submit_attempt",
            "feedback_network_error_per_feedback_submit_attempt",
            "feedback_application_defects_per_feedback_submit_attempt",
            "feedback_rate_limited_per_feedback_submit_error",
            "github_auth_method_share",
            "email_auth_method_share",
            "email_verification_success_per_email_verification_sent",
            "login_success_legacy_per_login_started",
            "login_succeeded_per_login_started",
            "account_created_per_login_succeeded",
            "email_link_opened_per_email_verification_sent",
            "email_link_expired_per_email_verification_sent",
            "email_link_invalid_per_email_verification_sent",
            "email_link_failed_per_email_verification_sent",
            "project_published_per_project_create_attempt",
            "project_create_failures_per_project_create_attempt",
            "project_create_validation_failed_per_project_create_attempt",
            "project_create_rate_limited_per_project_create_attempt",
            "project_create_unauthorized_per_project_create_attempt",
            "project_create_forbidden_per_project_create_attempt",
            "project_create_server_error_per_project_create_attempt",
            "project_create_network_error_per_project_create_attempt",
            "first_feedback_received_per_project_published",
            "maker_feedback_viewed_per_first_feedback_received",
            "maker_returned_to_feedback_per_maker_feedback_viewed",
            "feedback_notification_sent_per_feedback_notification_queued",
            "feedback_notification_failed_per_feedback_notification_queued",
            "published_projects_with_any_share_per_project_published",
            "published_projects_with_first_feedback_per_project_published",
            "discover_search_zero_results_per_discover_search_completed",
        }
        assert set(ratios.keys()) == expected_fields
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        db2.close()
        cleanup_database()


@pytest.mark.parametrize("secure", [False, True])
def test_visitor_cookie_flags_and_tracking(monkeypatch, secure):
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", secure)
    cleanup_database()
    try:
        with TestClient(app, base_url="https://testserver") as client:
            first = client.post("/api/analytics/track?event_name=page_view")
            assert first.status_code == 200
            assert first.json()["ok"] is True
            cookie = SimpleCookie()
            cookie.load(first.headers["set-cookie"])
            visitor = cookie[VISITOR_COOKIE_NAME]
            assert bool(visitor["secure"]) is secure
            assert visitor["httponly"]
            assert visitor["samesite"] == "lax"
            assert visitor["max-age"] == str(VISITOR_COOKIE_MAX_AGE)
            assert visitor["path"] == "/"

            second = client.post("/api/analytics/track?event_name=discover_view")
            assert second.status_code == 200
            assert second.json()["ok"] is True
            assert second.cookies[VISITOR_COOKIE_NAME] == visitor.value

            db = SessionLocal()
            try:
                events = db.query(AnalyticsEvent).all()
                assert len(events) == 2
                assert {event.visitor_id for event in events} == {visitor.value}
            finally:
                db.close()
    finally:
        cleanup_database()


@pytest.mark.parametrize("bad_cookie", ["a" * 200, "../../etc/passwd", "<script>alert(1)</script>", "not-valid-hex!"])
def test_malformed_or_oversized_visitor_cookie_is_discarded(bad_cookie):
    """Oversized or malformed critique_visitor cookie is rejected and replaced with a valid 32-hex id."""
    cleanup_database()
    try:
        with TestClient(app, base_url="https://testserver") as client:
            client.cookies.set(VISITOR_COOKIE_NAME, bad_cookie)
            res = client.post("/api/analytics/track?event_name=page_view")
            assert res.status_code == 200
            assert res.json()["ok"] is True

            cookie = SimpleCookie()
            cookie.load(res.headers["set-cookie"])
            visitor = cookie[VISITOR_COOKIE_NAME].value
            assert visitor != bad_cookie
            assert len(visitor) == 32
            assert all(c in "0123456789abcdef" for c in visitor)

            db = SessionLocal()
            try:
                events = db.query(AnalyticsEvent).all()
                assert len(events) == 1
                assert events[0].visitor_id == visitor
            finally:
                db.close()
    finally:
        cleanup_database()


# --- Dashboard response contract (#44) -------------------------------------
#
# The dashboard is consumed by the owner and by the point-in-time snapshots in
# docs/. A refactor that drops or renames a key must fail a test rather than
# silently corrupt those reports. These two tests pin the entire response shape
# and the zero-denominator behaviour of every ratio.

DASHBOARD_TOTALS_KEYS = {
    "page_views",
    "discover_views",
    "project_views",
    "feedback_form_viewed",
    "feedback_starts",
    "feedback_submits",
    "project_submits",
    "project_create_attempts",
    "project_published",
    "project_create_validation_failed",
    "project_create_rate_limited",
    "project_create_unauthorized",
    "project_create_forbidden",
    "project_create_server_error",
    "project_create_network_error",
    "project_create_recorded_failures",
    "first_feedback_received",
    "maker_feedback_viewed",
    "maker_returned_to_feedback",
    "feedback_notification_queued",
    "feedback_notification_sent",
    "feedback_notification_failed",
    "distinct_visitor_ids",
    "login_prompts_shown",
    "login_started",
    "login_success",
    "feedback_resumes",
    "feedback_submit_attempts",
    "feedback_submit_errors",
    "feedback_already_responded",
    "feedback_submit_validation_failed",
    "feedback_submit_rate_limited",
    "feedback_submit_unauthorized",
    "feedback_submit_forbidden",
    "feedback_submit_project_missing",
    "feedback_submit_server_error",
    "feedback_submit_network_error",
    "feedback_recorded_outcomes",
    "feedback_unaccounted_attempts",
    "feedback_application_defects",
    "auth_method_selected_github",
    "auth_method_selected_email",
    "email_verification_sent",
    "email_verification_success",
    "login_succeeded",
    "account_created",
    "email_link_opened",
    "email_link_expired",
    "email_link_invalid",
    "email_link_failed",
    "share_ui_shown",
    "share_copy_link",
    "share_copy_post",
    "share_option_clicked",
    "maker_results_page_viewed",
    "maker_my_projects_viewed",
    "discover_search_completed",
    "discover_search_zero_results",
    "published_projects",
    "published_projects_with_any_share",
    "published_projects_with_first_feedback",
    "avg_seconds_to_first_feedback",
    "median_seconds_to_first_feedback",
}

DASHBOARD_RATIO_KEYS = {
    "project_views_per_page_view",
    "feedback_starts_per_project_view",
    "feedback_submits_per_feedback_start",
    "project_submits_per_feedback_submit",
    "feedback_submit_attempts_per_feedback_start",
    "feedback_submits_per_feedback_submit_attempt",
    "feedback_submit_errors_per_feedback_submit_attempt",
    "feedback_already_responded_per_feedback_submit_attempt",
    "feedback_attempts_with_recorded_outcome_per_feedback_submit_attempt",
    "feedback_rate_limited_per_feedback_submit_attempt",
    "feedback_validation_failed_per_feedback_submit_attempt",
    "feedback_unauthorized_per_feedback_submit_attempt",
    "feedback_forbidden_per_feedback_submit_attempt",
    "feedback_project_missing_per_feedback_submit_attempt",
    "feedback_server_error_per_feedback_submit_attempt",
    "feedback_network_error_per_feedback_submit_attempt",
    "feedback_application_defects_per_feedback_submit_attempt",
    "feedback_rate_limited_per_feedback_submit_error",
    "github_auth_method_share",
    "email_auth_method_share",
    "email_verification_success_per_email_verification_sent",
    "login_success_legacy_per_login_started",
    "login_succeeded_per_login_started",
    "account_created_per_login_succeeded",
    "email_link_opened_per_email_verification_sent",
    "email_link_expired_per_email_verification_sent",
    "email_link_invalid_per_email_verification_sent",
    "email_link_failed_per_email_verification_sent",
    "project_published_per_project_create_attempt",
    "project_create_failures_per_project_create_attempt",
    "project_create_validation_failed_per_project_create_attempt",
    "project_create_rate_limited_per_project_create_attempt",
    "project_create_unauthorized_per_project_create_attempt",
    "project_create_forbidden_per_project_create_attempt",
    "project_create_server_error_per_project_create_attempt",
    "project_create_network_error_per_project_create_attempt",
    "first_feedback_received_per_project_published",
    "maker_feedback_viewed_per_first_feedback_received",
    "maker_returned_to_feedback_per_maker_feedback_viewed",
    "feedback_notification_sent_per_feedback_notification_queued",
    "feedback_notification_failed_per_feedback_notification_queued",
    "published_projects_with_any_share_per_project_published",
    "published_projects_with_first_feedback_per_project_published",
    "discover_search_zero_results_per_discover_search_completed",
}


def _dashboard_client():
    """A TestClient whose current user is the owner, so the dashboard is 200."""
    from app.auth import get_current_user

    db = SessionLocal()
    owner = User(github_id=999999001, username="BistaDinesh03")
    db.add(owner)
    db.commit()
    db.refresh(owner)
    db.close()

    db = SessionLocal()
    owner = db.query(User).filter(User.github_id == 999999001).first()

    app.dependency_overrides[get_current_user] = lambda: owner
    return TestClient(app), db, get_current_user


def test_dashboard_response_contract_with_zero_denominators():
    """Every key is pinned, and every ratio is safe when its denominator is 0."""
    reset_rate_limits()
    cleanup_database()

    client, db, override = _dashboard_client()
    try:
        response = client.get("/api/analytics/dashboard")
        assert response.status_code == 200

        data = response.json()

        # The complete top-level contract. A key added, removed or renamed in
        # either branch fails here.
        assert set(data.keys()) == {"totals", "event_ratios", "range", "labels", "maker_return_cohort"}
        assert data["range"] == {
            "start": None,
            "end": None,
            "label": "All time",
            "is_all_time": True,
            "timezone": "UTC",
        }
        assert set(data["totals"].keys()) == DASHBOARD_TOTALS_KEYS
        assert set(data["event_ratios"].keys()) == DASHBOARD_RATIO_KEYS
        assert "not unique-user conversion rates" in data["labels"]["event_ratios"]

        # With no events every denominator is zero. No ZeroDivisionError, and
        # every ratio is unavailable (None) rather than a misleading "0%".
        nullable_totals = {"avg_seconds_to_first_feedback", "median_seconds_to_first_feedback"}
        assert all(value is None for k, value in data["totals"].items() if k in nullable_totals)
        assert all(value == 0 for k, value in data["totals"].items() if k not in nullable_totals)
        assert all(value is None for value in data["event_ratios"].values())
    finally:
        app.dependency_overrides.pop(override, None)
        db.close()
        cleanup_database()


def test_dashboard_ratios_from_a_controlled_fixture():
    """Ratios and totals are exact for a hand-built, non-zero event set."""
    reset_rate_limits()
    cleanup_database()

    counts = {
        "page_view": 10,
        "discover_view": 7,
        "project_view": 5,
        "feedback_form_viewed": 3,
        "feedback_start": 2,
        "feedback_submit": 1,
        "project_submit": 2,
        "login_prompt_shown": 5,
        "login_started": 4,
        "login_success": 3,
        "feedback_resume": 1,
        "feedback_submit_attempt": 3,
        "feedback_submit_error": 1,
        "feedback_already_responded": 1,
        "feedback_submit_validation_failed": 0,
        "feedback_submit_rate_limited": 1,
        "feedback_submit_unauthorized": 0,
        "feedback_submit_forbidden": 0,
        "feedback_submit_project_missing": 0,
        "feedback_submit_server_error": 0,
        "feedback_submit_network_error": 0,
        "auth_method_selected_github": 3,
        "auth_method_selected_email": 1,
        "email_verification_sent": 4,
        "email_verification_success": 3,
        "login_succeeded": 3,
        "account_created": 1,
        "email_link_opened": 3,
        "email_link_expired": 1,
        "email_link_invalid": 0,
        "email_link_failed": 0,
        "share_ui_shown": 6,
        "share_copy_link": 2,
        "share_copy_post": 1,
        "share_option_clicked": 3,
    }

    db = SessionLocal()
    try:
        # Two extra visitors on page_view, so distinct_visitor_ids is exactly 3.
        for index in range(counts["page_view"]):
            visitor = "v1" if index < counts["page_view"] - 2 else "v%d" % (index - counts["page_view"] + 4)
            db.add(AnalyticsEvent(event_name="page_view", visitor_id=visitor))
        for event_name, count in counts.items():
            if event_name == "page_view":
                continue
            for _ in range(count):
                db.add(AnalyticsEvent(event_name=event_name, visitor_id="v1"))
        db.commit()
    finally:
        db.close()

    client, db, override = _dashboard_client()
    try:
        response = client.get("/api/analytics/dashboard")
        assert response.status_code == 200
        data = response.json()

        expected_totals = {
            "page_views": 10,
            "discover_views": 7,
            "project_views": 5,
            "feedback_form_viewed": 3,
            "feedback_starts": 2,
            "feedback_submits": 1,
            "project_submits": 2,
            "distinct_visitor_ids": 3,
            "login_prompts_shown": 5,
            "login_started": 4,
            "login_success": 3,
            "feedback_resumes": 1,
            "feedback_submit_attempts": 3,
            "feedback_submit_errors": 1,
            "feedback_already_responded": 1,
            "feedback_submit_validation_failed": 0,
            "feedback_submit_rate_limited": 1,
            "feedback_submit_unauthorized": 0,
            "feedback_submit_forbidden": 0,
            "feedback_submit_project_missing": 0,
            "feedback_submit_server_error": 0,
            "feedback_submit_network_error": 0,
            "feedback_recorded_outcomes": 3,
            "feedback_unaccounted_attempts": 0,
            "feedback_application_defects": 0,
            "auth_method_selected_github": 3,
            "auth_method_selected_email": 1,
            "email_verification_sent": 4,
            "email_verification_success": 3,
            "login_succeeded": 3,
            "account_created": 1,
            "email_link_opened": 3,
            "email_link_expired": 1,
            "email_link_invalid": 0,
            "email_link_failed": 0,
            "project_create_attempts": 0,
            "project_published": 0,
            "project_create_validation_failed": 0,
            "project_create_rate_limited": 0,
            "project_create_unauthorized": 0,
            "project_create_forbidden": 0,
            "project_create_server_error": 0,
            "project_create_network_error": 0,
            "project_create_recorded_failures": 0,
            "first_feedback_received": 0,
            "maker_feedback_viewed": 0,
            "maker_returned_to_feedback": 0,
            "feedback_notification_queued": 0,
            "feedback_notification_sent": 0,
            "feedback_notification_failed": 0,
            "share_ui_shown": 6,
            "share_copy_link": 2,
            "share_copy_post": 1,
            "share_option_clicked": 3,
            "maker_results_page_viewed": 0,
            "maker_my_projects_viewed": 0,
            "discover_search_completed": 0,
            "discover_search_zero_results": 0,
            "published_projects": 0,
            "published_projects_with_any_share": 0,
            "published_projects_with_first_feedback": 0,
            "avg_seconds_to_first_feedback": None,
            "median_seconds_to_first_feedback": None,
        }
        assert set(expected_totals) == DASHBOARD_TOTALS_KEYS

        assert data["totals"] == expected_totals

        # Compatible event-count ratios still compute. Unavailable or empty
        # denominators are None rather than a misleading "0%" or >100%
        # funnel placeholder.
        assert data["event_ratios"] == {
            "project_views_per_page_view": None,
            "feedback_starts_per_project_view": "40.0%",
            "feedback_submits_per_feedback_start": "50.0%",
            "project_submits_per_feedback_submit": None,
            "feedback_submit_attempts_per_feedback_start": None,
            "feedback_submits_per_feedback_submit_attempt": None,
            "feedback_submit_errors_per_feedback_submit_attempt": "33.3%",
            "feedback_already_responded_per_feedback_submit_attempt": None,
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
            "github_auth_method_share": "75.0%",
            "email_auth_method_share": "25.0%",
            "email_verification_success_per_email_verification_sent": None,
            "login_success_legacy_per_login_started": None,
            "login_succeeded_per_login_started": None,
            "account_created_per_login_succeeded": "33.3%",
            "email_link_opened_per_email_verification_sent": None,
            "email_link_expired_per_email_verification_sent": None,
            "email_link_invalid_per_email_verification_sent": None,
            "email_link_failed_per_email_verification_sent": None,
            "project_published_per_project_create_attempt": None,
            "project_create_failures_per_project_create_attempt": None,
            "project_create_validation_failed_per_project_create_attempt": None,
            "project_create_rate_limited_per_project_create_attempt": None,
            "project_create_unauthorized_per_project_create_attempt": None,
            "project_create_forbidden_per_project_create_attempt": None,
            "project_create_server_error_per_project_create_attempt": None,
            "project_create_network_error_per_project_create_attempt": None,
            "first_feedback_received_per_project_published": None,
            "maker_feedback_viewed_per_first_feedback_received": None,
            "maker_returned_to_feedback_per_maker_feedback_viewed": None,
            "feedback_notification_sent_per_feedback_notification_queued": None,
            "feedback_notification_failed_per_feedback_notification_queued": None,
            "published_projects_with_any_share_per_project_published": None,
            "published_projects_with_first_feedback_per_project_published": None,
            "discover_search_zero_results_per_discover_search_completed": None,
        }
    finally:
        app.dependency_overrides.pop(override, None)
        db.close()
        cleanup_database()


def _stored(event_name):
    db = SessionLocal()
    try:
        return db.query(AnalyticsEvent).filter(AnalyticsEvent.event_name == event_name).count()
    finally:
        db.close()


def test_failed_write_is_a_503_logged_once_without_the_event(monkeypatch, caplog):
    """A write that failed was acknowledged with 200 {"ok": false} and lost (#272)."""
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)
    visitor = "ab" * 16
    client.cookies.set(VISITOR_COOKIE_NAME, visitor)

    def fail(self):
        raise OperationalError("INSERT INTO analytics_events", {"visitor_id": visitor}, Exception("database is locked"))

    with monkeypatch.context() as m, caplog.at_level("WARNING", logger="app.analytics"):
        m.setattr(Session, "commit", fail)
        response = client.post("/api/analytics/track?event_name=feedback_submit")
    assert (response.status_code, response.json()) == (503, {"ok": False})
    assert _stored("feedback_submit") == 0
    logged = [r for r in caplog.records if r.name == "app.analytics"]
    assert [r.getMessage() for r in logged] == ["Analytics event was not stored (OperationalError)"]
    assert visitor not in caplog.text and "feedback_submit" not in caplog.text

    # The same event once the database answers again is stored, exactly once.
    response = client.post("/api/analytics/track?event_name=feedback_submit")
    assert (response.status_code, response.json()) == (200, {"ok": True})
    assert _stored("feedback_submit") == 1
    cleanup_database()


def test_a_retried_event_key_is_stored_once():
    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)
    url = "/api/analytics/track?event_name=page_view&event_key=0f3c9b2e-7d41-4a8e-9c55-1b2a3c4d5e6f"
    for _ in range(2):
        response = client.post(url)
        assert (response.status_code, response.json()) == (200, {"ok": True})
    assert _stored("page_view") == 1
    # Another key is another event.
    assert client.post("/api/analytics/track?event_name=page_view&event_key=" + "a1" * 16).json() == {"ok": True}
    assert _stored("page_view") == 2
    # Only a digest of the key is stored, never the key the client sent.
    db = SessionLocal()
    try:
        stored = {row.event_key for row in db.query(AnalyticsEvent)}
    finally:
        db.close()
    assert stored == {hashlib.sha256(k.encode()).hexdigest() for k in ("0f3c9b2e-7d41-4a8e-9c55-1b2a3c4d5e6f", "a1" * 16)}
    cleanup_database()


@pytest.mark.parametrize(
    "key",
    ["short", "a" * 37, "has space", "semi;colon", "../../etc", "my-email-is-someone-at-example-com", "A1" * 16],
)
def test_a_malformed_event_key_is_rejected(key):
    reset_rate_limits()
    response = TestClient(app).post("/api/analytics/track", params={"event_name": "page_view", "event_key": key})
    assert (response.status_code, response.json()) == (400, {"detail": "Invalid event key"})
