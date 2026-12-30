"""Phase 1 dashboard analytics honesty regressions.

These tests use deterministic, isolated events and owners. They pin the
corrections to date ranges, unavailable ratios, legacy/authoritative event
separation, visitor-ID wording, empty states, and read-only behavior.
"""

from datetime import datetime
from types import SimpleNamespace
import uuid

import pytest
from fastapi.testclient import TestClient

from app import routes_analytics_dashboard as dash
from app.auth import get_current_user
from app.database import SessionLocal
from app.main import app
from app.models import AnalyticsEvent, Project, User


@pytest.fixture
def dashboard():
    db = SessionLocal()
    username = f"p1_dash_{uuid.uuid4().hex[:10]}"
    owner = User(username=username, email=f"{username}@example.com")
    db.add(owner)
    db.commit()
    db.refresh(owner)
    owner_id = owner.id
    db.close()

    event_ids = []
    project_ids = []

    def add_event(
        event_name,
        created_at=None,
        visitor_id="a" * 32,
        project_id=None,
        user_id=None,
        event_key=None,
    ):
        session = SessionLocal()
        try:
            event = AnalyticsEvent(
                event_name=event_name,
                visitor_id=visitor_id,
                project_id=project_id,
                user_id=user_id,
                created_at=created_at or datetime(2031, 3, 1, 12, 0, 0),
                event_key=event_key,
            )
            session.add(event)
            session.commit()
            session.refresh(event)
            event_ids.append(event.id)
            return event.id
        finally:
            session.close()

    def add_project(title="Phase 1 project"):
        session = SessionLocal()
        try:
            project = Project(title=title, description="test", owner_id=owner_id)
            session.add(project)
            session.commit()
            session.refresh(project)
            project_ids.append(project.id)
            return project.id
        finally:
            session.close()

    original_owners = dash.OWNER_USERNAMES
    dash.OWNER_USERNAMES = {username}
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=owner_id, username=username
    )
    client = TestClient(app)
    try:
        yield SimpleNamespace(
            client=client,
            owner_id=owner_id,
            add_event=add_event,
            add_project=add_project,
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        dash.OWNER_USERNAMES = original_owners
        client.close()
        session = SessionLocal()
        try:
            if event_ids:
                session.query(AnalyticsEvent).filter(
                    AnalyticsEvent.id.in_(event_ids)
                ).delete(synchronize_session=False)
            if project_ids:
                session.query(Project).filter(
                    Project.id.in_(project_ids)
                ).delete(synchronize_session=False)
            session.query(User).filter(User.id == owner_id).delete(
                synchronize_session=False
            )
            session.commit()
        finally:
            session.close()


def test_null_range_is_all_time_and_not_weekly_or_monthly(dashboard):
    dashboard.add_event("page_view", datetime(2026, 9, 1, 12, 0, 0))
    dashboard.add_event("page_view", datetime(2031, 3, 1, 12, 0, 0))

    response = dashboard.client.get("/api/analytics/dashboard")
    assert response.status_code == 200
    data = response.json()
    assert data["range"] == {
        "start": None,
        "end": None,
        "label": "All time",
        "is_all_time": True,
        "timezone": "UTC",
    }
    assert data["totals"]["page_views"] == 2
    rendered_range = repr(data["range"]).lower()
    assert "weekly" not in rendered_range
    assert "monthly" not in rendered_range

    # Empty query parameters are still no filter, not a guessed period.
    empty = dashboard.client.get("/api/analytics/dashboard?start=&end=").json()
    assert empty["range"]["label"] == "All time"
    assert empty["range"]["is_all_time"] is True


def test_lifetime_totals_are_not_mislabeled_as_weekly_or_monthly(dashboard):
    old = datetime(2026, 9, 8, 0, 0, 0)
    recent = datetime(2026, 12, 5, 0, 0, 0)
    dashboard.add_event("feedback_submit", old)
    dashboard.add_event("feedback_submit", recent)

    lifetime = dashboard.client.get("/api/analytics/dashboard").json()
    assert lifetime["totals"]["feedback_submits"] == 2
    assert lifetime["range"]["label"] == "All time"
    assert "weekly" not in str(lifetime["range"]).lower()
    assert "monthly" not in str(lifetime["range"]).lower()

    one_day = dashboard.client.get(
        "/api/analytics/dashboard?start=2026-12-05T00:00:00Z&end=2026-12-06T00:00:00Z"
    ).json()
    assert one_day["totals"]["feedback_submits"] == 1
    assert one_day["range"]["is_all_time"] is False
    assert one_day["range"]["label"] != "All time"


def test_explicit_range_filters_totals_ratios_and_project_cohorts_together(dashboard):
    p_before = dashboard.add_project("before")
    p_inside = dashboard.add_project("inside")
    p_after = dashboard.add_project("after")
    before = datetime(2031, 2, 28, 23, 59, 59)
    start = datetime(2031, 3, 1, 0, 0, 0)
    inside = datetime(2031, 3, 1, 12, 0, 0)
    end = datetime(2031, 3, 2, 0, 0, 0)
    after = datetime(2031, 3, 2, 0, 0, 0)

    # Excluded outside the range, included at the boundaries.
    dashboard.add_event("page_view", before, visitor_id="1" * 32)
    dashboard.add_event("page_view", start, visitor_id="2" * 32)
    dashboard.add_event("page_view", inside, visitor_id="3" * 32)
    dashboard.add_event("page_view", end, visitor_id="4" * 32)
    dashboard.add_event("page_view", after, visitor_id="5" * 32)

    dashboard.add_event("feedback_start", inside, visitor_id="2" * 32, project_id=p_inside)
    dashboard.add_event("feedback_submit", datetime(2031, 2, 28, 12, 0, 0), visitor_id="6" * 32, project_id=p_inside)
    dashboard.add_event("feedback_submit", inside, visitor_id="2" * 32, project_id=p_inside)

    # Published-before-range project receiving first feedback inside the range.
    dashboard.add_event("project_published", before, visitor_id="7" * 32, project_id=p_before, user_id=dashboard.owner_id)
    dashboard.add_event("first_feedback_received", inside, visitor_id="8" * 32, project_id=p_before, user_id=dashboard.owner_id)
    # Published in range with a share event inside and one outside the range.
    dashboard.add_event("project_published", inside, visitor_id="2" * 32, project_id=p_inside, user_id=dashboard.owner_id)
    dashboard.add_event("share_copy_link", inside, visitor_id="2" * 32, project_id=p_inside, user_id=dashboard.owner_id)
    dashboard.add_event("share_ui_shown", after, visitor_id="9" * 32, project_id=p_inside, user_id=dashboard.owner_id)
    dashboard.add_event("first_feedback_received", inside, visitor_id="10" * 32, project_id=p_inside, user_id=dashboard.owner_id)
    # Published after the range and its first feedback must not enter the cohort.
    dashboard.add_event("project_published", after, visitor_id="11" * 32, project_id=p_after, user_id=dashboard.owner_id)
    dashboard.add_event("first_feedback_received", after, visitor_id="12" * 32, project_id=p_after, user_id=dashboard.owner_id)

    data = dashboard.client.get(
        "/api/analytics/dashboard?start=2031-03-01T00:00:00Z&end=2031-03-02T00:00:00Z"
    ).json()
    assert data["range"]["is_all_time"] is False
    assert data["range"]["start"] == "2031-03-01T00:00:00+00:00"
    assert data["range"]["end"] == "2031-03-02T00:00:00+00:00"
    totals = data["totals"]
    assert totals["page_views"] == 2  # start inclusive, end exclusive
    assert totals["feedback_starts"] == 1
    assert totals["feedback_submits"] == 1
    # Raw distinct visitor IDs on all included events, including the synthetic
    # server IDs attached to first_feedback_received; not a human count.
    assert totals["distinct_visitor_ids"] == 4
    # Raw event counts remain visible, but project ratios use the same cohort.
    assert totals["first_feedback_received"] == 2
    assert totals["published_projects"] == 1
    assert totals["published_projects_with_any_share"] == 1
    assert totals["published_projects_with_first_feedback"] == 1
    # p_before was published outside the range and excluded from the cohort;
    # p_inside has matching timestamps, so the within-range delta is zero.
    assert totals["avg_seconds_to_first_feedback"] == 0.0
    assert data["event_ratios"]["feedback_submits_per_feedback_start"] == "100.0%"
    assert data["event_ratios"]["published_projects_with_any_share_per_project_published"] == "100.0%"
    assert data["event_ratios"]["published_projects_with_first_feedback_per_project_published"] == "100.0%"
    assert data["event_ratios"]["first_feedback_received_per_project_published"] == "100.0%"


def test_incompatible_ratio_populations_are_unavailable_not_percentages(dashboard):
    dashboard.add_event("feedback_submit")
    dashboard.add_event("feedback_submit")
    dashboard.add_event("project_submit")
    dashboard.add_event("project_submit")
    dashboard.add_event("project_submit")
    dashboard.add_event("project_create_attempt")
    dashboard.add_event("project_create_attempt")
    dashboard.add_event("project_create_attempt")
    dashboard.add_event("project_create_attempt")

    data = dashboard.client.get("/api/analytics/dashboard").json()
    ratios = data["event_ratios"]
    # Unrelated actions and client-vs-server instrumentation are not rates.
    assert ratios["project_submits_per_feedback_submit"] is None
    assert ratios["project_published_per_project_create_attempt"] is None
    # feedback_submit (2026-09-08) predates feedback_submit_attempt
    # (2026-09-23), so this pair stays unavailable even with a denominator.
    assert ratios["feedback_submits_per_feedback_submit_attempt"] is None
    dashboard.add_event("feedback_submit_attempt")
    dashboard.add_event("feedback_submit_attempt")
    ratios = dashboard.client.get("/api/analytics/dashboard").json()["event_ratios"]
    assert ratios["feedback_submits_per_feedback_submit_attempt"] is None
    assert ratios["feedback_submit_attempts_per_feedback_start"] is None
    assert ratios["project_views_per_page_view"] is None

    # Auth method selection is paired client instrumentation and sums to 100%.
    dashboard.add_event("auth_method_selected_github")
    dashboard.add_event("auth_method_selected_github")
    dashboard.add_event("auth_method_selected_github")
    dashboard.add_event("auth_method_selected_email")
    ratios = dashboard.client.get("/api/analytics/dashboard").json()["event_ratios"]
    assert ratios["github_auth_method_share"] == "75.0%"
    assert ratios["email_auth_method_share"] == "25.0%"

    # Discover search zero-result ratio is null when denominator is 0, and
    # computes percentage when completed searches exist.
    assert ratios["discover_search_zero_results_per_discover_search_completed"] is None
    dashboard.add_event("discover_search_completed")
    dashboard.add_event("discover_search_completed")
    dashboard.add_event("discover_search_zero_results")
    data = dashboard.client.get("/api/analytics/dashboard").json()
    assert data["totals"]["discover_search_completed"] == 2
    assert data["totals"]["discover_search_zero_results"] == 1
    assert data["event_ratios"]["discover_search_zero_results_per_discover_search_completed"] == "50.0%"


def test_zero_denominator_is_unavailable_instead_of_zero_percent(dashboard):
    # Numerator exists, denominator is zero.
    dashboard.add_event("feedback_submit")
    data = dashboard.client.get("/api/analytics/dashboard").json()
    assert data["totals"]["feedback_submits"] == 1
    assert data["event_ratios"]["feedback_submits_per_feedback_start"] is None
    assert data["event_ratios"]["feedback_submits_per_feedback_submit_attempt"] is None
    assert all(value != "0%" for value in data["event_ratios"].values())


def test_empty_data_returns_an_honest_empty_state(dashboard):
    data = dashboard.client.get(
        "/api/analytics/dashboard?start=2099-01-01T00:00:00Z&end=2099-01-02T00:00:00Z"
    ).json()
    assert data["range"]["is_all_time"] is False
    assert data["totals"]["page_views"] == 0
    assert data["totals"]["distinct_visitor_ids"] == 0
    assert data["totals"]["published_projects"] == 0
    assert data["totals"]["avg_seconds_to_first_feedback"] is None
    assert data["totals"]["median_seconds_to_first_feedback"] is None
    assert all(value is None for value in data["event_ratios"].values())


def test_legacy_project_submit_is_never_mixed_with_project_published(dashboard):
    for _ in range(4):
        dashboard.add_event("project_submit")
    dashboard.add_event("project_published")
    dashboard.add_event("project_create_attempt")

    data = dashboard.client.get("/api/analytics/dashboard").json()
    assert data["totals"]["project_submits"] == 4
    assert data["totals"]["project_published"] == 1
    assert data["totals"]["project_create_attempts"] == 1
    ratios = data["event_ratios"]
    assert ratios["project_submits_per_feedback_submit"] is None
    assert ratios["project_published_per_project_create_attempt"] is None
    labels = data["labels"]
    assert "Legacy client-side" in labels["project_submit"]
    assert "not proven equivalent" in labels["project_submit"]
    assert "Authoritative server-side" in labels["project_published"]
    assert "unrelated actions" in labels["project_submits_per_feedback_submit"]


def test_legacy_and_newer_instrumentation_are_not_compared_as_rates(dashboard):
    for _ in range(10):
        dashboard.add_event("login_started")
    for _ in range(2):
        dashboard.add_event("login_success")
    for _ in range(7):
        dashboard.add_event("login_succeeded")
    for _ in range(3):
        dashboard.add_event("account_created")
    for _ in range(5):
        dashboard.add_event("email_verification_sent")
    for _ in range(4):
        dashboard.add_event("email_link_opened")
    dashboard.add_event("maker_feedback_viewed")
    dashboard.add_event("maker_returned_to_feedback")
    dashboard.add_event("feedback_notification_queued")
    dashboard.add_event("feedback_notification_sent")

    data = dashboard.client.get("/api/analytics/dashboard").json()
    totals = data["totals"]
    assert totals["login_started"] == 10
    assert totals["login_success"] == 2
    assert totals["login_succeeded"] == 7
    assert totals["account_created"] == 3
    assert totals["email_verification_sent"] == 5
    assert totals["email_link_opened"] == 4
    assert totals["maker_feedback_viewed"] == 1
    assert totals["maker_returned_to_feedback"] == 1
    assert totals["feedback_notification_queued"] == 1
    assert totals["feedback_notification_sent"] == 1

    ratios = data["event_ratios"]
    assert ratios["login_success_legacy_per_login_started"] is None
    assert ratios["login_succeeded_per_login_started"] is None
    assert ratios["email_verification_success_per_email_verification_sent"] is None
    assert ratios["email_link_opened_per_email_verification_sent"] is None
    assert ratios["maker_feedback_viewed_per_first_feedback_received"] is None
    assert ratios["maker_returned_to_feedback_per_maker_feedback_viewed"] is None
    assert ratios["feedback_notification_sent_per_feedback_notification_queued"] is None
    # Both server-authoritative events in the same window remain comparable.
    assert ratios["account_created_per_login_succeeded"] == "42.9%"


def test_newer_reason_events_are_not_reported_as_zero_percent_history(dashboard):
    dashboard.add_event("feedback_submit_attempt")
    dashboard.add_event("feedback_submit_error")
    dashboard.add_event("feedback_submit_rate_limited")

    data = dashboard.client.get("/api/analytics/dashboard").json()
    ratios = data["event_ratios"]
    assert data["totals"]["feedback_submit_attempts"] == 1
    assert data["totals"]["feedback_submit_errors"] == 1
    assert data["totals"]["feedback_submit_rate_limited"] == 1
    assert ratios["feedback_rate_limited_per_feedback_submit_attempt"] is None
    assert ratios["feedback_validation_failed_per_feedback_submit_attempt"] is None
    assert ratios["feedback_rate_limited_per_feedback_submit_error"] is None
    assert ratios["feedback_submit_errors_per_feedback_submit_attempt"] == "100.0%"


def test_synthetic_visitor_ids_are_not_presented_as_unique_humans(dashboard):
    dashboard.add_event("page_view", visitor_id="a" * 32)
    dashboard.add_event("page_view", visitor_id="a" * 32)
    dashboard.add_event("first_feedback_received", visitor_id="b" * 32)

    data = dashboard.client.get("/api/analytics/dashboard").json()
    assert data["totals"]["distinct_visitor_ids"] == 2
    assert "unique_visitors" not in data["totals"]
    label = data["labels"]["distinct_visitor_ids"]
    assert "not a count of verified unique people" in label
    assert "server-generated random IDs" in label


def test_dashboard_reads_do_not_mutate_analytics_history(dashboard):
    rows = [
        ("project_submit", datetime(2026, 9, 8, 12, 0, 0), "1" * 32),
        ("project_published", datetime(2026, 12, 4, 12, 0, 0), "2" * 32),
        ("first_feedback_received", datetime(2026, 12, 5, 12, 0, 0), "3" * 32),
        ("feedback_submit_error", datetime(2026, 12, 6, 12, 0, 0), "4" * 32),
    ]
    for event_name, created_at, visitor_id in rows:
        dashboard.add_event(event_name, created_at, visitor_id=visitor_id)

    def snapshot():
        session = SessionLocal()
        try:
            return [
                (
                    row.id,
                    row.event_name,
                    row.visitor_id,
                    row.user_id,
                    row.project_id,
                    row.created_at,
                    row.event_key,
                )
                for row in session.query(AnalyticsEvent)
                .order_by(AnalyticsEvent.id)
                .all()
            ]
        finally:
            session.close()

    before = snapshot()
    assert dashboard.client.get("/api/analytics/dashboard").status_code == 200
    assert dashboard.client.get(
        "/api/analytics/dashboard?start=2026-12-04T00:00:00Z&end=2026-12-07T00:00:00Z"
    ).status_code == 200
    assert dashboard.client.get("/api/analytics/dashboard?start=bad-date").status_code == 400
    assert snapshot() == before


def test_phase0_legacy_and_reason_error_reconciliation_is_preserved(dashboard):
    # Legacy feedback_submit_error still includes 429; reason event duplicates it.
    dashboard.add_event("feedback_submit_attempt")
    dashboard.add_event("feedback_submit_attempt")
    dashboard.add_event("feedback_submit_error")
    dashboard.add_event("feedback_submit_rate_limited")
    dashboard.add_event("feedback_submit")
    dashboard.add_event("feedback_already_responded")
    dashboard.add_event("feedback_submit_unauthorized")

    data = dashboard.client.get("/api/analytics/dashboard").json()
    totals = data["totals"]
    # 1 submit + 1 already responded + 1 unauthorized + max(1 legacy, 1 reason)
    assert totals["feedback_recorded_outcomes"] == 4
    assert totals["feedback_unaccounted_attempts"] == 0
    # Reconciliation totals are retained, but era-mixed rates stay unavailable.
    assert data["event_ratios"]["feedback_attempts_with_recorded_outcome_per_feedback_submit_attempt"] is None
    assert data["event_ratios"]["feedback_submits_per_feedback_submit_attempt"] is None


def test_dashboard_response_shape_and_documented_corrections(dashboard):
    dashboard.add_event("page_view")
    data = dashboard.client.get("/api/analytics/dashboard").json()
    assert set(data.keys()) == {"totals", "event_ratios", "range", "labels", "maker_return_cohort"}
    assert set(data["range"].keys()) == {
        "start",
        "end",
        "label",
        "is_all_time",
        "timezone",
    }
    # Ratio keys stay stable for existing consumers; unavailable values are null.
    assert len(data["event_ratios"]) == 44
    assert all(isinstance(key, str) for key in data["event_ratios"])
    assert "event counts" in data["labels"]["event_ratios"].lower()
    assert "not unique-user conversion rates" in data["labels"]["event_ratios"]
    assert "null value means the ratio is unavailable" in data["labels"]["event_ratios"]


def test_identity_link_and_maker_return_cohort_boundaries(dashboard):
    """Identity linking and 7-13 day maker return cohort boundaries work end-to-end."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from app.analytics import link_visitor_to_user, resolve_event_person_id
    from app.database import SessionLocal
    from app.models import AnalyticsEvent, AnalyticsIdentityLink, User

    db = SessionLocal()
    created_user_ids = []
    v1 = "a" * 32
    try:
        u1 = User(github_id=910001, username="cohort_u1")
        u2 = User(github_id=910002, username="cohort_u2")
        u3 = User(github_id=910003, username="cohort_u3")
        u4 = User(github_id=910004, username="cohort_u4")
        db.add_all([u1, u2, u3, u4])
        db.commit()
        for u in (u1, u2, u3, u4):
            db.refresh(u)
            created_user_ids.append(u.id)

        assert link_visitor_to_user(db, "invalid", u1.id) is False
        assert link_visitor_to_user(db, v1, u1.id) is True
        assert link_visitor_to_user(db, v1, u1.id) is True
        assert db.query(AnalyticsIdentityLink).filter(AnalyticsIdentityLink.visitor_id == v1).count() == 1

        assert resolve_event_person_id(SimpleNamespace(user_id=u2.id, visitor_id="b" * 32), {v1: u1.id}) == u2.id
        assert resolve_event_person_id(SimpleNamespace(user_id=None, visitor_id=v1), {v1: u1.id}) == u1.id
        assert resolve_event_person_id(SimpleNamespace(user_id=None, visitor_id="c" * 32), {v1: u1.id}) is None

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        pub_at = now - timedelta(days=20)
        for u in (u1, u2, u3, u4):
            db.add(AnalyticsEvent(event_name="project_published", visitor_id="d" * 32, user_id=u.id, created_at=pub_at))

        # u1: day 6 (excluded) and day 14 (excluded) -> not returning
        db.add(AnalyticsEvent(event_name="page_view", visitor_id=v1, user_id=None, created_at=pub_at + timedelta(days=6)))
        db.add(AnalyticsEvent(event_name="page_view", visitor_id=v1, user_id=None, created_at=pub_at + timedelta(days=14)))
        # u2: day 7 (included) -> returning
        db.add(AnalyticsEvent(event_name="page_view", visitor_id="e" * 32, user_id=u2.id, created_at=pub_at + timedelta(days=7)))
        # u3: day 13 (included) -> returning
        db.add(AnalyticsEvent(event_name="page_view", visitor_id="f" * 32, user_id=u3.id, created_at=pub_at + timedelta(days=13)))
        # u4: server lifecycle event on day 8 (excluded) -> not returning
        db.add(AnalyticsEvent(event_name="first_feedback_received", visitor_id="1" * 32, user_id=u4.id, created_at=pub_at + timedelta(days=8)))
        db.commit()

        res = dashboard.client.get("/api/analytics/dashboard")
        assert res.status_code == 200
        cohort = res.json()["maker_return_cohort"]
        assert cohort["cohort_size"] == 4
        assert cohort["returning_users"] == 2
        assert cohort["is_mature"] is True
        assert cohort["return_rate_pct"] == "50.0%"
    finally:
        if created_user_ids:
            db.query(AnalyticsEvent).filter(
                (AnalyticsEvent.user_id.in_(created_user_ids)) | (AnalyticsEvent.visitor_id == v1)
            ).delete(synchronize_session=False)
            db.query(AnalyticsIdentityLink).filter(
                AnalyticsIdentityLink.user_id.in_(created_user_ids)
            ).delete(synchronize_session=False)
            db.query(User).filter(User.id.in_(created_user_ids)).delete(synchronize_session=False)
            db.commit()
        db.close()
