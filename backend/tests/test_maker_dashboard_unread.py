"""Frontend render tests for maker unread-feedback states.

Uses the shared Node render harness to assert on the markup the pages actually
produce: unread badges on the My Projects dashboard, the results-page notice,
and the post-render mark-read request (including when it must NOT be sent).
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = TESTS_DIR.parent.parent / "frontend"
HARNESS = TESTS_DIR / "frontend_render_harness.js"

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(
        shutil.which("node") is None,
        reason="node is required to run the frontend rendering harness",
    ),
]


def run(tmp_path, page, calls, fetch=None, location="/my-projects", **extra):
    scenario = {
        "page": (FRONTEND_DIR / page).as_posix(),
        "calls": calls,
        "read": {"byId": "content"},
        "fetch": fetch or {},
        "location": location,
    }
    scenario.update(extra)
    scenario_file = tmp_path / "scenario.json"
    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
    proc = subprocess.run(
        ["node", str(HARNESS), str(scenario_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, f"harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["errors"] == [], f"page script errors: {result['errors']}"
    return result


def test_dashboard_shows_unread_badge_and_activity_for_each_project(tmp_path):
    """A maker sees how many new responses are waiting on each project."""
    result = run(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}],
        fetch={"/api/projects/my/list": {
            "status": 200,
            "body": [
                {"id": 11, "title": "Alpha", "description": "A", "response_count": 3, "unread_count": 2, "image_url": None},
                {"id": 12, "title": "Beta", "description": "B", "response_count": 5, "unread_count": 1, "image_url": None},
            ],
        }},
    )
    html = result["html"]

    assert 'class="unread-pill"' in html
    assert 'aria-label="2 unread responses">' in html
    assert 'aria-label="1 unread response">' in html
    assert "2 new responses since your last visit." in html
    assert "1 new response since your last visit." in html
    assert html.count('class="activity-state"') == 2


def test_dashboard_shows_caught_up_state_when_nothing_is_unread(tmp_path):
    """Projects with responses but no new ones show a calm 'all caught up' line."""
    result = run(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}],
        fetch={"/api/projects/my/list": {
            "status": 200,
            "body": [
                {"id": 1, "title": "Quiet", "description": "", "response_count": 4, "unread_count": 0, "image_url": None},
            ],
        }},
    )
    html = result["html"]

    assert "You are all caught up." in html
    assert "unread-pill" not in html
    assert "No responses yet" not in html


NOTIFICATION_TICK = {
    "evaluate": "new Promise(function(resolve) { setTimeout(resolve, 0); })",
    "as": "tick",
}


def notification_reads():
    return [
        {
            "evaluate": "document.getElementById('notification-disclosure').hidden",
            "as": "hidden",
        },
        {
            "evaluate": "document.getElementById('notification-disclosure').getAttribute('data-state')",
            "as": "state",
        },
        {
            "evaluate": "document.getElementById('notification-status-title').textContent",
            "as": "title",
        },
        {
            "evaluate": "document.getElementById('notification-status-detail').textContent",
            "as": "detail",
        },
    ]


def prefs(**overrides):
    value = {
        "feedback_emails_enabled": True,
        "digest_enabled": True,
        "has_usable_email": True,
        "has_email": True,
        "email_verified": True,
    }
    value.update(overrides)
    return value


def load_dashboard_with_preferences(tmp_path, preferences, projects=None):
    return run(
        tmp_path,
        "my_projects.html",
        [
            {"fn": "loadProjects", "args": []},
            NOTIFICATION_TICK,
            *notification_reads(),
        ],
        fetch={
            "/api/projects/my/list": {
                "status": 200,
                "body": projects if projects is not None else [],
            },
            "/api/notifications/preferences": preferences,
        },
    )


def test_dashboard_shows_enabled_feedback_email_status_from_preferences(tmp_path):
    """The banner reflects real saved preferences instead of assuming on."""
    result = load_dashboard_with_preferences(
        tmp_path,
        {"status": 200, "body": prefs()},
    )
    values = result["values"]

    assert values["hidden"] is False
    assert values["state"] == "on"
    assert values["title"] == "Feedback emails are on"
    assert "New feedback and periodic digests are emailed to you." in values["detail"]
    assert "Feedback text is never included." in values["detail"]

    pref_requests = [
        r for r in result["requests"]
        if r["method"] == "GET" and r["url"] == "/api/notifications/preferences"
    ]
    assert len(pref_requests) == 1
    assert pref_requests[0]["credentials"] == "same-origin"

    source = (FRONTEND_DIR / "my_projects.html").read_text(encoding="utf-8")
    assert 'href="/email-preferences"' in source
    assert "Manage preferences" in source
    assert 'aria-hidden="true">→</span>' in source
    assert 'id="notification-disclosure"' in source
    assert 'role="status"' in source
    assert 'aria-live="polite"' in source
    assert "Feedback emails are on by default" not in source


def test_dashboard_status_dot_is_centered_with_the_title_row(tmp_path):
    """The dot and title share a centered flex row instead of a margin hack."""
    source = (FRONTEND_DIR / "my_projects.html").read_text(encoding="utf-8")

    assert 'class="notification-status-heading"' in source
    assert (
        ".notification-status-heading {\n"
        "            display: inline-flex;\n"
        "            align-items: center;"
    ) in source
    assert ".notification-status-dot {\n            align-self: start;" not in source
    assert "margin-top: 6px;" not in source


def test_dashboard_reports_digests_off_accurately(tmp_path):
    result = load_dashboard_with_preferences(
        tmp_path,
        {"status": 200, "body": prefs(digest_enabled=False)},
    )
    values = result["values"]

    assert values["hidden"] is False
    assert values["state"] == "on"
    assert values["title"] == "Feedback emails are on"
    assert "digests are off" in values["detail"]
    assert "First-response emails are on" in values["detail"]


def test_dashboard_reports_disabled_feedback_emails(tmp_path):
    result = load_dashboard_with_preferences(
        tmp_path,
        {
            "status": 200,
            "body": prefs(feedback_emails_enabled=False),
        },
    )
    values = result["values"]

    assert values["hidden"] is False
    assert values["state"] == "off"
    assert values["title"] == "Feedback emails are off"
    assert "won't receive feedback emails" in values["detail"]


@pytest.mark.parametrize(
    ("flags", "detail"),
    [
        (
            {"has_usable_email": False, "has_email": True, "email_verified": False},
            "Verify your email address",
        ),
        (
            {"has_usable_email": False, "has_email": False, "email_verified": False},
            "Add and verify an email address",
        ),
    ],
)
def test_dashboard_reports_paused_feedback_emails_without_a_usable_address(
    tmp_path, flags, detail
):
    result = load_dashboard_with_preferences(
        tmp_path,
        {"status": 200, "body": prefs(**flags)},
    )
    values = result["values"]

    assert values["hidden"] is False
    assert values["state"] == "paused"
    assert values["title"] == "Feedback emails are paused"
    assert detail in values["detail"]
    assert "Feedback text is never included" not in values["detail"]


@pytest.mark.parametrize(
    "preferences",
    [
        {"status": 500, "body": {"detail": "boom"}},
        {"networkError": True, "message": "offline"},
    ],
)
def test_dashboard_reports_unavailable_fallback_when_preferences_fail(
    tmp_path, preferences
):
    result = load_dashboard_with_preferences(tmp_path, preferences)
    values = result["values"]

    assert values["hidden"] is False
    assert values["state"] == "unavailable"
    assert values["title"] == "Email notification status unavailable"
    assert "Open preferences" in values["detail"]


def test_dashboard_hides_notification_status_when_preferences_are_unauthorized(tmp_path):
    result = load_dashboard_with_preferences(
        tmp_path,
        {"status": 401, "body": {"detail": "nope"}},
    )
    values = result["values"]

    assert values["hidden"] is True
    assert values["state"] == "hidden"
    assert values["title"] == ""
    assert values["detail"] == ""


def test_dashboard_keeps_notification_status_hidden_while_preferences_load(tmp_path):
    result = load_dashboard_with_preferences(
        tmp_path,
        {"pending": True},
    )
    values = result["values"]

    assert values["hidden"] is True
    assert values["title"] == ""


def test_dashboard_hides_email_disclosure_when_not_signed_in(tmp_path):
    """Logged-out visitors get no notification banner or preference request."""
    result = run(
        tmp_path,
        "my_projects.html",
        [
            {"fn": "loadProjects", "args": []},
            *notification_reads(),
        ],
        fetch={"/api/projects/my/list": {"status": 401, "body": {}}},
    )
    values = result["values"]

    assert values["hidden"] is True
    assert values["title"] == ""
    assert any(
        r["url"] == "/api/projects/my/list" for r in result["requests"]
    )
    assert not [
        r for r in result["requests"]
        if "/api/notifications/preferences" in r["url"]
    ]


def test_dashboard_hides_previously_visible_status_when_reload_fails(tmp_path):
    result = run(
        tmp_path,
        "my_projects.html",
        [
            {"fn": "loadProjects", "args": []},
            *notification_reads(),
        ],
        fetch={
            "/api/projects/my/list": [
                {"status": 200, "body": []},
                {"status": 500, "body": {"detail": "boom"}},
            ],
            "/api/notifications/preferences": {"status": 200, "body": prefs()},
        },
    )
    values = result["values"]

    assert values["hidden"] is True
    assert values["state"] == "hidden"
    assert values["title"] == ""
    assert not [
        r for r in result["requests"]
        if "/api/notifications/preferences" in r["url"]
    ]


def test_dashboard_skips_preferences_when_projects_fail_with_network_error(tmp_path):
    result = run(
        tmp_path,
        "my_projects.html",
        [
            {"fn": "loadProjects", "args": []},
            *notification_reads(),
        ],
        fetch={
            "/api/projects/my/list": {"networkError": True, "message": "offline"},
            "/api/notifications/preferences": {"status": 200, "body": prefs()},
        },
    )
    values = result["values"]

    assert values["hidden"] is True
    assert not [
        r for r in result["requests"]
        if "/api/notifications/preferences" in r["url"]
    ]


def test_results_page_shows_unread_notice_only_for_owner(tmp_path):
    """The results page surfaces unread feedback only to the project owner.

    Rendering alone cannot claim the feedback was read: that sentence only
    appears after the mark-read POST is confirmed.
    """
    base = {
        "project_title": "Demo",
        "question_text": "Is it clear?",
        "stats": {"total": 2, "clarity": {"very_clear": 100.0}, "would_use": {"yes": 100.0}},
        "responses": [],
        "is_owner": True,
        "discover_impressions": None,
        "views_count": None,
        "unread_count": 2,
    }
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "renderPage", "args": [base]}],
        location="/project/1/results",
    )
    assert "2 new responses" in result["html"]
    assert "marked as read" not in result["html"]

    visitor = dict(base, is_owner=False, unread_count=0)
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "renderPage", "args": [visitor]}],
        location="/project/1/results",
    )
    assert "unread-notice" not in result["html"]


def test_successful_owner_load_marks_feedback_read(tmp_path):
    """After a successful owner load, the page POSTs to mark feedback read."""
    data = {
        "project_title": "Demo",
        "question_text": "Is it clear?",
        "stats": {"total": 3, "clarity": {"very_clear": 100.0}, "would_use": {"yes": 100.0}},
        "responses": [],
        "is_owner": True,
        "discover_impressions": None,
        "views_count": None,
        "unread_count": 3,
    }
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "loadResults", "args": []}],
        fetch={
            "/api/projects/1/results": {"status": 200, "body": data},
            "/feedback/mark-read": {"status": 200, "body": {"marked_read": 3, "unread_count": 0}},
        },
        location="/project/1/results",
    )

    mark_read = [
        r for r in result["requests"]
        if r["method"] == "POST" and "/api/projects/1/feedback/mark-read" in r["url"]
    ]
    assert len(mark_read) == 1
    assert mark_read[0]["credentials"] == "same-origin"
    assert "3 new responses · marked as read" in result["ids"]["unread-notice"]


def test_mark_read_is_not_called_for_visitors_or_failed_loads(tmp_path):
    """Ownership and a successful render gate the mark-read POST."""
    visitor_data = {
        "project_title": "Demo",
        "question_text": None,
        "stats": {"total": 1, "clarity": {}, "would_use": {}},
        "responses": [],
        "is_owner": False,
        "discover_impressions": None,
        "views_count": None,
        "unread_count": 0,
    }
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "loadResults", "args": []}],
        fetch={
            "/api/projects/1/results": {"status": 200, "body": visitor_data},
            "/feedback/mark-read": {"status": 200, "body": {}},
        },
        location="/project/1/results",
    )
    assert not [
        r for r in result["requests"]
        if r["method"] == "POST" and "/feedback/mark-read" in r["url"]
    ]

    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "loadResults", "args": []}],
        fetch={"/api/projects/1/results": {"status": 500, "body": {}}},
        location="/project/1/results",
    )
    assert not [
        r for r in result["requests"]
        if r["method"] == "POST" and "/feedback/mark-read" in r["url"]
    ]
    assert "Something went wrong" in result["html"]


def _owner_results(unread=2):
    return {
        "project_title": "Demo",
        "question_text": "Is it clear?",
        "stats": {"total": 3, "clarity": {"very_clear": 100.0}, "would_use": {"yes": 100.0}},
        "responses": [],
        "is_owner": True,
        "discover_impressions": None,
        "views_count": None,
        "unread_count": unread,
    }


def _mark_read_posts(result):
    return [
        r for r in result["requests"]
        if r["method"] == "POST" and "/feedback/mark-read" in r["url"]
    ]


def test_mark_read_success_is_the_only_state_that_claims_read(tmp_path):
    """A confirmed POST turns the notice into the read sentence."""
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "loadResults", "args": []}],
        fetch={
            "/api/projects/1/results": {"status": 200, "body": _owner_results(3)},
            "/feedback/mark-read": {"status": 200, "body": {"marked_read": 3, "unread_count": 0}},
        },
        location="/project/1/results",
    )

    assert "3 new responses · marked as read" in result["ids"]["unread-notice"]
    assert "is-settled" in result["flags"]["unread-notice"]["className"]
    assert result["flags"]["mark-read-retry"]["hidden"] is True
    assert result["flags"]["mark-read-retry"]["disabled"] is True


def test_mark_read_server_error_keeps_unread_state_and_offers_retry(tmp_path):
    """A failed mark-read must not claim success; the maker can retry."""
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "loadResults", "args": []}],
        fetch={
            "/api/projects/1/results": {"status": 200, "body": _owner_results(2)},
            "/feedback/mark-read": {"status": 500, "body": {"detail": "boom"}},
        },
        location="/project/1/results",
    )

    notice = result["ids"]["unread-notice"]
    assert "2 new responses · could not mark as read." in notice
    assert "marked as read" not in notice
    assert "is-error" in result["flags"]["unread-notice"]["className"]
    assert result["flags"]["mark-read-retry"]["hidden"] is False
    assert result["flags"]["mark-read-retry"]["disabled"] is False
    assert result["ids"]["mark-read-retry"] == "Try again"
    # The feedback itself is still on screen; the read-state failure is local.
    assert "Something went wrong" not in result["html"]


def test_mark_read_network_error_keeps_unread_state_and_offers_retry(tmp_path):
    """A request that never reached the server is not a successful read."""
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "loadResults", "args": []}],
        fetch={
            "/api/projects/1/results": {"status": 200, "body": _owner_results(1)},
            "/feedback/mark-read": {"networkError": True, "message": "offline"},
        },
        location="/project/1/results",
    )

    assert "1 new response · could not mark as read." in result["ids"]["unread-notice"]
    assert result["flags"]["mark-read-retry"]["hidden"] is False


def test_retry_after_failure_marks_read_once_confirmed(tmp_path):
    """The retry button re-sends and only then claims the feedback was read."""
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "renderPage", "args": [_owner_results(2)]},
            {"fn": "markFeedbackAsRead", "args": [_owner_results(2)]},
            {"clickId": "mark-read-retry"},
        ],
        fetch={
            "/feedback/mark-read": [{"status": 500}, {"status": 200}],
        },
        location="/project/1/results",
    )

    assert "2 new responses · marked as read" in result["ids"]["unread-notice"]
    assert result["flags"]["mark-read-retry"]["hidden"] is True
    assert len(_mark_read_posts(result)) == 2


def test_concurrent_mark_read_calls_send_one_request(tmp_path):
    """The in-flight guard keeps a double click from sending two POSTs."""
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "renderPage", "args": [_owner_results(2)]},
            {
                "evaluate": (
                    "(function(){var d={is_owner:true,unread_count:2};"
                    "return Promise.all([markFeedbackAsRead(d), markFeedbackAsRead(d)]);})()"
                ),
                "as": "concurrent",
            },
        ],
        fetch={
            "/feedback/mark-read": {"status": 200, "body": {}},
        },
        location="/project/1/results",
    )

    assert len(_mark_read_posts(result)) == 1
    assert "marked as read" in result["ids"]["unread-notice"]


# ---------------------------------------------------------------------------
# Aggregate unread badge on the My Projects navigation link (#536)
# ---------------------------------------------------------------------------


def _badge_text_expression():
    return (
        "(function(){"
        "var link=document.getElementById('nav-my-projects');"
        "var badge=link&&link.querySelector('.nav-unread-badge');"
        "return badge?badge.textContent:null;"
        "})()"
    )


def nav_badge_state():
    return [
        {"evaluate": _badge_text_expression(), "as": "navBadgeText"},
        {
            "evaluate": (
                "(function(){"
                "var link=document.getElementById('nav-my-projects');"
                "return link?link.getAttribute('aria-label'):null;"
                "})()"
            ),
            "as": "navBadgeLabel",
        },
    ]


def _list_fetch(projects):
    return {"/api/projects/my/list": {"status": 200, "body": projects}}


def _nav_list_responses(*totals):
    return [
        {"status": 200, "body": [{"id": 1, "unread_count": total}]}
        for total in totals
    ]


def test_nav_badge_sums_unread_across_projects_and_keeps_card_badges(tmp_path):
    """The nav badge aggregates every project while card pills stay intact."""
    result = run(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}, *nav_badge_state()],
        fetch=_list_fetch([
            {"id": 11, "title": "Alpha", "description": "", "response_count": 4, "unread_count": 2, "image_url": None},
            {"id": 12, "title": "Beta", "description": "", "response_count": 3, "unread_count": 1, "image_url": None},
            {"id": 13, "title": "Gamma", "description": "", "response_count": 6, "unread_count": 3, "image_url": None},
        ]),
    )
    values = result["values"]

    assert values["navBadgeText"] == "6"
    assert values["navBadgeLabel"] == "My Projects, 6 unread responses"
    assert result["flags"]["nav-unread-badge"]["className"] == "nav-unread-badge"

    html = result["html"]
    assert html.count('class="unread-pill"') == 3
    assert 'aria-label="2 unread responses"' in html
    assert 'aria-label="1 unread response"' in html
    assert 'aria-label="3 unread responses"' in html


def test_nav_badge_caps_visible_digits_but_announces_full_count(tmp_path):
    result = run(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}, *nav_badge_state()],
        fetch=_list_fetch([
            {"id": 11, "title": "Alpha", "description": "", "response_count": 60, "unread_count": 60, "image_url": None},
            {"id": 12, "title": "Beta", "description": "", "response_count": 55, "unread_count": 55, "image_url": None},
        ]),
    )

    assert result["values"]["navBadgeText"] == "99+"
    assert result["values"]["navBadgeLabel"] == "My Projects, 115 unread responses"


def test_nav_badge_is_hidden_when_all_projects_are_caught_up(tmp_path):
    result = run(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}, *nav_badge_state()],
        fetch=_list_fetch([
            {"id": 11, "title": "Alpha", "description": "", "response_count": 2, "unread_count": 0, "image_url": None},
            {"id": 12, "title": "Beta", "description": "", "response_count": 0, "unread_count": 0, "image_url": None},
        ]),
    )

    assert result["values"]["navBadgeText"] is None
    assert result["values"]["navBadgeLabel"] is None
    assert "nav-unread-badge" not in result["flags"]


def test_nav_badge_disappears_and_restores_plain_link_when_count_reaches_zero(tmp_path):
    result = run(
        tmp_path,
        "404.html",
        [
            {"fn": "CritiqueUI.setNavUnreadCount", "args": [4]},
            {"evaluate": _badge_text_expression(), "as": "shownText"},
            {"evaluate": "document.getElementById('nav-my-projects').getAttribute('aria-label')", "as": "shownLabel"},
            {"fn": "CritiqueUI.setNavUnreadCount", "args": [0]},
            *nav_badge_state(),
        ],
        location="/missing",
    )
    assert result["values"]["shownText"] == "4"
    assert result["values"]["shownLabel"] == "My Projects, 4 unread responses"
    # No badge node survives and the link has no overriding accessible name.
    assert result["values"]["navBadgeText"] is None
    assert result["values"]["navBadgeLabel"] is None
    assert "nav-unread-badge" not in result["flags"]
    assert not [
        item for item in result["createdMeta"]
        if item.get("id") == "nav-unread-badge"
    ]


def test_logged_out_visitors_never_see_or_request_the_nav_badge(tmp_path):
    result = run(
        tmp_path,
        "404.html",
        nav_badge_state(),
        location="/missing",
    )

    assert result["values"]["navBadgeText"] is None
    assert result["values"]["navBadgeLabel"] is None
    assert "nav-unread-badge" not in result["flags"]
    assert not [
        r for r in result["initialRequests"] + result["requests"]
        if "/api/projects/my/list" in r["url"]
    ]


def test_dashboard_hides_nav_badge_when_signed_out(tmp_path):
    result = run(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}, *nav_badge_state()],
        fetch={"/api/projects/my/list": {"status": 401, "body": {}}},
    )

    assert result["values"]["navBadgeText"] is None
    assert result["values"]["navBadgeLabel"] is None
    assert "nav-unread-badge" not in result["flags"]


def test_authenticated_shared_ui_loads_nav_badge_once_on_other_pages(tmp_path):
    """Server-stamped sessions get the aggregate badge without duplicate calls."""
    result = run(
        tmp_path,
        "404.html",
        nav_badge_state(),
        fetch=_list_fetch([
            {"id": 11, "title": "Alpha", "unread_count": 2},
            {"id": 12, "title": "Beta", "unread_count": 4},
            {"id": 13, "title": "Gamma", "unread_count": 0},
        ]),
        location="/missing",
        documentElementAttributes={"data-auth": "in"},
    )

    assert result["values"]["navBadgeText"] == "6"
    assert result["values"]["navBadgeLabel"] == "My Projects, 6 unread responses"
    list_requests = [
        r for r in result["initialRequests"]
        if "/api/projects/my/list" in r["url"]
    ]
    assert len(list_requests) == 1
    assert list_requests[0]["credentials"] == "same-origin"
    assert not [
        r for r in result["requests"]
        if "/api/projects/my/list" in r["url"]
    ]


def _results_with_initial_failure(unread_count=2):
    """Let the page's startup load fail so the scenario controls state."""
    return {
        "/api/projects/1/results": [
            {"status": 500, "body": {"detail": "boom"}},
            {"status": 200, "body": _owner_results(unread_count)},
        ],
    }


def test_marking_feedback_read_refreshes_nav_badge_to_post_read_total(tmp_path):
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "loadResults", "args": []},
            *nav_badge_state(),
        ],
        fetch={
            **_results_with_initial_failure(2),
            "/api/projects/my/list": _nav_list_responses(5, 3),
            "/feedback/mark-read": {
                "status": 200,
                "body": {"marked_read": 2, "unread_count": 0},
            },
        },
        location="/project/1/results",
        documentElementAttributes={"data-auth": "in"},
    )

    assert result["values"]["navBadgeText"] == "3"
    assert result["values"]["navBadgeLabel"] == "My Projects, 3 unread responses"
    assert len(_mark_read_posts(result)) == 1
    # The initial failed page load triggered its own deferred refresh; the
    # authenticated shared UI did not add a duplicate read alongside it.
    initial_lists = [
        r for r in result["initialRequests"]
        if "/api/projects/my/list" in r["url"]
    ]
    assert len(initial_lists) == 1
    # The scenario's successful load + mark-read caused exactly one list read.
    scenario_lists = [
        r for r in result["requests"]
        if "/api/projects/my/list" in r["url"]
    ]
    assert len(scenario_lists) == 1
    assert scenario_lists[0]["credentials"] == "same-origin"


def test_marking_the_last_feedback_read_clears_the_nav_badge(tmp_path):
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "loadResults", "args": []},
            *nav_badge_state(),
        ],
        fetch={
            **_results_with_initial_failure(2),
            "/api/projects/my/list": _nav_list_responses(2, 0),
            "/feedback/mark-read": {
                "status": 200,
                "body": {"marked_read": 2, "unread_count": 0},
            },
        },
        location="/project/1/results",
    )

    assert result["values"]["navBadgeText"] is None
    assert result["values"]["navBadgeLabel"] is None
    assert "nav-unread-badge" not in result["flags"]


def test_failed_mark_read_keeps_nav_badge_until_retry_succeeds(tmp_path):
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "loadResults", "args": []},
            {"evaluate": _badge_text_expression(), "as": "afterFailure"},
            {"clickId": "mark-read-retry"},
            {"evaluate": _badge_text_expression(), "as": "afterRetry"},
        ],
        fetch={
            **_results_with_initial_failure(2),
            "/api/projects/my/list": _nav_list_responses(5, 5, 3),
            "/feedback/mark-read": [
                {"status": 500, "body": {"detail": "boom"}},
                {"status": 200, "body": {"marked_read": 2, "unread_count": 0}},
            ],
        },
        location="/project/1/results",
    )

    assert result["values"]["afterFailure"] == "5"
    assert result["values"]["afterRetry"] == "3"
    assert len(_mark_read_posts(result)) == 2


def test_non_owner_results_page_still_refreshes_the_nav_badge(tmp_path):
    fetch = {
        "/api/projects/1/results": [
            {"status": 500, "body": {"detail": "boom"}},
            {
                "status": 200,
                "body": {**_owner_results(0), "is_owner": False},
            },
        ],
        "/api/projects/my/list": _nav_list_responses(2, 2),
    }
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "loadResults", "args": []},
            *nav_badge_state(),
        ],
        fetch=fetch,
        location="/project/1/results",
        documentElementAttributes={"data-auth": "in"},
    )

    assert result["values"]["navBadgeText"] == "2"
    assert result["values"]["navBadgeLabel"] == "My Projects, 2 unread responses"
    assert _mark_read_posts(result) == []


def test_mobile_navigation_opens_with_nav_badge_present(tmp_path):
    result = run(
        tmp_path,
        "my_projects.html",
        [
            {"fn": "loadProjects", "args": []},
            {"clickId": "navbar-toggle"},
            *nav_badge_state(),
        ],
        fetch=_list_fetch([
            {"id": 11, "title": "Alpha", "description": "", "response_count": 3, "unread_count": 2, "image_url": None},
            {"id": 12, "title": "Beta", "description": "", "response_count": 1, "unread_count": 1, "image_url": None},
        ]),
    )

    assert result["values"]["navBadgeText"] == "3"
    assert result["flags"]["navbar-toggle"]["ariaExpanded"] == "true"
    assert "navbar-nav-open" in (result["flags"]["navbar-nav"]["className"] or "")


def test_every_shared_navbar_targets_nav_badge_and_styles_are_compact():
    for page in (
        "index.html",
        "discover.html",
        "my_projects.html",
        "project_detail.html",
        "project_results.html",
        "email_preferences.html",
        "404.html",
    ):
        source = (FRONTEND_DIR / page).read_text(encoding="utf-8")
        assert 'href="/my-projects" id="nav-my-projects"' in source, page

    css = (FRONTEND_DIR.parent / "static" / "shared.css").read_text(encoding="utf-8")
    rule = re.search(r"\.nav-unread-badge\s*\{([^}]*)\}", css)
    assert rule is not None
    body = rule.group(1)
    assert "display: inline-flex" in body
    assert "background: var(--accent-solid)" in body
    assert "color: #ffffff" in body
    assert "flex-shrink: 0" in body
    assert "font-variant-numeric: tabular-nums" in body
    # Kept compact inside the stacked mobile menu as well.
    assert css.count(".nav-unread-badge") >= 2
