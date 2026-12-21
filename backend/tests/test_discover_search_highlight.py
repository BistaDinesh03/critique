"""Frontend render tests for Discover search term highlighting."""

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


def run_harness(tmp_path, calls, location="/discover"):
    scenario = {
        "page": (FRONTEND_DIR / "discover.html").as_posix(),
        "calls": calls,
        "read": {"created": True},
        "fetch": {},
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
    assert proc.returncode == 0, f"Harness failed: {proc.stderr}\n{proc.stdout}"
    return json.loads(proc.stdout)


def test_search_highlights_title_description_and_question(tmp_path):
    project = {
        "id": 42,
        "title": "API Tester",
        "description": "Fast api client for local endpoints.",
        "question_text": "Is the API flow clear?",
        "response_count": 1,
    }
    result = run_harness(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[project]]},
            {
                "evaluate": "document.getElementById('project-list').children.map(function(c) { return c.innerHTML; }).join('')",
                "as": "html",
            },
        ],
        location="/discover?search=api",
    )
    html = result["values"]["html"]
    assert '<mark class="search-highlight">API</mark> Tester' in html
    assert 'Fast <mark class="search-highlight">api</mark> client' in html
    assert 'Is the <mark class="search-highlight">API</mark> flow clear?' in html


def test_no_search_term_renders_no_marks(tmp_path):
    project = {
        "id": 43,
        "title": "Plain Card",
        "description": "Simple description.",
        "question_text": "Does this make sense?",
        "response_count": 0,
    }
    result = run_harness(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[project]]},
            {
                "evaluate": "document.getElementById('project-list').children.map(function(c) { return c.innerHTML; }).join('')",
                "as": "html",
            },
        ],
        location="/discover",
    )
    html = result["values"]["html"]
    assert "<mark" not in html
    assert "Plain Card" in html


@pytest.mark.parametrize(
    "query,text,expected_escaped",
    [
        ("<script>", "Use <script> safely", "&lt;script&gt;"),
        ("&", "Fast & clean", "&amp;"),
        ('"', 'Say "hello"', "&quot;"),
        (".*+?([\\", "Match .*+?([\\ literally", ".*+?([\\"),
    ],
)
def test_special_chars_and_xss_are_escaped(tmp_path, query, text, expected_escaped):
    project = {
        "id": 44,
        "title": text,
        "description": text,
        "question_text": text,
        "response_count": 0,
    }
    from urllib.parse import quote

    result = run_harness(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[project]]},
            {
                "evaluate": "document.getElementById('project-list').children.map(function(c) { return c.innerHTML; }).join('')",
                "as": "html",
            },
        ],
        location=f"/discover?search={quote(query)}",
    )
    html = result["values"]["html"]
    assert "<script>" not in html
    assert f'<mark class="search-highlight">{expected_escaped}</mark>' in html
