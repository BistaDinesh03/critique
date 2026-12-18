"""Autosave, restore, and lifecycle of the feedback draft on the project page.

The page already kept a draft at gate/error boundaries. These tests lock the
ordinary-edit autosave on top of it: ratings save immediately, suggestion text
is debounced, a restored draft says so through a polite live region, and a
submitted or duplicate answer clears both the session draft and the email-flow
fallback so a stale answer can never come back on reload.

Drafts stay session-only and are scoped by project and account. Written
suggestions are private to the maker: no status line, storage dump, request
URL, or public list may carry them.

Requires ``node`` on PATH; the whole module is skipped when it is missing.
"""

import json
import re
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

PROJECT = {
    "project": {
        "id": 1,
        "title": "Sentry bot",
        "description": "Watches your logs",
        "image_url": None,
        "url": None,
        "response_count": 3,
    },
    "question": {
        "id": 1,
        "text": "Is the alerting clear enough?",
        "is_active": True,
        "project_id": 1,
    },
}

PROJECT_2 = {
    "project": {
        "id": 2,
        "title": "Notes CLI",
        "description": "Plain-text notes",
        "image_url": None,
        "url": None,
        "response_count": 0,
    },
    "question": {
        "id": 2,
        "text": "Is the command list readable?",
        "is_active": True,
        "project_id": 2,
    },
}

DETAIL_ROUTES = {
    "/api/projects/1/responses": {"status": 401, "body": {"detail": "Not authenticated"}},
    "/api/projects/1": {"status": 200, "body": PROJECT},
}

DETAIL_ROUTES_2 = {
    "/api/projects/2/responses": {"status": 401, "body": {"detail": "Not authenticated"}},
    "/api/projects/2": {"status": 200, "body": PROJECT_2},
}

FILL_FORM = [
    {"checkInput": {"name": "clarity", "value": "very_clear"}},
    {"checkInput": {"name": "would_use", "value": "yes"}},
]

SEED_COMPLETE_DRAFT = (
    "sessionStorage.setItem('critique_feedback_1', JSON.stringify("
    "{clarity: 'confusing', would_use: 'no', suggestion: 'spell out the pricing'})); true"
)

WAIT_FOR_DEBOUNCE = {
    "evaluate": (
        "new Promise(function(resolve) { setTimeout(function() {"
        " resolve(JSON.stringify({"
        "  writes: window.__draftWrites || [],"
        "  draft: sessionStorage.getItem('critique_feedback_1'),"
        "  status: document.getElementById('feedback-draft-status').textContent"
        " })); }, 25); })"
    ),
    "as": "after_debounce",
}


def run(tmp_path, calls, fetch=None, location="/project/1"):
    scenario = {
        "page": (FRONTEND_DIR / "project_detail.html").as_posix(),
        "calls": calls,
        "read": {"created": True},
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


def submit(calls=()):
    return [*FILL_FORM, {"submitId": "response-form"}, *calls]


def session_draft(result, key="critique_feedback_1"):
    raw = result["storage"]["session"].get(key)
    return json.loads(raw) if raw else None


def response_posts(result):
    return [
        request
        for request in result["requests"]
        if request["method"] == "POST" and request["url"].endswith("/responses")
    ]


def render():
    return {"fn": "renderProject", "args": [PROJECT, []]}


# ---------------------------------------------------------------------------
# Ordinary edits autosave
# ---------------------------------------------------------------------------


def test_clarity_selection_saves_the_draft_immediately(tmp_path):
    result = run(
        tmp_path,
        [
            render(),
            {"checkInput": {"name": "clarity", "value": "very_clear"}},
            {"dispatchEventId": "response-form", "eventType": "change"},
            {
                "evaluate": "document.getElementById('feedback-draft-status').textContent",
                "as": "status",
            },
        ],
        fetch=DETAIL_ROUTES,
    )

    assert session_draft(result)["clarity"] == "very_clear"
    assert result["values"]["status"] == "Draft saved in this tab"


def test_would_use_selection_saves_the_draft_immediately(tmp_path):
    result = run(
        tmp_path,
        [
            render(),
            {"checkInput": {"name": "would_use", "value": "maybe"}},
            {"dispatchEventId": "response-form", "eventType": "input"},
        ],
        fetch=DETAIL_ROUTES,
    )

    assert session_draft(result)["would_use"] == "maybe"


def test_typing_a_suggestion_saves_the_draft_after_the_debounce(tmp_path):
    result = run(
        tmp_path,
        [
            render(),
            {
                "evaluate": "document.getElementById('suggestion').value = 'needs better examples'; true",
                "as": "typed",
            },
            {"dispatchEventId": "suggestion", "eventType": "input"},
            {
                "evaluate": (
                    "new Promise(function(resolve) { setTimeout(function() {"
                    " resolve(sessionStorage.getItem('critique_feedback_1')); }, 25); })"
                ),
                "as": "draft",
            },
        ],
        fetch=DETAIL_ROUTES,
    )

    draft = json.loads(result["values"]["draft"])
    assert draft["suggestion"] == "needs better examples"


def test_rapid_text_edits_produce_one_debounced_write_with_the_last_value(tmp_path):
    """Three edits in a row collapse into one save carrying the final text."""
    texts = ["first pass", "second pass", "final wording"]
    schedule = (
        "(function() {"
        "  var original = sessionStorage.setItem;"
        "  window.__draftWrites = [];"
        "  sessionStorage.setItem = function(k, v) {"
        "    window.__draftWrites.push(JSON.parse(v));"
        "    return original.call(sessionStorage, k, v);"
        "  };"
        "  var input = document.getElementById('suggestion');"
        + "".join(
            "  input.value = %s; scheduleFeedbackDraftSave();" % json.dumps(text)
            for text in texts
        )
        + "  return JSON.stringify({"
        "    writes: window.__draftWrites.length,"
        "    status: document.getElementById('feedback-draft-status').textContent"
        "  });"
        "})()"
    )
    result = run(
        tmp_path,
        [render(), {"evaluate": schedule, "as": "before"}, WAIT_FOR_DEBOUNCE],
        fetch=DETAIL_ROUTES,
    )

    before = json.loads(result["values"]["before"])
    # Nothing is written, and nothing is announced, while the visitor types.
    assert before["writes"] == 0
    assert before["status"] == ""

    after = json.loads(result["values"]["after_debounce"])
    assert len(after["writes"]) == 1
    assert after["writes"][0]["suggestion"] == "final wording"
    assert json.loads(after["draft"])["suggestion"] == "final wording"
    assert after["status"] == "Draft saved in this tab"


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------


def test_preloaded_draft_restores_all_three_fields_without_rewriting_it(tmp_path):
    result = run(
        tmp_path,
        [
            {"evaluate": SEED_COMPLETE_DRAFT, "as": "seeded"},
            render(),
            {
                "evaluate": "document.querySelector('input[name=\"clarity\"]:checked').value",
                "as": "clarity",
            },
            {
                "evaluate": "document.querySelector('input[name=\"would_use\"]:checked').value",
                "as": "would_use",
            },
            {"evaluate": "document.getElementById('suggestion').value", "as": "suggestion"},
        ],
        fetch=DETAIL_ROUTES,
    )

    assert result["values"]["clarity"] == "confusing"
    assert result["values"]["would_use"] == "no"
    assert result["values"]["suggestion"] == "spell out the pricing"
    # Page initialization never replaces the stored draft with a blank form.
    assert session_draft(result) == {
        "clarity": "confusing",
        "would_use": "no",
        "suggestion": "spell out the pricing",
    }


def test_restored_draft_is_announced_once_through_a_polite_live_region(tmp_path):
    result = run(
        tmp_path,
        [
            {"evaluate": SEED_COMPLETE_DRAFT, "as": "seeded"},
            render(),
            {
                "evaluate": "document.getElementById('feedback-draft-status').textContent",
                "as": "status",
            },
            {
                "evaluate": "document.getElementById('feedback-draft-status').getAttribute('aria-live')",
                "as": "live",
            },
            {
                "evaluate": "document.getElementById('feedback-draft-status').getAttribute('role')",
                "as": "role",
            },
        ],
        fetch=DETAIL_ROUTES,
    )

    assert result["values"]["status"] == "Draft restored"
    assert result["values"]["live"] == "polite"
    assert result["values"]["role"] == "status"


def test_restoring_a_draft_never_submits_it_automatically(tmp_path):
    result = run(
        tmp_path,
        [
            {"evaluate": SEED_COMPLETE_DRAFT, "as": "seeded"},
            render(),
        ],
        fetch=DETAIL_ROUTES,
    )

    assert response_posts(result) == []


def test_an_unreadable_draft_is_ignored_without_being_overwritten(tmp_path):
    result = run(
        tmp_path,
        [
            {"evaluate": "sessionStorage.setItem('critique_feedback_1', 'not json'); true"},
            render(),
            {"evaluate": "document.getElementById('suggestion').value", "as": "suggestion"},
            {
                "evaluate": "document.getElementById('feedback-draft-status').textContent",
                "as": "status",
            },
        ],
        fetch=DETAIL_ROUTES,
    )

    assert result["values"]["suggestion"] == ""
    assert result["values"]["status"] == ""
    assert result["storage"]["session"]["critique_feedback_1"] == "not json"


# ---------------------------------------------------------------------------
# Scoping
# ---------------------------------------------------------------------------


def test_drafts_are_isolated_between_projects(tmp_path):
    result = run(
        tmp_path,
        [
            {
                "evaluate": (
                    "sessionStorage.setItem('critique_feedback_1', JSON.stringify("
                    "{clarity: 'confusing', would_use: 'no', suggestion: 'project one words'})); true"
                )
            },
            {"fn": "renderProject", "args": [PROJECT_2, []]},
            {"evaluate": "document.getElementById('suggestion').value", "as": "suggestion"},
            {
                "evaluate": (
                    "document.querySelector('input[name=\"clarity\"]:checked') "
                    "? document.querySelector('input[name=\"clarity\"]:checked').value : ''"
                ),
                "as": "clarity",
            },
            {"evaluate": "feedbackStorageKey()", "as": "key"},
        ],
        fetch=DETAIL_ROUTES_2,
        location="/project/2",
    )

    assert result["values"]["suggestion"] == ""
    assert result["values"]["clarity"] == ""
    assert result["values"]["key"] == "critique_feedback_2"


def test_existing_user_and_project_scoping_is_preserved(tmp_path):
    result = run(
        tmp_path,
        [
            {
                "evaluate": "setCurrentUserId('user_123'); feedbackStorageKey()",
                "as": "signed_in",
            },
            {"evaluate": "setCurrentUserId(null); feedbackStorageKey()", "as": "anon"},
        ],
        fetch=DETAIL_ROUTES,
    )

    assert result["values"]["signed_in"] == "critique_feedback_user_123_1"
    assert result["values"]["anon"] == "critique_feedback_1"


def test_a_signed_in_user_can_restore_the_anonymous_draft(tmp_path):
    """The pre-sign-in draft for this project is the existing fallback."""
    result = run(
        tmp_path,
        [
            {"evaluate": SEED_COMPLETE_DRAFT},
            {"evaluate": "setCurrentUserId('user_123'); true"},
            render(),
            {"fn": "restoreFeedbackDraft", "args": []},
            {"evaluate": "document.getElementById('suggestion').value", "as": "suggestion"},
            {
                "evaluate": "document.querySelector('input[name=\"clarity\"]:checked').value",
                "as": "clarity",
            },
        ],
        fetch=DETAIL_ROUTES,
    )

    assert result["values"]["suggestion"] == "spell out the pricing"
    assert result["values"]["clarity"] == "confusing"


# ---------------------------------------------------------------------------
# Lifecycle: success, 409, failures
# ---------------------------------------------------------------------------


def _seed_both_drafts():
    return {
        "evaluate": (
            "sessionStorage.setItem('critique_feedback_1', JSON.stringify("
            "{clarity: 'very_clear', would_use: 'yes', suggestion: 'stale words'}));"
            "localStorage.setItem('critique_feedback_1_email_fallback', JSON.stringify("
            "{projectId: 1, clarity: 'very_clear', would_use: 'yes', "
            "suggestion: 'stale words', createdAt: Date.now()})); true"
        )
    }


def test_successful_submission_clears_feedback_and_email_fallback_drafts(tmp_path):
    fetch = {
        "/api/projects/1/responses": [
            {"status": 401, "body": {"detail": "Not authenticated"}},
            {"status": 201, "body": {"id": 9, "clarity": "very_clear", "would_use": "yes"}},
        ],
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        [
            _seed_both_drafts(),
            *submit(),
            {
                "evaluate": "document.getElementById('message').textContent",
                "as": "message",
            },
        ],
        fetch=fetch,
    )

    assert "critique_feedback_1" not in result["storage"]["session"]
    assert "critique_feedback_1_email_fallback" not in result["storage"]["local"]
    assert "critique_responded_1" in result["storage"]["session"]
    assert "Feedback submitted successfully!" in result["values"]["message"]


def test_already_responded_409_clears_both_drafts(tmp_path):
    fetch = {
        "/api/projects/1/responses": [
            {"status": 401, "body": {"detail": "Not authenticated"}},
            {"status": 409, "body": {"detail": "You have already responded to this question"}},
        ],
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        [
            _seed_both_drafts(),
            *submit(),
        ],
        fetch=fetch,
    )

    assert "critique_feedback_1" not in result["storage"]["session"]
    assert "critique_feedback_1_email_fallback" not in result["storage"]["local"]
    assert "critique_responded_1" in result["storage"]["session"]


def test_recoverable_failure_retains_the_draft_for_a_retry(tmp_path):
    fetch = {
        "/api/projects/1/responses": [
            {"status": 401, "body": {"detail": "Not authenticated"}},
            {"status": 500, "body": {"detail": "Boom"}},
        ],
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(tmp_path, submit(), fetch=fetch)

    draft = session_draft(result)
    assert draft is not None
    assert draft["clarity"] == "very_clear"
    assert draft["would_use"] == "yes"
    assert "critique_responded_1" not in result["storage"]["session"]


def test_rate_limit_failure_retains_the_draft(tmp_path):
    fetch = {
        "/api/projects/1/responses": [
            {"status": 401, "body": {"detail": "Not authenticated"}},
            {"status": 429, "body": {"detail": "Too many requests"}, "headers": {"Retry-After": "42"}},
        ],
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(tmp_path, submit(), fetch=fetch)

    assert session_draft(result)["clarity"] == "very_clear"


def test_the_401_gate_keeps_the_draft_and_the_resume_contract(tmp_path):
    result = run(tmp_path, submit(), fetch=DETAIL_ROUTES)

    draft = session_draft(result)
    assert draft["clarity"] == "very_clear"
    assert draft["would_use"] == "yes"
    login = [
        meta
        for meta in result["createdMeta"]
        if meta.get("href") and str(meta["href"]).startswith("/auth/login")
    ]
    assert login and "resume%3Dfeedback" in str(login[0]["href"])


def test_an_incomplete_draft_is_not_resumed_after_sign_in(tmp_path):
    """Only a complete answer that was already submitted can continue."""
    result = run(
        tmp_path,
        [
            {
                "evaluate": (
                    "sessionStorage.setItem('critique_feedback_1', JSON.stringify("
                    "{clarity: 'confusing', would_use: null, suggestion: 'half done'})); true"
                )
            },
            render(),
        ],
        fetch=DETAIL_ROUTES,
        location="/project/1?resume=feedback",
    )

    assert response_posts(result) == []
    assert session_draft(result)["suggestion"] == "half done"


# ---------------------------------------------------------------------------
# Storage failures and privacy
# ---------------------------------------------------------------------------


def test_throwing_session_storage_does_not_break_the_form(tmp_path):
    result = run(
        tmp_path,
        [
            render(),
            {
                "evaluate": (
                    "sessionStorage.setItem = function() { throw new Error('blocked'); }; true"
                )
            },
            {"checkInput": {"name": "clarity", "value": "very_clear"}},
            {"dispatchEventId": "response-form", "eventType": "change"},
            {
                "evaluate": "document.getElementById('feedback-draft-status').textContent",
                "as": "status",
            },
        ],
        fetch=DETAIL_ROUTES,
    )

    # The page does not claim a save it could not perform, and nothing throws.
    assert result["values"]["status"] == "Draft saving is unavailable in this tab"


def test_throwing_storage_does_not_block_a_successful_submission(tmp_path):
    fetch = {
        "/api/projects/1/responses": [
            {"status": 401, "body": {"detail": "Not authenticated"}},
            {"status": 201, "body": {"id": 9, "clarity": "very_clear", "would_use": "yes"}},
        ],
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        [
            render(),
            {
                "evaluate": (
                    "sessionStorage.setItem = function() { throw new Error('blocked'); };"
                    "sessionStorage.getItem = function() { throw new Error('blocked'); }; true"
                )
            },
            *submit(),
            {"evaluate": "document.getElementById('message').textContent", "as": "message"},
        ],
        fetch=fetch,
    )

    assert "Feedback submitted successfully!" in result["values"]["message"]


def test_suggestion_text_stays_out_of_status_markup_and_other_storage(tmp_path):
    suggestion = "the pricing section needs a worked example"
    result = run(
        tmp_path,
        [
            render(),
            {
                "evaluate": (
                    "document.getElementById('suggestion').value = "
                    + json.dumps(suggestion)
                    + "; true"
                )
            },
            {"dispatchEventId": "suggestion", "eventType": "input"},
            WAIT_FOR_DEBOUNCE,
        ],
        fetch=DETAIL_ROUTES,
    )

    after = json.loads(result["values"]["after_debounce"])
    assert after["status"] == "Draft saved in this tab"
    assert suggestion not in after["status"]
    assert suggestion not in result["html"]
    assert suggestion not in json.dumps(result["storage"]["local"])
    assert all(suggestion not in request["url"] for request in result["requests"])


# ---------------------------------------------------------------------------
# Responsive status line
# ---------------------------------------------------------------------------


def test_draft_status_is_a_compact_wrapping_line():
    source = (FRONTEND_DIR / "project_detail.html").read_text(encoding="utf-8")

    rule = re.search(r"\.feedback-draft-status\s*\{([^}]*)\}", source, re.S)
    assert rule is not None
    body = rule.group(1)
    assert "font-size: var(--text-xs)" in body
    assert "overflow-wrap: anywhere" in body
    assert "min-height: 1.25em" in body

    empty = re.search(r"\.feedback-draft-status:empty\s*\{([^}]*)\}", source, re.S)
    assert empty is not None
    assert "min-height: 0" in empty.group(1)

    # It reuses the page's existing phone breakpoint rather than adding one.
    assert "@media (max-width: 600px)" in source
    assert 'id="feedback-draft-status"' in source
    assert 'aria-live="polite"' in source
