"""Frontend render tests for the My Projects page states.

Covers the distinct states ``loadProjects()`` can render on ``my_projects.html``:
the loading skeletons, the "No projects yet" empty state, the load-error retry
state, and a populated card grid. A regression in any of them was previously
only catchable by looking at the page.

The tests use the shared Node render harness (``frontend_render_harness.js``)
rather than a new mechanism, and assert on the markup the page actually renders.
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

MY_PROJECTS_ENDPOINT = "/api/projects/my/list"


def test_my_projects_status_is_outside_content():
    source = (FRONTEND_DIR / "my_projects.html").read_text(encoding="utf-8")

    assert (
        '        </div>\n'
        '        <p id="my-projects-status" class="sr-only" role="status" aria-live="polite"></p>\n'
        '    </main>'
    ) in source
    assert '<div id="content" aria-busy="true">' in source
    assert '<div id="content" role="status">' not in source


def run_harness(tmp_path, calls, fetch=None, location="/my-projects", read=None):
    """Execute my_projects.html scripts inside the Node render harness."""
    scenario = {
        "page": (FRONTEND_DIR / "my_projects.html").as_posix(),
        "calls": calls,
        "read": read or {"byId": "content"},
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


def test_my_projects_renders_loading_skeleton_while_pending(tmp_path):
    """While the request is in flight, the page shows skeleton cards.

    The loader is started without awaiting it (``void loadProjects()``) so the
    pending request stays in flight and the busy placeholder can be observed;
    awaiting it would block on a promise that never settles.
    """
    result = run_harness(
        tmp_path,
        [
            {"evaluate": "void loadProjects()"},
            {
                "evaluate": "document.getElementById('my-projects-status').textContent",
                "as": "status",
            },
        ],
        fetch={MY_PROJECTS_ENDPOINT: {"pending": True}},
    )
    html = result.get("html", "")

    # The busy placeholder is a grid of skeleton cards, hidden from a11y tree
    # so screen readers are not told about decorative placeholders.
    assert "projects-grid" in html
    assert "skeleton-card" in html
    assert 'aria-hidden="true"' in html
    assert result["values"]["status"] == "Loading projects..."


def test_my_projects_empty_state_offers_a_call_to_action(tmp_path):
    """An empty project list renders guidance and a submit CTA."""
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": "document.getElementById('my-projects-status').textContent",
                "as": "status",
            },
        ],
        fetch={MY_PROJECTS_ENDPOINT: {"status": 200, "body": []}},
    )
    html = result.get("html", "")

    assert "No projects yet" in html
    assert "Share something you have built" in html
    # Call to action that leads to the project submission form.
    assert 'href="/#submit"' in html
    assert "Submit your first project" in html
    assert result["values"]["status"] == "No projects yet."


@pytest.mark.parametrize(
    "failure, error_message",
    [
        ({"status": 500, "body": {"detail": "boom"}}, "Could not load projects"),
        ({"networkError": True}, "Connection problem"),
    ],
)
def test_my_projects_load_error_offers_a_retry(tmp_path, failure, error_message):
    """A failed load renders an alert with a working retry button."""
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": "document.getElementById('my-projects-status').textContent",
                "as": "status",
            },
        ],
        fetch={MY_PROJECTS_ENDPOINT: failure},
    )
    html = result.get("html", "")

    assert error_message in html
    # The visible error stays an alert with a retry. The polite status carries
    # a short version of the same failure, not the markup of the error block.
    assert 'role="alert"' in html
    assert "Try again" in html
    assert "loadProjects()" in html
    assert result["values"]["status"] == error_message + "."


def test_my_projects_populated_grid_lists_cards_with_actions(tmp_path):
    """A populated list renders one card per project with the expected actions."""
    projects = [
        {
            "id": 1,
            "title": "Weather App",
            "description": "A tiny forecast app",
            "response_count": 0,
            "image_url": None,
        },
        {
            "id": 2,
            "title": "Notes CLI",
            "description": "Plain-text notes",
            "response_count": 3,
            "image_url": None,
        },
    ]
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": "document.getElementById('my-projects-status').textContent",
                "as": "status",
            },
        ],
        fetch={MY_PROJECTS_ENDPOINT: {"status": 200, "body": projects}},
    )
    html = result.get("html", "")

    # One card per project, with its title.
    assert html.count('class="project-card"') == 2
    assert "Weather App" in html
    assert "Notes CLI" in html

    # Response counts are shown as a human label, singular vs plural.
    assert "No responses yet" in html
    assert "3 responses" in html

    # Each card links to the project and its feedback, plus share/delete.
    assert 'href="/project/1"' in html
    assert 'href="/project/2/results"' in html
    assert "View project" in html
    assert "View feedback" in html
    # A project with no responses does not link to an empty results page.
    assert 'href="/project/1/results"' not in html
    assert "toggleShare(this)" in html
    assert "deleteProject(2, this)" in html

    # Each card action has an accessible name that includes its project title.
    assert 'aria-label="View project: Weather App"' in html
    assert 'aria-label="View feedback: Notes CLI"' in html

    # Zero-response card: Share is the visible primary action and View project
    # is the secondary navigation action.
    assert (
        '<button type="button" id="share-toggle-1" onclick="toggleShare(this)" '
        'data-project="1" data-title="Weather App" aria-expanded="false" '
        'aria-controls="share-row-1" class="btn btn-primary share-trigger" '
        'aria-label="Share: Weather App">Share</button>'
    ) in html
    assert (
        '<a href="/project/1" class="btn btn-secondary view-project" '
        'aria-label="View project: Weather App">View project</a>'
    ) in html

    # Cards with responses keep View feedback as the primary action and View
    # project as the secondary one.
    assert (
        '<a href="/project/2/results" class="btn btn-primary view-feedback" '
        'aria-label="View feedback: Notes CLI">View feedback</a>'
    ) in html
    assert (
        '<a href="/project/2" class="btn btn-ghost view-project" '
        'aria-label="View project: Notes CLI">View project</a>'
    ) in html

    # A project with responses shows Share, View feedback, and View project.
    assert 'aria-label="Share: Notes CLI"' in html
    assert 'share-toggle-2' in html

    # The menu itself is a real ARIA menu behind an ellipsis trigger.
    assert 'aria-haspopup="menu"' in html
    assert 'aria-label="More actions: Weather App"' in html
    assert 'aria-label="More actions: Notes CLI"' in html
    assert html.count('role="menu"') == 2
    assert html.count('role="menuitem"') == 6
    assert 'onclick="openTitleEditor(2)"' in html
    assert 'onclick="cancelTitleEdit(2)"' in html
    assert 'onsubmit="saveProjectTitle(event, 2)"' in html
    assert 'aria-label="Edit title: Notes CLI"' in html
    assert 'onclick="openDescriptionEditor(2)"' in html
    assert 'onclick="cancelDescriptionEdit(2)"' in html
    assert 'onsubmit="saveProjectDescription(event, 2)"' in html
    assert 'aria-label="Edit description: Notes CLI"' in html
    assert 'aria-label="Delete Notes CLI"' in html
    # Delete stays visually separated from ordinary actions.
    assert 'class="card-menu-item card-menu-item-danger menu-delete"' in html
    assert result["values"]["status"] == "Loaded 2 projects."


def test_my_projects_loaded_count_uses_singular_wording(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": "document.getElementById('my-projects-status').textContent",
                "as": "status",
            },
        ],
        fetch={
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [{"id": 1, "title": "Weather App"}],
            }
        },
    )

    assert result["values"]["status"] == "Loaded 1 project."


# Confirms the delete straight away and records how the modal was closed, so
# the 401 branch of deleteProject() runs without a real confirm dialog.
CONFIRM_IMMEDIATELY = {
    "evaluate": (
        "var modalOutcome = [];"
        "CritiqueUI.showConfirmModal = function(options) {"
        "  options.onConfirm("
        "    function() { modalOutcome.push('success'); },"
        "    function() { modalOutcome.push('fail'); }"
        "  );"
        "};"
        "true"
    )
}
WAIT_FOR_DELETE = {"evaluate": "new Promise(function(resolve) { setTimeout(resolve, 0); })"}

# The sign-in prompt is built with appendChild, which the harness does not
# serialize into innerHTML, so read #content back as class, children and link.
READ_CONTENT = {
    "evaluate": (
        "(function() {"
        "  var el = document.getElementById('content');"
        "  var link = el.querySelector('a');"
        "  return JSON.stringify({"
        "    className: el.className,"
        "    children: el.children.map(function(c) {"
        "      return [c.tagName, c.className, c.textContent];"
        "    }),"
        "    href: link ? String(link.href) : null"
        "  });"
        "})()"
    ),
    "as": "content",
}


def test_my_projects_delete_with_expired_session_shows_sign_in_prompt(tmp_path):
    """A 401 on delete closes the modal and swaps the list for the sign-in prompt."""
    result = run_harness(
        tmp_path,
        [
            CONFIRM_IMMEDIATELY,
            {"fn": "deleteProject", "args": [7, None]},
            WAIT_FOR_DELETE,
            {"evaluate": "modalOutcome.join(',')", "as": "modal"},
            READ_CONTENT,
        ],
        fetch={"/api/projects/7": {"status": 401, "body": {}}},
    )
    content = json.loads(result["values"]["content"])

    # The modal is closed (success), not left open for a retry (fail).
    assert result["values"]["modal"] == "success"
    assert {
        "message": "Session expired. Please sign in again.",
        "type": "error",
    } in result["toasts"]

    # The list area in #content now holds the sign-in prompt.
    assert content["className"] == "login-prompt"
    texts = [text for _tag, _cls, text in content["children"]]
    assert "Sign in required" in texts
    assert "Sign in to see and manage your projects." in texts
    assert content["href"] == "/auth/login?return_to=%2Fmy-projects"

    # It is the same prompt loadProjects() renders for a 401.
    load_result = run_harness(
        tmp_path,
        [{"fn": "loadProjects", "args": []}, READ_CONTENT],
        fetch={MY_PROJECTS_ENDPOINT: {"status": 401, "body": {}}},
    )
    assert content == json.loads(load_result["values"]["content"])


def test_my_projects_timeout_shows_retry_and_recovers(tmp_path):
    """A timed-out load shows an actionable timeout state and recovers on retry."""
    setup_timeout_stub = """
    window.__timeoutAttempts = 0;
    window.CritiqueUI.fetchWithTimeout = function(url) {
        window.__timeoutAttempts += 1;
        if (window.__timeoutAttempts === 1) {
            var err = new Error('Request timed out');
            err.name = 'AbortError';
            err.isTimeout = true;
            return Promise.reject(err);
        }
        return Promise.resolve({
            ok: true,
            status: 200,
            json: function() { return Promise.resolve([]); }
        });
    };
    """
    result = run_harness(
        tmp_path,
        [
            {"evaluate": setup_timeout_stub},
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": "document.getElementById('content').innerHTML",
                "as": "timeout_html",
            },
            {
                "evaluate": "document.getElementById('my-projects-status').textContent",
                "as": "timeout_status",
            },
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": "document.getElementById('content').innerHTML",
                "as": "retry_html",
            },
            {
                "evaluate": "window.__timeoutAttempts",
                "as": "attempts",
            },
        ],
    )
    assert "Taking too long" in result["values"]["timeout_html"]
    assert "Try again" in result["values"]["timeout_html"]
    assert result["values"]["timeout_status"] == "Taking too long to load."
    assert "No projects yet" in result["values"]["retry_html"]
    assert result["values"]["attempts"] == 2


def test_real_fetch_with_timeout_aborts_and_tags_error(tmp_path):
    """Real CritiqueUI.fetchWithTimeout aborts via AbortController and sets isTimeout."""
    setup_real_abort = """
    window.__aborted = false;
    globalThis.AbortController = function() {
        this.signal = { aborted: false };
        var self = this;
        this.abort = function() {
            self.signal.aborted = true;
            window.__aborted = true;
        };
    };
    var origSetTimeout = globalThis.setTimeout;
    globalThis.setTimeout = function(fn, ms) {
        if (ms === 10000) {
            fn();
            return 1;
        }
        return origSetTimeout(fn, ms);
    };
    globalThis.fetch = function(url, opts) {
        if (opts && opts.signal && opts.signal.aborted) {
            var e = new Error('The operation was aborted');
            e.name = 'AbortError';
            return Promise.reject(e);
        }
        return Promise.resolve({ ok: true, status: 200, json: function() { return Promise.resolve([]); } });
    };
    window.__caught = null;
    """
    result = run_harness(
        tmp_path,
        [
            {"evaluate": setup_real_abort},
            {
                "evaluate": "window.CritiqueUI.fetchWithTimeout('/api/projects/my/list').catch(function(e) { window.__caught = { name: e.name, isTimeout: e.isTimeout }; })"
            },
            {"evaluate": "window.__aborted", "as": "aborted"},
            {"evaluate": "window.__caught", "as": "caught"},
        ],
    )
    assert result["values"]["aborted"] is True
    assert result["values"]["caught"] == {"name": "AbortError", "isTimeout": True}


def test_real_fetch_with_timeout_aborts_stalled_body(tmp_path):
    """Real CritiqueUI.fetchWithTimeout aborts when headers arrive but body stalls."""
    setup_stalled_body = """
    window.__aborted = false;
    globalThis.AbortController = function() {
        this.signal = { aborted: false };
        var self = this;
        this.abort = function() {
            self.signal.aborted = true;
            window.__aborted = true;
        };
    };
    var origSetTimeout = globalThis.setTimeout;
    var origClearTimeout = globalThis.clearTimeout;
    window.__timerFn = null;
    window.__timerCleared = false;
    globalThis.setTimeout = function(fn, ms) {
        if (ms === 10000) {
            window.__timerFn = fn;
            return 9991;
        }
        return origSetTimeout(fn, ms);
    };
    globalThis.clearTimeout = function(id) {
        if (id === 9991) {
            window.__timerFn = null;
            window.__timerCleared = true;
            return;
        }
        return origClearTimeout(id);
    };
    globalThis.fetch = function() {
        return Promise.resolve({
            ok: true,
            status: 200,
            json: function() { return new Promise(function() {}); }
        });
    };
    window.__bodyCaught = null;
    """
    result = run_harness(
        tmp_path,
        [
            {"evaluate": setup_stalled_body},
            {
                "evaluate": "window.CritiqueUI.fetchWithTimeout('/api/projects/my/list').then(function(r) { var p = r.json().catch(function(e) { window.__bodyCaught = { name: e.name, isTimeout: e.isTimeout }; }); window.__timerClearedBeforeFire = window.__timerCleared; if (window.__timerFn) window.__timerFn(); return p; })"
            },
            {"evaluate": "window.__timerClearedBeforeFire", "as": "cleared_before_fire"},
            {"evaluate": "window.__aborted", "as": "aborted"},
            {"evaluate": "window.__bodyCaught", "as": "caught"},
        ],
    )
    assert result["values"]["cleared_before_fire"] is False
    assert result["values"]["aborted"] is True
    assert result["values"]["caught"] == {"name": "AbortError", "isTimeout": True}

