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
    payload = json.loads(proc.stdout)
    assert payload.get("errors") == [], payload.get("errors")
    return payload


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


def test_multi_word_search_highlights_every_token_in_all_fields(tmp_path):
    project = {
        "id": 45,
        "title": "Weather Forecast App",
        "description": "A mobile app for forecasts.",
        "question_text": "Is the weather app clear?",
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
        location="/discover?search=weather+app",
    )
    html = result["values"]["html"]
    assert '<mark class="search-highlight">Weather</mark> Forecast <mark class="search-highlight">App</mark>' in html
    assert 'A mobile <mark class="search-highlight">app</mark> for forecasts.' in html
    assert 'Is the <mark class="search-highlight">weather</mark> <mark class="search-highlight">app</mark> clear?' in html


def test_multi_word_highlight_normalizes_whitespace_and_case(tmp_path):
    from urllib.parse import quote

    project = {
        "id": 46,
        "title": "Weather APP",
        "description": "Forecast and weather app.",
        "question_text": "Would the APP help?",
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
        location=f"/discover?search={quote('  weather   APP  ')}",
    )
    html = result["values"]["html"]
    assert '<mark class="search-highlight">Weather</mark> <mark class="search-highlight">APP</mark>' in html
    assert 'Forecast and <mark class="search-highlight">weather</mark> <mark class="search-highlight">app</mark>.' in html
    assert 'Would the <mark class="search-highlight">APP</mark> help?' in html


def test_multi_word_highlight_does_not_nest_overlapping_tokens(tmp_path):
    project = {
        "id": 47,
        "title": "API api",
        "description": "api",
        "question_text": "ap",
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
        location="/discover?search=api+ap",
    )
    html = result["values"]["html"]
    assert '<mark class="search-highlight">API</mark> <mark class="search-highlight">api</mark>' in html
    assert '<mark class="search-highlight"><mark' not in html
    assert html.count("<mark") == html.count("</mark>") == 4


def test_multi_word_highlight_escapes_tokens_and_original_text(tmp_path):
    from urllib.parse import quote

    text = 'Use <b> & "x" safely'
    project = {
        "id": 48,
        "title": text,
        "description": text,
        "question_text": text,
        "response_count": 0,
    }
    query = '<b> & "x"'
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
    expected = (
        'Use <mark class="search-highlight">&lt;b&gt;</mark> '
        '<mark class="search-highlight">&amp;</mark> '
        '<mark class="search-highlight">&quot;x&quot;</mark> safely'
    )
    assert expected in html
    assert "<b>" not in html
    assert '<mark class="search-highlight"><mark' not in html


def test_multi_word_highlight_bounds_to_first_five_tokens(tmp_path):
    from urllib.parse import quote

    project = {
        "id": 49,
        "title": "alpha beta gamma delta epsilon zeta",
        "description": "one two three four five six",
        "question_text": "red green blue yellow purple orange",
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
        location=f"/discover?search={quote('alpha beta gamma delta epsilon zeta')}",
    )
    html = result["values"]["html"]
    assert (
        '<mark class="search-highlight">alpha</mark> '
        '<mark class="search-highlight">beta</mark> '
        '<mark class="search-highlight">gamma</mark> '
        '<mark class="search-highlight">delta</mark> '
        '<mark class="search-highlight">epsilon</mark> zeta'
    ) in html
    assert html.count("<mark") == 5


def test_whitespace_only_search_renders_no_marks(tmp_path):
    from urllib.parse import quote

    project = {
        "id": 50,
        "title": "Plain Card",
        "description": "Simple description.",
        "question_text": "Does this make sense?",
        "response_count": 0,
    }
    query = "   \t  "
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
    assert "<mark" not in html
    assert "Plain Card" in html


def test_multi_word_highlight_handles_unicode_case_fold_length_changes(tmp_path):
    from urllib.parse import quote

    project = {
        "id": 51,
        "title": "İSTANBUL APP",
        "description": "İSTANBUL APP works",
        "question_text": "Would İSTANBUL APP help?",
        "response_count": 0,
    }
    query = "İ app"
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
    expected = '<mark class="search-highlight">İ</mark>STANBUL <mark class="search-highlight">APP</mark>'
    assert html.count(expected) == 3
    assert html.count("<mark") == html.count("</mark>") == 6
    assert '<mark class="search-highlight"></mark>' not in html


def test_search_token_limit_matches_backend():
    import re

    from app.routes_projects import _MAX_SEARCH_TOKENS

    source = (FRONTEND_DIR / "discover.html").read_text(encoding="utf-8")
    matches = re.findall(r"const DISCOVER_MAX_SEARCH_TOKENS\s*=\s*(\d+)\s*;", source)
    assert matches == ["5"]
    assert int(matches[0]) == _MAX_SEARCH_TOKENS
