"""Loading UX: every placeholder resolves, and resolves to something useful.

The homepage grid, the discover list and the project page paint a skeleton
while their requests are in flight. The rules these tests hold the pages to:

* the placeholder is in the markup, announced (``aria-busy`` + an ``sr-only``
  status) rather than being a silent blank page;
* a successful response replaces it with the real content -- no skeleton left
  behind;
* a failed response replaces it with a message and a retry control, so the
  visitor is never parked behind an endless spinner;
* each critical endpoint is requested exactly once per render.

They run each page's own JavaScript inside the Node rendering harness, so what
is asserted is what the browser actually executes.

Requires ``node`` on PATH; the whole module is skipped when it is missing.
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

PROJECTS_URL = "/api/projects/?page=1&page_size=6"

PROJECT_ITEM = {
    "id": 7,
    "title": "Ship the thing",
    "description": "A short description",
    "question_text": "Is the pricing clear?",
    "response_count": 2,
    "image_url": None,
}


def run(tmp_path, page, calls, fetch=None, location="/", read=None):
    """Execute the page's scripts and return the harness result."""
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
        timeout=120,
    )
    assert proc.returncode == 0, f"harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["errors"] == [], f"page script errors: {result['errors']}"
    return result


def markup(page, marker, window=2000):
    """The source that follows `marker`, for asserting on static placeholders."""
    source = (FRONTEND_DIR / page).read_text(encoding="utf-8")
    assert marker in source, f"{marker} missing from {page}"
    return source.split(marker, 1)[1][:window]


def homepage_projects(result):
    return result["ids"]["homepage-projects"]


# ---------------------------------------------------------------------------
# Placeholders exist in the markup, before any script runs
# ---------------------------------------------------------------------------


def test_homepage_grid_starts_as_a_skeleton_with_a_live_status():
    block = markup("index.html", 'id="homepage-projects"')
    assert 'aria-busy="true"' in block
    assert block.count('class="skeleton-card"') == 3, "expected placeholder cards"
    # The skeleton is decorative; the announced state carries the meaning.
    assert 'class="sr-only" role="status"' in block
    assert "Loading projects" in block


def test_discover_list_starts_busy_with_a_live_status():
    block = markup("discover.html", 'id="project-list"', window=400)
    assert 'aria-busy="true"' in block
    status = markup("discover.html", 'id="project-list-status"', window=200)
    assert 'class="sr-only" role="status"' in status


def test_project_page_starts_with_a_skeleton_shell():
    block = markup("project_detail.html", 'id="content"', window=900)
    assert 'aria-busy="true"' in block
    assert "skeleton-detail-title" in block
    assert "skeleton-detail-block" in block
    assert "Loading project" in block


# ---------------------------------------------------------------------------
# The skeleton resolves to content
# ---------------------------------------------------------------------------


def test_homepage_skeleton_resolves_to_real_project_cards(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadHomepageProjects", "args": []}],
        fetch={PROJECTS_URL: {"status": 200, "body": {"items": [PROJECT_ITEM], "total": 1}}},
    )
    html = homepage_projects(result)
    assert "skeleton" not in html, f"placeholder survived the response: {html}"
    assert html.count("project-card") >= 1
    assert "Ship the thing" in html
    # Loading state resolved, and the resolved state is reported to AT.
    assert result["flags"]["homepage-projects"]["ariaBusy"] == "false"


def test_discover_skeleton_resolves_to_real_project_cards(tmp_path):
    result = run(
        tmp_path,
        "discover.html",
        [{"fn": "loadProjects", "args": [1]}],
        fetch={
            "/api/projects/": {
                "status": 200,
                "body": {"items": [PROJECT_ITEM], "total": 1, "page": 1, "total_pages": 1},
            }
        },
    )
    # showProjects appends the cards, so they are asserted as created nodes.
    assert any(meta["className"] == "project-card" for meta in result["createdMeta"])
    assert "Ship the thing" in result["html"]
    assert result["flags"]["project-list"]["ariaBusy"] == "false"
    assert result["flags"]["project-list"]["role"] == "list"
    assert result["flags"]["project-list"]["ariaLabel"] == "Projects asking for feedback"
    # The busy announcement is cleared with the message, not left spinning.
    assert result["ids"]["project-list-status"] == ""


# ---------------------------------------------------------------------------
# The skeleton resolves to a useful error instead of spinning forever
# ---------------------------------------------------------------------------


def test_homepage_skeleton_resolves_to_a_retryable_error(tmp_path):
    # No route configured: the request 404s, exactly like an unreachable API.
    result = run(tmp_path, "index.html", [{"fn": "loadHomepageProjects", "args": []}])

    classes = [meta["className"] for meta in result["createdMeta"]]
    assert "error-state" in classes, f"no error state was rendered: {classes}"
    retry = [
        meta
        for meta in result["createdMeta"]
        if meta["className"] == "btn btn-secondary" and meta["text"] == "Try again"
    ]
    assert retry, f"the error state offered no way out: {result['createdMeta']}"
    assert "Couldn't load projects" in result["html"]
    # Loading state still resolved: aria-busy is cleared on the failure path.
    assert result["flags"]["homepage-projects"]["ariaBusy"] == "false"

def test_homepage_skeleton_resolves_to_actionable_empty_state(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadHomepageProjects", "args": []}],
        fetch={PROJECTS_URL: {"status": 200, "body": {"items": [], "total": 0}}},
    )
    html = homepage_projects(result)
    assert "skeleton" not in html, f"placeholder survived the response: {html}"
    assert 'class="empty-state"' in html
    assert "No projects waiting for feedback yet" in html
    assert "Be the first to ask a question." in html
    assert 'href="#submit"' in html
    assert "Submit your project" in html
    assert result["flags"]["homepage-projects"]["ariaBusy"] == "false"

def test_discover_skeleton_resolves_to_a_retryable_error(tmp_path):
    result = run(tmp_path, "discover.html", [{"fn": "loadProjects", "args": [1]}])
    assert "error-state" in result["ids"]["project-list"]
    assert "Try again" in result["ids"]["project-list"]
    assert result["flags"]["project-list"]["ariaBusy"] == "false"
    assert result["ids"]["project-list-status"] == "Couldn't load projects."
    # Error state drops role=list to satisfy aria-required-children for non-card content.
    assert result["flags"]["project-list"]["role"] is None
    assert result["flags"]["project-list"]["ariaLabel"] is None


def test_discover_empty_state_drops_list_role(tmp_path):
    result = run(
        tmp_path,
        "discover.html",
        [{"fn": "loadProjects", "args": [1]}],
        fetch={
            "/api/projects/": {
                "status": 200,
                "body": {"items": [], "total": 0, "page": 1, "total_pages": 1},
            }
        },
    )
    assert "empty-state" in result["ids"]["project-list"]
    assert result["flags"]["project-list"]["role"] is None
    assert result["flags"]["project-list"]["ariaLabel"] is None
    assert result["flags"]["project-list"]["ariaBusy"] == "false"


def test_project_page_reports_an_error_when_the_project_fails_to_load(tmp_path):
    result = run(
        tmp_path,
        "project_detail.html",
        [{"fn": "loadProject", "args": []}],
        location="/project/7",
    )
    classes = [meta["className"] for meta in result["createdMeta"]]
    assert "error-state" in classes, f"no error state was rendered: {classes}"
    assert any(meta["text"] == "Try again" for meta in result["createdMeta"])
    assert result["flags"]["content"]["ariaBusy"] == "false"


def test_loading_state_never_resolves_by_staying_on_a_spinner(tmp_path):
    """A failed request must clear aria-busy on every loading region."""
    for page, calls in (
        ("index.html", [{"fn": "loadHomepageProjects", "args": []}]),
        ("discover.html", [{"fn": "loadProjects", "args": [1]}]),
        ("project_detail.html", [{"fn": "loadProject", "args": []}]),
    ):
        location = "/project/7" if page == "project_detail.html" else "/"
        result = run(tmp_path, page, calls, location=location)
        busy_ids = [
            element_id
            for element_id, flag in result["flags"].items()
            if flag["ariaBusy"] == "true"
        ]
        assert busy_ids == [], f"{page} left {busy_ids} marked busy after a failure"


def test_social_proof_placeholder_resolves_to_real_avatars(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadSocialProof", "args": []}],
        fetch={
            "/api/stats": {
                "status": 200,
                "body": {
                    "total_builders": 2,
                    "total_projects": 1,
                    "builders": [
                        {"username": "alice", "avatar_url": "https://avatars.githubusercontent.com/u/1?v=4"},
                    ],
                },
            }
        },
    )
    assert result["flags"]["social-proof"]["ariaBusy"] == "false"
    assert result["flags"]["social-proof"]["display"] == "flex"
    assert 'src="https://avatars.githubusercontent.com/u/1?v=4"' in result["ids"]["avatar-stack"]


def test_social_proof_placeholder_is_hidden_when_stats_fail(tmp_path):
    """No social proof may be invented: failure hides the row, it does not spin."""
    result = run(tmp_path, "index.html", [{"fn": "loadSocialProof", "args": []}])
    assert result["flags"]["social-proof"]["ariaBusy"] == "false"
    assert result["flags"]["social-proof"]["display"] == "none"


def test_homepage_real_activity_reflects_global_stats(tmp_path):
    """The homepage stats strip reflects platform-wide totals from /api/stats,
    never the page-scoped project count from /api/projects/?page=1&page_size=6."""
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadSocialProof", "args": []}],
        fetch={
            "/api/stats": {
                "status": 200,
                "body": {
                    "total_builders": 5,
                    "total_projects": 12,
                    "total_questions": 10,
                    "total_responses": 45,
                    "builders": [],
                },
            }
        },
    )
    assert result["ids"]["stat-projects"] == "12"
    assert result["ids"]["stat-questions"] == "10"
    assert result["ids"]["stat-responses"] == "45"
    assert result["flags"]["real-activity"]["display"] == "grid"


def test_homepage_real_activity_hidden_when_zero_projects(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadSocialProof", "args": []}],
        fetch={
            "/api/stats": {
                "status": 200,
                "body": {
                    "total_builders": 0,
                    "total_projects": 0,
                    "total_questions": 0,
                    "total_responses": 0,
                    "builders": [],
                },
            }
        },
    )
    assert result["flags"]["real-activity"]["display"] == "none"


# ---------------------------------------------------------------------------
# No duplicated critical requests
# ---------------------------------------------------------------------------


def test_critical_endpoints_are_requested_once_per_render(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [
            {"fn": "loadSocialProof", "args": []},
            {"fn": "loadHomepageProjects", "args": []},
            {"fn": "checkAuth", "args": []},
        ],
        fetch={
            "/api/stats": {
                "status": 200,
                "body": {"total_builders": 1, "total_projects": 1, "builders": []},
            },
            PROJECTS_URL: {"status": 200, "body": {"items": [PROJECT_ITEM], "total": 1}},
        },
    )
    urls = [request["url"] for request in result["requests"]]
    for endpoint in ("/api/stats", PROJECTS_URL, "/auth/check"):
        assert urls.count(endpoint) == 1, f"{endpoint} requested {urls.count(endpoint)}x: {urls}"
    duplicates = {url for url in urls if urls.count(url) > 1}
    assert duplicates == set(), f"duplicated requests: {sorted(duplicates)}"


def test_discover_requests_the_list_once_per_render(tmp_path):
    result = run(
        tmp_path,
        "discover.html",
        [{"fn": "loadProjects", "args": [1]}],
        fetch={
            "/api/projects/": {
                "status": 200,
                "body": {"items": [PROJECT_ITEM], "total": 1, "page": 1, "total_pages": 1},
            }
        },
    )
    list_requests = [r for r in result["requests"] if "/api/projects/" in r["url"]]
    assert len(list_requests) == 1, f"list fetched {len(list_requests)}x: {result['requests']}"

# ---------------------------------------------------------------------------
# Homepage fetches retry transient failures with bounded backoff
# ---------------------------------------------------------------------------

# The page loads once on its own while the harness sets up, which consumes
# three failing responses (the retry bound); the explicit call that follows
# then starts from the responses listed after them.
SETUP_FAILURES = [{"status": 503, "body": {}}] * 3

def _count(result, needle):
    return sum(1 for r in result["requests"] if needle in r["url"])

def test_homepage_projects_retry_transient_failure_then_render(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadHomepageProjects", "args": []}],
        fetch={PROJECTS_URL: SETUP_FAILURES + [
            {"status": 503, "body": {}},
            {"networkError": True},
            {"status": 200, "body": {"items": [PROJECT_ITEM]}},
        ]},
    )
    assert _count(result, "/api/projects/") == 3
    assert "Ship the thing" in result["ids"]["homepage-projects"]
    assert "error-state" not in result["ids"]["homepage-projects"]

def test_homepage_projects_retries_are_bounded_then_error_and_retry_recovers(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [
            {"fn": "loadHomepageProjects", "args": []},
            {"clickCreatedContaining": "Try again"},
        ],
        fetch={PROJECTS_URL: SETUP_FAILURES + SETUP_FAILURES + [
            {"status": 200, "body": {"items": [PROJECT_ITEM]}},
        ]},
    )
    # 3 bounded attempts, then exactly one more from the click; no extras.
    assert _count(result, "/api/projects/") == 4
    assert "Ship the thing" in result["ids"]["homepage-projects"]
    assert "error-state" not in result["ids"]["homepage-projects"]
    assert result["flags"]["homepage-projects"]["ariaBusy"] == "false"

def test_homepage_projects_exhausted_retries_show_error_state(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadHomepageProjects", "args": []}],
        fetch={PROJECTS_URL: {"status": 503, "body": {}}},
    )
    assert _count(result, "/api/projects/") == 3
    assert "Couldn't load projects" in result["html"]
    assert any(m["text"] == "Try again" for m in result["createdMeta"])

def test_homepage_projects_client_error_is_not_retried(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadHomepageProjects", "args": []}],
        fetch={PROJECTS_URL: {"status": 404, "body": {}}},
    )
    assert _count(result, "/api/projects/") == 1
    assert "Couldn't load projects" in result["html"]

def test_homepage_stats_retry_transient_failure_then_render(tmp_path):
    body = {"total_builders": 2, "total_projects": 5, "builders": []}
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadSocialProof", "args": []}],
        fetch={"/api/stats": SETUP_FAILURES + [
            {"status": 500, "body": {}},
            {"status": 200, "body": body},
        ]},
    )
    assert _count(result, "/api/stats") == 2
    assert result["flags"]["social-proof"]["display"] == "flex"
    assert "Join 2 members" in result["ids"]["social-proof-text"]

def test_homepage_stats_retries_are_bounded_and_show_no_counts(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [{"fn": "loadSocialProof", "args": []}],
        fetch={"/api/stats": {"status": 503, "body": {}}},
    )
    assert _count(result, "/api/stats") == 3
    assert result["flags"]["social-proof"]["display"] == "none"
    assert result["flags"]["social-proof"]["ariaBusy"] == "false"
