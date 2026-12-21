"""Frontend render tests for the empty discover feed state.

Verifies that when no projects are waiting for feedback, the discover page
renders an accessible empty state with guidance and a call-to-action to submit
a project, without leaving skeleton placeholders or broken pagination behind.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
HARNESS = Path(__file__).resolve().parent / "frontend_render_harness.js"

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(
        shutil.which("node") is None,
        reason="node is required to run the frontend rendering harness",
    ),
]


def run_harness(tmp_path, page, calls, fetch=None, location="/discover", read=None):
    """Execute the page's scripts inside the Node render harness."""
    scenario = {
        "page": (FRONTEND_DIR / page).as_posix(),
        "calls": calls,
        "read": read or {"created": True},
        "fetch": fetch or {},
        "location": location,
    }
    scenario_file = tmp_path / "scenario.json"
    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")

    proc = subprocess.run(
        ["node", str(HARNESS), str(scenario_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, f"harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["errors"] == [], f"page script errors: {result['errors']}"
    return result


def test_discover_show_empty_renders_heading_guidance_and_cta(tmp_path):
    """Calling showEmpty() displays the accessible empty state."""
    result = run_harness(
        tmp_path,
        "discover.html",
        [{"fn": "showEmpty", "args": []}],
        read={"byId": "project-list"},
    )
    html = result.get("html", "") or " ".join(result.get("created", []))

    # Empty state heading and subtext
    assert "No projects waiting for feedback yet" in html
    assert "Be the first maker to ask a question." in html
    # Call to action button to submit a project
    assert 'href="/"' in html
    assert "Submit a project" in html
    # Accessible status role
    assert 'role="status"' in html


def test_discover_empty_state_hides_pagination_and_resets_busy(tmp_path):
    """Empty discover feed hides pagination and marks the list not busy."""
    result = run_harness(
        tmp_path,
        "discover.html",
        [
            {"evaluate": "showEmpty()", "as": "called"},
            {"evaluate": "document.getElementById('pagination').style.display", "as": "paginationDisplay"},
            {"evaluate": "document.getElementById('project-list').getAttribute('aria-busy')", "as": "busy"},
        ],
    )
    values = result["values"]
    assert values["paginationDisplay"] == "none"
    assert values["busy"] == "false"


def test_discover_empty_state_removes_list_role_for_a11y(tmp_path):
    """Empty list removes role='list' so empty states do not violate aria-required-children."""
    result = run_harness(
        tmp_path,
        "discover.html",
        [
            {"evaluate": "showEmpty()", "as": "ran"},
            {"evaluate": "document.getElementById('project-list').getAttribute('role')", "as": "role"},
            {"evaluate": "document.getElementById('project-list').getAttribute('aria-label')", "as": "label"},
        ],
    )
    values = result["values"]
    assert values["role"] is None or values["role"] == ""
    assert values["label"] is None or values["label"] == ""


def test_discover_empty_feed_via_api_fetch(tmp_path):
    """When the API returns an empty project list, showEmpty is invoked."""
    result = run_harness(
        tmp_path,
        "discover.html",
        [{"fn": "loadProjects", "args": [1]}],
        fetch={
            "/api/projects/?page=1&page_size=9": {
                "status": 200,
                "body": {"items": [], "total_pages": 0, "total": 0},
            }
        },
        read={"byId": "project-list"},
    )
    html = result.get("html", "")
    assert "No projects waiting for feedback yet" in html
    assert "Submit a project" in html


def test_discover_out_of_range_page_shows_recovery_and_returns_to_page_1(tmp_path):
    """An out-of-range ?page= shows a page-not-found state with a working Go to page 1 action (#931)."""
    sample_project = {
        "id": 1,
        "title": "First Page Project",
        "description": "A project on page 1.",
        "question_text": "Is this clear?",
        "response_count": 1,
        "has_responded": False,
    }
    fetch_routes = {
        "/api/projects/?page=99&page_size=9": {
            "status": 200,
            "body": {"items": [], "total_pages": 2, "total": 12, "page": 99, "page_size": 9},
        },
        "/api/projects/?page=1&page_size=9": {
            "status": 200,
            "body": {"items": [sample_project], "total_pages": 2, "total": 12, "page": 1, "page_size": 9},
        },
    }
    calls = [
        {
            "evaluate": (
                "(function(){"
                "  window.__pushed = [];"
                "  history.pushState = function(state, title, url) {"
                "    window.__pushed.push(String(url));"
                "    var q = String(url).indexOf('?');"
                "    window.location.search = q === -1 ? '' : String(url).slice(q);"
                "  };"
                "  return true;"
                "})()"
            ),
            "as": "hooked",
        },
        {"fn": "loadProjects", "args": [99]},
        {"evaluate": "document.getElementById('project-list').innerHTML", "as": "outOfRangeHtml"},
        {"evaluate": "document.getElementById('pagination').style.display", "as": "paginationBefore"},
        {"clickId": "go-to-first-page"},
        {"evaluate": "currentPage", "as": "pageAfter"},
        {"evaluate": "document.getElementById('pagination').style.display", "as": "paginationAfter"},
        {"evaluate": "window.__pushed", "as": "pushedUrls"},
    ]
    result = run_harness(
        tmp_path,
        "discover.html",
        calls,
        fetch=fetch_routes,
        location="/discover?page=99",
        read={"byId": "project-list"},
    )
    values = result["values"]

    assert "That page doesn't exist" in values["outOfRangeHtml"]
    assert "No projects waiting for feedback yet" not in values["outOfRangeHtml"]
    assert "Go to page 1" in values["outOfRangeHtml"]
    assert values["paginationBefore"] == "none"

    assert values["pageAfter"] == 1
    assert values["pushedUrls"] == ["/discover"]
    assert values["paginationAfter"] == "flex"
    req_urls = [r["url"] for r in result["requests"]]
    assert "/api/projects/?page=99&page_size=9&track_impression=true" in req_urls
    assert "/api/projects/?page=1&page_size=9&track_impression=true" in req_urls
    assert any("First Page Project" in html for html in result["created"])


def test_discover_out_of_range_page_with_search_results_preserves_search(tmp_path):
    """An out-of-range page whose search still has matches keeps page-not-found and the filter on the way back (#931)."""
    sample_project = {
        "id": 7,
        "title": "Search Result Project",
        "description": "A project matching the search.",
        "question_text": "Is this clear?",
        "response_count": 1,
        "has_responded": False,
    }
    fetch_routes = {
        "/api/projects/?page=99&page_size=9&search=alpha": {
            "status": 200,
            "body": {"items": [], "total_pages": 2, "total": 12, "page": 99, "page_size": 9},
        },
        "/api/projects/?page=1&page_size=9&search=alpha": {
            "status": 200,
            "body": {"items": [sample_project], "total_pages": 2, "total": 12, "page": 1, "page_size": 9},
        },
    }
    calls = [
        {
            "evaluate": (
                "(function(){"
                "  window.__pushed = [];"
                "  history.pushState = function(state, title, url) {"
                "    window.__pushed.push(String(url));"
                "    var q = String(url).indexOf('?');"
                "    window.location.search = q === -1 ? '' : String(url).slice(q);"
                "  };"
                "  return true;"
                "})()"
            ),
            "as": "hooked",
        },
        {"fn": "loadProjects", "args": [99]},
        {"evaluate": "document.getElementById('project-list').innerHTML", "as": "outOfRangeHtml"},
        {"clickId": "go-to-first-page"},
        {"evaluate": "document.getElementById('project-list').innerHTML", "as": "page1Html"},
        {"evaluate": "window.__pushed", "as": "pushedUrls"},
    ]
    result = run_harness(
        tmp_path,
        "discover.html",
        calls,
        fetch=fetch_routes,
        location="/discover?page=99&search=alpha",
        read={"byId": "project-list"},
    )
    values = result["values"]

    assert "That page doesn't exist" in values["outOfRangeHtml"]
    assert values["pushedUrls"] == ["/discover?search=alpha"]
    # Project cards are appended as DOM nodes, so they show up in the captured
    # markup rather than in the #project-list innerHTML string.
    assert any("Search Result Project" in html for html in result["created"])


def test_discover_page_2_empty_search_keeps_search_empty_state(tmp_path):
    """A page > 1 whose search matches nothing keeps the search-empty copy and action (#931)."""
    fetch_routes = {
        "/api/projects/?page=2&page_size=9&search=nonexistent": {
            "status": 200,
            "body": {"items": [], "total_pages": 1, "total": 0, "page": 2, "page_size": 9},
        },
    }
    result = run_harness(
        tmp_path,
        "discover.html",
        [{"fn": "loadProjects", "args": [2]}],
        fetch=fetch_routes,
        location="/discover?page=2&search=nonexistent",
        read={"byId": "project-list"},
    )
    html = result["html"]

    assert "No projects match your search" in html
    assert "Clear search" in html
    assert "That page doesn't exist" not in html


def test_discover_page_2_hide_answered_empty_keeps_caught_up_state(tmp_path):
    """A signed-in page > 1 with every project answered keeps the hide_answered caught-up state (#931)."""
    fetch_routes = {
        "/auth/check": {"status": 200, "body": {"authenticated": True}},
        "/api/projects/?page=2&page_size=9&hide_answered=true": {
            "status": 200,
            "body": {"items": [], "total_pages": 1, "total": 0, "page": 2, "page_size": 9},
        },
    }
    result = run_harness(
        tmp_path,
        "discover.html",
        [
            {"fn": "loadProjects", "args": [2]},
            {"evaluate": "document.getElementById('project-list').innerHTML", "as": "caughtUpHtml"},
        ],
        fetch=fetch_routes,
        location="/discover?page=2&hide_answered=1",
        read={"byId": "project-list"},
    )
    html = result["values"]["caughtUpHtml"]

    assert "You're all caught up" in html
    assert "Show answered projects" in html
    assert "That page doesn't exist" not in html


def test_search_edits_replace_the_history_entry_and_navigation_pushes(tmp_path):
    """Each debounced search update pushed a history entry, so Back replayed every
    typed prefix (#959). Search edits now replace the current entry; page and
    hide-answered changes still push, so Back steps through those."""
    calls = [
        {
            "evaluate": (
                "(function(){"
                "  window.__history = [];"
                "  function record(kind) {"
                "    return function(state, title, url) {"
                "      window.__history.push([kind, String(url)]);"
                "      var q = String(url).indexOf('?');"
                "      window.location.search = q === -1 ? '' : String(url).slice(q);"
                "    };"
                "  }"
                "  history.pushState = record('push');"
                "  history.replaceState = record('replace');"
                "  isAuthenticated = true;"
                "  return true;"
                "})()"
            ),
            "as": "hooked",
        },
        {"evaluate": "setSearch('landing')", "as": "typed"},
        {"evaluate": "setSearch('landing page')", "as": "typedMore"},
        {"evaluate": "changePage(1)", "as": "nextPage"},
        {"evaluate": "setHideAnswered(true)", "as": "filtered"},
        {"evaluate": "setSearch('')", "as": "cleared"},
        {"evaluate": "window.__history", "as": "history"},
    ]
    fetch_routes = {
        "/api/projects/?": {
            "status": 200,
            "body": {"items": [], "total_pages": 3, "total": 27, "page": 1, "page_size": 9},
        },
    }
    result = run_harness(tmp_path, "discover.html", calls, fetch=fetch_routes, read={"byId": "project-list"})

    assert result["values"]["history"] == [
        ["replace", "/discover?search=landing"],
        ["replace", "/discover?search=landing+page"],
        ["push", "/discover?search=landing+page&page=2"],
        ["push", "/discover?search=landing+page&hide_answered=1"],
        ["replace", "/discover?hide_answered=1"],
    ]


def test_discover_search_analytics_privacy_and_dedup(tmp_path):
    """Discover search emits privacy-safe analytics once per distinct non-empty term."""
    capture_analytics = """
    window.__trackedCalls = [];
    window.CritiqueAnalytics = {
        trackEvent: function(name, projectId, opts) {
            window.__trackedCalls.push({ name: name, projectId: projectId, opts: opts || null });
        },
        trackPageView: function() {}
    };
    """
    fetch_routes = {
        "/api/projects/?page=1&page_size=9&search=secretterm&track_impression=true": {
            "status": 200,
            "body": {"items": [{"id": 1, "title": "P1", "question_text": "Q1?"}], "total": 1, "total_pages": 2},
        },
        "/api/projects/?page=2&page_size=9&search=secretterm&track_impression=true": {
            "status": 200,
            "body": {"items": [{"id": 2, "title": "P2", "question_text": "Q2?"}], "total": 1, "total_pages": 2},
        },
        "/api/projects/?page=1&page_size=9&search=missingterm&track_impression=true": {
            "status": 200,
            "body": {"items": [], "total": 0, "total_pages": 1},
        },
        "/api/projects/?page=1&page_size=9&track_impression=true": {
            "status": 200,
            "body": {"items": [], "total": 0, "total_pages": 1},
        },
    }
    calls = [
        {"evaluate": capture_analytics},
        {"fn": "setSearch", "args": ["secretterm"]},
        {"fn": "changePage", "args": [1]},
        {"fn": "setSearch", "args": ["missingterm"]},
        {"fn": "setSearch", "args": ["   "]},
        {"evaluate": "window.__trackedCalls", "as": "calls"},
    ]
    result = run_harness(tmp_path, "discover.html", calls, fetch=fetch_routes, read={"byId": "project-list"})
    tracked = result["values"]["calls"]
    assert tracked == [
        {"name": "discover_search_completed", "projectId": None, "opts": None},
        {"name": "discover_search_completed", "projectId": None, "opts": None},
        {"name": "discover_search_zero_results", "projectId": None, "opts": None},
    ]
