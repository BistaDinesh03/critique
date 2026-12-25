"""Phase 3 Product Growth & Conversion regression tests.

These cover the conversion-focused copy and ordering changes:
- landing and discover make guest feedback and maker value explicit;
- project detail surfaces the maker's question before the screenshot while
  keeping the screenshot before the feedback form;
- the visitor feedback form states no account is needed;
- the post-feedback confirmation no longer offers the reviewed project's
  README badge to the reviewer.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
FRONTEND_DIR = REPO_DIR / "frontend"
HARNESS = Path(__file__).resolve().parent / "frontend_render_harness.js"

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(
        shutil.which("node") is None,
        reason="node is required to run the frontend rendering harness",
    ),
]

PROJECT = {
    "project": {
        "id": 7,
        "title": "Invoice Radar",
        "description": "Tracks overdue invoices.",
        "image_url": "/static/og-image.png",
        "url": "https://example.com/invoice-radar",
        "response_count": 2,
    },
    "question": {
        "id": 1,
        "text": "Is the pricing clear?",
        "is_active": True,
        "project_id": 7,
    },
    "is_owner": False,
}


def _run_detail(tmp_path, calls, project=PROJECT, fetch=None):
    scenario = {
        "page": (FRONTEND_DIR / "project_detail.html").as_posix(),
        "calls": calls,
        "read": {"byId": "content"},
        "fetch": fetch or {},
        "location": "/project/7",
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


def test_landing_states_maker_value_and_guest_feedback():
    source = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")

    # Maker value is concrete: structured ratings plus private suggestions.
    assert "quick ratings plus private written suggestions" in source
    assert (
        "Get structured ratings and private written suggestions focused on your question."
        in source
    )
    assert (
        "You'll get structured ratings and private written suggestions from real people"
        in source
    )
    assert (
        "Ask one focused question. Get structured ratings and private written suggestions from real people."
        in source
    )

    # Guest feedback is actually supported, so the hero must not imply an account.
    assert (
        "Give feedback without an account &mdash; you&rsquo;ll only sign in when you post a project."
        in source
    )
    assert "No account needed to browse" not in source
    assert (
        "Real projects, one focused question each. Give two quick ratings and an optional private suggestion."
        in source
    )

    # The optional screenshot field states the https requirement up front.
    assert "Paste a direct https:// image link." in source


def test_discover_states_guest_feedback_and_effort():
    source = (FRONTEND_DIR / "discover.html").read_text(encoding="utf-8")

    assert "Real projects looking for feedback." in source
    assert (
        "Each project asks one question from its builder. Give two quick ratings "
        "and an optional private suggestion &mdash; no account needed."
        in source
    )


def test_readme_matches_guest_feedback_behavior():
    source = (REPO_DIR / "README.md").read_text(encoding="utf-8")
    normalized = " ".join(source.split())

    assert "Browsing and giving feedback work without an account." in normalized
    assert (
        "Sign in with GitHub or a passwordless email link when you want to "
        "submit a project or manage your own projects." in normalized
    )


def test_question_precedes_screenshot_and_form_keeps_context(tmp_path):
    result = _run_detail(tmp_path, [{"fn": "renderProject", "args": [PROJECT, []]}])
    html = result["html"]

    question_pos = html.index(
        '<div class="question-label">The Maker\'s Question</div>'
    )
    context_pos = html.index('class="eyebrow">About this project')
    image_pos = html.index("project-screenshot")
    form_pos = html.index('id="response-form"')
    assert question_pos < context_pos < image_pos < form_pos

    assert '<div class="question-text">Is the pricing clear?</div>' in html


def test_visitor_form_states_no_account_needed_and_keeps_privacy(tmp_path):
    result = _run_detail(tmp_path, [{"fn": "renderProject", "args": [PROJECT, []]}])
    html = result["html"]

    assert (
        '<div class="response-form-card"><p class="feedback-effort-note">'
        "No account needed \u2014 two quick ratings and an optional private "
        'suggestion for the maker.</p><form id="response-form" novalidate>'
    ) in html
    assert "shared privately with the maker" in html
    assert "Other visitors see your ratings only" in html
    assert html.count("<form") == 1


def test_owner_view_does_not_get_visitor_account_note_or_form(tmp_path):
    owner_project = json.loads(json.dumps(PROJECT))
    owner_project["is_owner"] = True
    result = _run_detail(
        tmp_path,
        [{"fn": "renderProject", "args": [owner_project, []]}],
    )
    html = result["html"]

    assert 'id="response-form"' not in html
    assert "No account needed" not in html
    assert 'href="/project/7/results"' in html


def test_already_responded_view_does_not_get_visitor_account_note(tmp_path):
    responded_project = json.loads(json.dumps(PROJECT))
    responded_project["has_responded"] = True
    fetch = {
        "/api/projects/?": {
            "status": 200,
            "body": {"total": 2, "items": [{"id": 8, "title": "Biohome"}]},
        },
    }
    result = _run_detail(
        tmp_path,
        [
            {"fn": "setCurrentUserId", "args": ["42"]},
            {"fn": "renderProject", "args": [responded_project, []]},
        ],
        fetch=fetch,
    )
    html = result["html"]

    assert 'id="response-form"' not in html
    assert "No account needed" not in html
    assert any(m.get("id") == "explore-another-project" for m in result["createdMeta"])


def test_success_confirmation_offers_next_project_without_badge_link(tmp_path):
    fetch = {
        "/api/projects/?": {
            "status": 200,
            "body": {
                "total": 2,
                "items": [
                    {"id": 7, "title": "Invoice Radar"},
                    {"id": 8, "title": "Biohome"},
                ],
            },
        },
    }
    result = _run_detail(
        tmp_path,
        [
            {"fn": "renderProject", "args": [PROJECT, []]},
            {
                "evaluate": (
                    "showFeedbackSuccessNextStep(document.getElementById('message'));"
                    " true"
                ),
                "as": "shown",
            },
        ],
        fetch=fetch,
    )

    assert result["html"].count("<form") == 1
    created = result["createdMeta"]
    assert not any(m.get("id") == "project-badge-link" for m in created)
    assert not any("/badge/" in str(m.get("href") or "") for m in created)
    next_links = [
        m for m in created
        if m.get("id") == "help-another-builder"
    ]
    assert next_links, f"missing next-project link: {created}"
    assert next_links[0]["href"] == "/project/8"
    assert next_links[0]["text"] == "Help Biohome \u2192"
    assert any(m.get("id") == "discover-more-projects" for m in created)
    assert any(m.get("ariaLabel") == "Dismiss confirmation" for m in created)
