"""Frontend render tests for the copyable README badge snippet on My Projects.

Exercises the real inline JavaScript of ``my_projects.html`` through the shared
Node render harness, covering markup, keyboard accessibility, clipboard copy,
failure fallback, title updates, and XSS escaping.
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
TEST_ORIGIN = "http://testserver"

PROJECTS = [
    {
        "id": 1,
        "title": "Weather App",
        "description": "A tiny forecast app",
        "response_count": 0,
        "unread_count": 0,
        "image_url": None,
    },
    {
        "id": 2,
        "title": 'Notes "CLI" <script>alert(1)</script>',
        "description": "Plain-text notes",
        "response_count": 3,
        "unread_count": 2,
        "image_url": None,
    },
]


def run_harness(
    tmp_path,
    calls,
    fetch=None,
    location="/my-projects",
    clipboard=True,
    clipboard_reject=False,
):
    scenario = {
        "page": (FRONTEND_DIR / "my_projects.html").as_posix(),
        "calls": calls,
        "read": {"byId": "content"},
        "fetch": fetch
        or {
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": PROJECTS,
            }
        },
        "location": location,
        "clipboard": clipboard,
        "clipboardReject": clipboard_reject,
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


def test_cards_render_copy_badge_button_hint_and_hidden_fallback(tmp_path):
    result = run_harness(tmp_path, [{"fn": "loadProjects", "args": []}])
    html = result["html"]

    assert html.count('class="btn btn-ghost copy-badge-btn"') == 2
    assert (
        '<button type="button" id="copy-badge-1" '
        'data-project="1" class="btn btn-ghost copy-badge-btn" '
        'aria-label="Copy badge snippet: Weather App" '
        'aria-describedby="badge-hint-1">Copy badge</button>'
    ) in html
    assert (
        '<span class="badge-hint" id="badge-hint-1">'
        "Embed a live response-count badge in your README.</span>"
    ) in html

    expected_snippet_1 = f"[![Critique]({TEST_ORIGIN}/badge/1.svg)]({TEST_ORIGIN}/project/1)"
    assert f'id="badge-fallback-1" hidden' in html
    assert f'id="badge-snippet-1" value="{expected_snippet_1}" readonly' in html

    # XSS safety: title with quotes and script tags is escaped in aria-label.
    assert (
        'aria-label="Copy badge snippet: Notes &quot;CLI&quot; '
        '&lt;script&gt;alert(1)&lt;/script&gt;"'
    ) in html
    assert "<script>alert(1)</script>" not in html


def test_copy_badge_copies_markdown_snippet_and_shows_success_toast(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": (
                    "copyProjectBadge(document.getElementById('copy-badge-2'))"
                ),
                "as": "copied",
            },
            {
                "evaluate": (
                    "document.getElementById('badge-fallback-2').hasAttribute('hidden')"
                ),
                "as": "fallback_hidden",
            },
        ],
    )

    expected = f"[![Critique]({TEST_ORIGIN}/badge/2.svg)]({TEST_ORIGIN}/project/2)"
    assert result["values"]["copied"] is True
    assert result["clipboard"] == [expected]
    assert result["values"]["fallback_hidden"] is True
    assert any(
        t.get("message") == "Badge snippet copied" and t.get("type") == "success"
        for t in result["toasts"]
    )


def test_copy_badge_shows_readable_fallback_when_clipboard_fails(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": (
                    "copyProjectBadge(document.getElementById('copy-badge-2'))"
                ),
                "as": "copied",
            },
            {
                "evaluate": (
                    "document.getElementById('badge-fallback-2').hasAttribute('hidden')"
                ),
                "as": "fallback_hidden",
            },
            {
                "evaluate": "document.getElementById('badge-snippet-2').value",
                "as": "fallback_value",
            },
        ],
        clipboard_reject=True,
    )

    expected = f"[![Critique]({TEST_ORIGIN}/badge/2.svg)]({TEST_ORIGIN}/project/2)"
    assert result["values"]["copied"] is False
    assert result["values"]["fallback_hidden"] is False
    assert result["values"]["fallback_value"] == expected
    assert result["focused"]["id"] == "badge-snippet-2"
    assert any(t.get("type") == "error" for t in result["toasts"])


def test_copy_badge_works_with_canonical_production_origin(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"evaluate": "window.location.origin = 'https://critique.page'; 'set'"},
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": (
                    "copyProjectBadge(document.getElementById('copy-badge-1'))"
                ),
                "as": "copied",
            },
        ],
    )

    expected = (
        "[![Critique](https://critique.page/badge/1.svg)]"
        "(https://critique.page/project/1)"
    )
    assert result["values"]["copied"] is True
    assert result["clipboard"] == [expected]


def test_apply_project_title_updates_copy_badge_aria_label(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": (
                    "applyProjectTitle(1, 'Renamed Weather');"
                    "document.getElementById('copy-badge-1').getAttribute('aria-label')"
                ),
                "as": "label",
            },
        ],
    )

    assert result["values"]["label"] == "Copy badge snippet: Renamed Weather"


def test_invalid_project_id_produces_empty_badge_snippet(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {
                "evaluate": "projectBadgeSnippet('1\" onmouseover=\"alert(1)')",
                "as": "parsed",
            },
            {
                "evaluate": "projectBadgeSnippet('not-an-id')",
                "as": "non_numeric",
            },
        ],
    )

    # parseInt strips any trailing payload; non-numeric yields empty string.
    assert result["values"]["parsed"] == (
        f"[![Critique]({TEST_ORIGIN}/badge/1.svg)]({TEST_ORIGIN}/project/1)"
    )
    assert result["values"]["non_numeric"] == ""
