"""Frontend render tests for discover's browser-history behaviour (#959).

Typing in the search box is an in-place update, so it must overwrite the current
history entry with ``history.replaceState``. Paging is a real navigation step and
must still use ``history.pushState``, so Back returns to the previous feed state
instead of replaying query prefixes.

The harness's default history stubs are no-ops, so each test installs recording
versions before exercising the page.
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


RECORD_HISTORY = (
    "(function(){"
    "  window.__pushed = [];"
    "  window.__replaced = [];"
    "  history.pushState = function(state, title, url) {"
    "    window.__pushed.push(String(url));"
    "    var q = String(url).indexOf('?');"
    "    window.location.search = q === -1 ? '' : String(url).slice(q);"
    "  };"
    "  history.replaceState = function(state, title, url) {"
    "    window.__replaced.push(String(url));"
    "    var q = String(url).indexOf('?');"
    "    window.location.search = q === -1 ? '' : String(url).slice(q);"
    "  };"
    "  return true;"
    "})()"
)

PROJECTS_PAGE_1 = {
    "status": 200,
    "body": {"items": [], "total_pages": 3, "total": 24, "page": 1, "page_size": 9},
}
PROJECTS_PAGE_2 = {
    "status": 200,
    "body": {"items": [], "total_pages": 3, "total": 24, "page": 2, "page_size": 9},
}


def test_a_search_replaces_the_history_entry_instead_of_adding_one(tmp_path):
    result = run_harness(
        tmp_path,
        "discover.html",
        [
            {"evaluate": RECORD_HISTORY, "as": "hooked"},
            {"fn": "setSearch", "args": ["landing page"]},
            {"evaluate": "window.__pushed", "as": "pushed"},
            {"evaluate": "window.__replaced", "as": "replaced"},
        ],
        fetch={
            "/api/projects/?page=1&page_size=9&search=landing%20page": PROJECTS_PAGE_1,
            "/api/projects/?page=1&page_size=9&search=landing+page": PROJECTS_PAGE_1,
        },
        read={"byId": "project-list"},
    )
    values = result["values"]

    assert values["pushed"] == [], "a search must not add a history entry"
    assert values["replaced"], "a search must replace the current history entry"
    assert "search=landing" in values["replaced"][-1]


def test_clearing_the_search_also_replaces_the_entry(tmp_path):
    result = run_harness(
        tmp_path,
        "discover.html",
        [
            {"evaluate": RECORD_HISTORY, "as": "hooked"},
            {"fn": "setSearch", "args": [""]},
            {"evaluate": "window.__pushed", "as": "pushed"},
            {"evaluate": "window.__replaced", "as": "replaced"},
        ],
        fetch={"/api/projects/?page=1&page_size=9": PROJECTS_PAGE_1},
        location="/discover?search=landing",
        read={"byId": "project-list"},
    )
    values = result["values"]

    assert values["pushed"] == []
    assert values["replaced"] == ["/discover"], "clearing must drop ?search without a new entry"


def test_paging_still_pushes_a_history_entry(tmp_path):
    result = run_harness(
        tmp_path,
        "discover.html",
        [
            {"evaluate": RECORD_HISTORY, "as": "hooked"},
            {"fn": "loadProjects", "args": [1]},
            {"fn": "changePage", "args": [1]},
            {"evaluate": "window.__pushed", "as": "pushed"},
            {"evaluate": "window.__replaced", "as": "replaced"},
        ],
        fetch={
            "/api/projects/?page=1&page_size=9": PROJECTS_PAGE_1,
            "/api/projects/?page=2&page_size=9": PROJECTS_PAGE_2,
        },
        read={"byId": "project-list"},
    )
    values = result["values"]

    assert values["replaced"] == [], "paging must not replace the entry"
    assert values["pushed"] == ["/discover?page=2"]
