"""Frontend render tests for the project-detail Discover breadcrumb (#960).

Discover stores the feed URL the visitor came from when a card is opened, and the
project-detail breadcrumb returns to it, search and filters included. A direct
visit has no stored context, so the link stays a plain ``/discover``.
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

PROJECT_NOT_FOUND = {"status": 404, "body": {"detail": "not found"}}


def run_harness(tmp_path, page, calls, fetch=None, location="/project/1", session=None, read=None):
    scenario = {
        "page": (FRONTEND_DIR / page).as_posix(),
        "calls": calls,
        "read": read or {"created": True},
        "fetch": fetch or {"/api/projects/1": PROJECT_NOT_FOUND},
        "location": location,
    }
    if session is not None:
        scenario["sessionStorage"] = session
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


HREF = "document.getElementById('breadcrumb-discover').getAttribute('href')"


def test_the_breadcrumb_returns_to_the_stored_feed_url(tmp_path):
    result = run_harness(
        tmp_path,
        "project_detail.html",
        [{"evaluate": HREF, "as": "href"}],
        session={"critique_discover_return": "/discover?search=landing&page=2&hide_answered=1"},
    )

    assert result["values"]["href"] == "/discover?search=landing&page=2&hide_answered=1"


def test_a_direct_visit_keeps_the_plain_discover_link(tmp_path):
    # The markup carries href="/discover"; the script must leave it alone. The harness does not keep
    # markup attributes in getAttribute, so "not set by the script" is what can be read here, and the
    # markup itself is checked in the last test.
    result = run_harness(tmp_path, "project_detail.html", [{"evaluate": HREF, "as": "href"}])

    assert result["values"].get("href") is None


def test_a_stored_value_that_is_not_discover_is_ignored(tmp_path):
    result = run_harness(
        tmp_path,
        "project_detail.html",
        [{"evaluate": HREF, "as": "href"}],
        session={"critique_discover_return": "/admin?search=landing"},
    )

    assert result["values"].get("href") is None


def test_the_breadcrumb_markup_points_at_discover():
    html = (FRONTEND_DIR / "project_detail.html").read_text(encoding="utf-8")

    assert '<a id="breadcrumb-discover" href="/discover">Discover</a>' in html
    assert "critique_discover_return" in html
