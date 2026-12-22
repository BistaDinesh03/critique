"""Feedback submission: which outcomes count as errors, and what comes next.

Production analytics showed 109 submit attempts, 46 successes, 13
already-responded results, and 33 recorded errors. The endpoint currently
accepts guest feedback (``get_current_user_optional``), so a signed-out visitor
can reach ``201`` and a ``401`` is not reachable in practice; it is kept as a
defensive branch in case a sign-in gate returns. The failure classes that are
real today are ``403`` (CSRF or owner), ``404`` (project/question gone), ``422``
(validation), ``429`` (rate limit), ``5xx``, and network errors.

The page used to count the (then reachable) 401 gate as
``feedback_submit_error``, which inflated the error count and buried real
failures. These tests run the page's real JavaScript inside the Node rendering
harness and lock both sides of the fix:

* a 401 gate is *not* an error (it is recorded as ``login_prompt_shown`` and the
  draft is kept for after login),
* genuine failures (CSRF, server error, validation, rate limit, network) still
  are, and they show actionable copy instead of backend internals,
* a successful submit stays on screen and offers the next real project
  instead of reloading the form away,
* reloading after a success shows the recorded state, never a form that the
  server would only reject with 409.

The feedback pass then tightened the flow around that gate: the gate reads as
the next step of the submission (not a wall in front of one), the draft comes
back field for field, a visitor who signs in has their finished answer sent
without pressing the same button twice, a duplicate answer is a calm
completed state instead of a red error, and the sign-in events fire only when
the page really was returned by an authentication.

Requires ``node`` on PATH; the whole module is skipped when it is missing.
"""

import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote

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

# Key order matters: the harness matches routes by first substring hit, and
# "/api/projects/1" would otherwise swallow ".../1/responses".
DETAIL_ROUTES = {
    "/api/projects/1/responses": {"status": 401, "body": {"detail": "Not authenticated"}},
    "/api/projects/1": {"status": 200, "body": PROJECT},
}

FILL_FORM = [
    {"checkInput": {"name": "clarity", "value": "very_clear"}},
    {"checkInput": {"name": "would_use", "value": "yes"}},
]

PUBLIC_RATINGS_COPY = (
    "Your ratings are recorded and included in the project's public results."
)
SUGGESTION_PRIVACY_COPY = (
    "If you added a written suggestion, only the project maker can see it."
)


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


def events(result, name):
    """Requests that tracked exactly `name` (not its longer relatives)."""
    marker = "event_name=" + name
    hits = []
    for r in result["requests"]:
        url = r["url"]
        i = url.find(marker)
        if i == -1:
            continue
        end = i + len(marker)
        if end == len(url) or url[end] == "&":
            hits.append(r)
    return hits


def submit(calls=()):
    return [*FILL_FORM, {"submitId": "response-form"}, *calls]


def help_links(result):
    """The 'Help another builder' link the page built, if any."""
    return [
        m
        for m in result["createdMeta"]
        if m.get("id") == "help-another-builder"
    ]


def assert_success_privacy_copy(message):
    """The confirmation explains public ratings and private optional notes.

    The suggestion wording stays conditional because a restored session only
    knows the project was answered, not whether a written note was included.
    """
    assert "Feedback submitted successfully!" in message
    assert message.count("Feedback submitted successfully!") == 1
    assert PUBLIC_RATINGS_COPY in message
    assert SUGGESTION_PRIVACY_COPY in message
    assert "Your written suggestion" not in message
    assert "email" not in message.lower()
    assert "Thank you for helping this builder improve their project." in message


# ---------------------------------------------------------------------------
# What is (and is not) a submit error
# ---------------------------------------------------------------------------


def test_sign_in_gate_401_is_not_a_submit_error(tmp_path):
    """A 401 gate shows login, keeps the draft, and is not an error event.

    Defensive: the API currently accepts guest feedback, so this status is not
    reachable today. If a sign-in gate is ever re-introduced, it must not be
    counted as a failed submission.
    """
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=DETAIL_ROUTES,
        location="/project/1",
    )

    assert len(events(result, "feedback_submit_attempt")) == 1
    assert len(events(result, "login_prompt_shown")) == 1
    assert len(events(result, "feedback_submit_unauthorized")) == 1
    assert events(result, "feedback_submit_error") == []

    # The gate itself: both methods, resume-aware return_to, kept draft.
    assert "Continue with GitHub" in " ".join(result["created"])
    assert "Continue with email" in " ".join(result["created"])
    login = [
        m
        for m in result["createdMeta"]
        if m.get("href") and str(m["href"]).startswith("/auth/login")
    ]
    assert login and "resume%3Dfeedback" in str(login[0]["href"])
    assert "critique_feedback_1" in result["storage"]["session"]


def test_csrf_failure_is_still_a_submit_error(tmp_path):
    """A broken session (403) is a real failure and must stay visible."""
    fetch = {
        "/api/projects/1/responses": {"status": 403, "body": {"detail": "CSRF failed"}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    assert len(events(result, "feedback_submit_error")) == 1
    assert len(events(result, "feedback_submit_forbidden")) == 1
    assert events(result, "feedback_submit") == []
    assert "Session expired." in result["ids"]["message"]
    # Refreshing is the only fix for a stale CSRF/session pair, so the answers
    # must already be in the draft before the visitor is told to refresh.
    draft = json.loads(result["storage"]["session"]["critique_feedback_1"])
    assert draft["clarity"] == "very_clear"
    assert draft["would_use"] == "yes"


def refresh_buttons(result):
    """The Refresh and retry buttons the page built: real buttons, not links."""
    return [
        m
        for m, html in zip(result["createdMeta"], result["created"])
        if m["tag"] == "BUTTON" and "Refresh and retry" in html
    ]


def test_a_stale_session_offers_a_refresh_that_keeps_the_answers(tmp_path):
    """The 403 copy told the visitor to refresh but offered no control to do it
    (#295). The button saves the answers again, changed ones included, then
    reloads; the form is not sent a second time."""
    fetch = {
        "/api/projects/1/responses": {"status": 403, "body": {"detail": "CSRF failed"}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    calls = submit([
        {"evaluate": "location.reload = function () { window.__reloads = (window.__reloads || 0) + 1; }; true", "as": "stubbed"},
        {"checkInput": {"name": "would_use", "value": "maybe"}},
        {"clickCreatedContaining": "Refresh and retry"},
        {"evaluate": "window.__reloads || 0", "as": "reloads"},
    ])
    result = run(tmp_path, "project_detail.html", calls, fetch=fetch, location="/project/1")

    assert [b["type"] for b in refresh_buttons(result)] == ["button"]
    assert result["values"]["reloads"] == 1
    draft = json.loads(result["storage"]["session"]["critique_feedback_1"])
    assert (draft["clarity"], draft["would_use"]) == ("very_clear", "maybe")
    assert result["storage"]["session"]["critique_session_retry"] == "1"
    sent = [r for r in result["requests"] if r["url"].endswith("/api/projects/1/responses") and r["method"] == "POST"]
    assert len(sent) == 1


def test_server_error_is_still_a_submit_error(tmp_path):
    """A 5xx is a real failure, but the visitor sees copy they can act on."""
    fetch = {
        "/api/projects/1/responses": {"status": 500, "body": {"detail": "Boom on the server"}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    assert len(events(result, "feedback_submit_error")) == 1
    assert len(events(result, "feedback_submit_server_error")) == 1
    assert events(result, "feedback_submit") == []
    # The raw server detail is an internal and is never rendered.
    assert "Boom on the server" not in result["ids"]["message"]
    assert "Something went wrong on our side" in result["ids"]["message"]
    assert "Feedback submitted successfully!" not in result["ids"]["message"]
    assert PUBLIC_RATINGS_COPY not in result["ids"]["message"]
    assert SUGGESTION_PRIVACY_COPY not in result["ids"]["message"]
    # The answers survive so a retry does not start from scratch.
    draft = json.loads(result["storage"]["session"]["critique_feedback_1"])
    assert draft["clarity"] == "very_clear"
    assert draft["would_use"] == "yes"


def test_rate_limit_shows_wait_and_keeps_draft(tmp_path):
    """429 is throttling: say when to retry, keep the answers, one error event."""
    fetch = {
        "/api/projects/1/responses": {
            "status": 429,
            "body": {"detail": "Too many requests. Please slow down."},
            "headers": {"Retry-After": "42"},
        },
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    assert len(events(result, "feedback_submit_error")) == 1
    assert len(events(result, "feedback_submit_rate_limited")) == 1
    assert events(result, "feedback_submit") == []
    message = result["ids"]["message"]
    assert "submitted several responses recently" in message
    assert "42 seconds" in message
    # The raw backend wording is not shown.
    assert "Too many requests" not in message
    draft = json.loads(result["storage"]["session"]["critique_feedback_1"])
    assert draft["clarity"] == "very_clear"


def test_closed_project_404_closes_the_form_without_raw_detail(tmp_path):
    """A project/question that disappeared is a calm closed state, not internals."""
    fetch = {
        "/api/projects/1/responses": {
            "status": 404,
            "body": {"detail": "No active question for this project"},
        },
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    assert len(events(result, "feedback_submit_error")) == 1
    assert len(events(result, "feedback_submit_project_missing")) == 1
    assert "no longer accepting feedback" in result["ids"]["message"]
    assert "No active question" not in " ".join(result["created"])
    # The form is closed, so the same dead submission cannot be retried.
    assert result["flags"]["submit-btn"]["display"] == "none"
    assert result["flags"]["submit-btn"]["disabled"] is True


def test_validation_422_never_renders_the_detail_object(tmp_path):
    """FastAPI's 422 detail is a list; it must not reach the visitor as text."""
    fetch = {
        "/api/projects/1/responses": {
            "status": 422,
            "body": {"detail": [{"loc": ["body", "clarity"], "msg": "invalid"}]},
        },
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    message = result["ids"]["message"]
    assert "Please check your answers" in message
    assert "[object Object]" not in message
    assert len(events(result, "feedback_submit_error")) == 1
    assert len(events(result, "feedback_submit_validation_failed")) == 1
    draft = json.loads(result["storage"]["session"]["critique_feedback_1"])
    assert draft["clarity"] == "very_clear"


def test_network_failure_records_a_reason_event_and_keeps_draft(tmp_path):
    """A request that never reaches the server is its own reason class."""
    fetch = {
        "/api/projects/1/responses": {"networkError": True, "message": "offline"},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    assert len(events(result, "feedback_submit_error")) == 1
    assert len(events(result, "feedback_submit_network_error")) == 1
    assert events(result, "feedback_submit") == []
    draft = json.loads(result["storage"]["session"]["critique_feedback_1"])
    assert draft["clarity"] == "very_clear"
    assert draft["would_use"] == "yes"


def test_csrf_403_is_retried_once_with_a_fresh_token(tmp_path):
    """A stale CSRF token recovers without retyping or a duplicate answer."""
    # The harness consumes a route array in call order, and the page loads the
    # existing responses (GET .../responses) before the submit. The first entry
    # is that load; the POST then gets 403 and its one retry gets 201.
    fetch = {
        "/api/projects/1/responses": [
            {"status": 200, "body": []},
            {"status": 403, "body": {"detail": "Invalid or missing CSRF token"}},
            {"status": 201, "body": {}},
        ],
        "/auth/csrf-token": {"status": 200, "body": {"csrf_token": "fresh-token"}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    posts = [r for r in result["requests"] if r["method"] == "POST" and r["url"].endswith("/responses")]
    token_gets = [r for r in result["requests"] if r["url"].endswith("/auth/csrf-token")]
    assert len(posts) == 2, "the rejected send should be retried exactly once"
    assert len(token_gets) == 1
    # The retry is part of the same attempt: one attempt, one success, no error.
    assert len(events(result, "feedback_submit_attempt")) == 1
    assert len(events(result, "feedback_submit")) == 1
    assert events(result, "feedback_submit_error") == []
    assert "Feedback submitted successfully!" in result["ids"]["message"]


def test_double_submit_while_in_flight_sends_only_one_request(tmp_path):
    """A second submit before the first resolves must not POST twice."""
    fetch = {
        "/api/projects/1/responses": {"pending": True},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [*FILL_FORM, {"submitId": "response-form"}, {"submitId": "response-form"}],
        fetch=fetch,
        location="/project/1",
    )

    posts = [r for r in result["requests"] if r["method"] == "POST" and r["url"].endswith("/responses")]
    assert len(posts) == 1
    assert len(events(result, "feedback_submit_attempt")) == 1


# ---------------------------------------------------------------------------
# What comes after a successful submit (Phase 6)
# ---------------------------------------------------------------------------


def test_success_offers_the_next_real_project_and_keeps_the_confirmation(tmp_path):
    """After feedback: confirmation stays put and offers another real project."""
    fetch = {
        "/api/projects/1/responses": {"status": 201, "body": {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
        # The feed leads with the project just answered, then a real other one.
        "/api/projects/?": {
            "status": 200,
            "body": {
                "total": 2,
                "items": [
                    {"id": 1, "title": "Sentry bot"},
                    {"id": 2, "title": "Biohome"},
                ],
            },
        },
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    assert len(events(result, "feedback_submit")) == 1
    assert events(result, "feedback_submit_error") == []
    assert "Feedback submitted successfully!" in result["ids"]["message"]

    links = help_links(result)
    assert links, f"no next-step link built: {result['createdMeta']}"
    # Points at a *different* real project, never back at the answered one.
    assert links[0]["href"] == "/project/2"
    # When a project title is available, the link text shows it.
    assert links[0]["text"] == "Help Biohome \u2192"

    # The confirmation points back to the visitor's next project, not to a
    # badge for the project they just reviewed.
    badge_links = [m for m in result["createdMeta"] if m.get("id") == "project-badge-link"]
    assert badge_links == [], f"unexpected visitor badge link: {badge_links}"
    assert not any("/badge/" in str(m.get("href") or "") for m in result["createdMeta"])

    # Confirmation panel features: discover link and accessible dismiss button (fixes #331)
    assert any("Discover more projects" in (m.get("text") or "") for m in result["createdMeta"])
    assert any(m.get("ariaLabel") == "Dismiss confirmation" for m in result["createdMeta"])

    # The success state must not be wiped by a background reload.
    assert "critique_responded_1" in result["storage"]["session"]
    assert not any(r["url"] == "/api/projects/1" for r in result["requests"])


def test_success_confirmation_without_a_suggestion_explains_privacy(tmp_path):
    """A guest submit with no suggestion never claims a written note was sent."""
    fetch = {
        "/api/projects/1/responses": {"status": 201, "body": {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(
            [
                {
                    "evaluate": "document.getElementById('message').getAttribute('aria-live')",
                    "as": "message_live",
                }
            ]
        ),
        fetch=fetch,
        location="/project/1",
    )

    posts = [
        r
        for r in result["requests"]
        if r["method"] == "POST" and r["url"].endswith("/responses")
    ]
    assert len(posts) == 1
    assert json.loads(posts[0]["body"]) == {
        "clarity": "very_clear",
        "would_use": "yes",
        "suggestion": None,
    }

    message = result["ids"]["message"]
    assert_success_privacy_copy(message)
    # "If you added" keeps the explanation accurate when no note was sent.
    assert "Your suggestion" not in message
    assert "was submitted" not in message

    # One successful attempt, one success event, no duplicate announcements.
    assert len(events(result, "feedback_submit_attempt")) == 1
    assert len(events(result, "feedback_submit")) == 1
    assert events(result, "feedback_submit_error") == []
    assert result["values"]["message_live"] == "polite"
    assert result["flags"]["message"]["role"] == "status"
    assert result["flags"]["message"]["className"] == "alert alert-success"

    # The existing onward actions and accessible dismiss stay in place.
    assert any(
        m.get("id") == "discover-more-projects"
        and m.get("text") == "Discover more projects"
        for m in result["createdMeta"]
    )
    assert any(
        m.get("ariaLabel") == "Dismiss confirmation"
        for m in result["createdMeta"]
    )
    assert help_links(result)


def test_success_confirmation_with_a_suggestion_keeps_it_private(tmp_path):
    """A signed-in submit with a suggestion gets the same privacy copy."""
    suggestion_text = "StarterPricingExample"
    fetch = {
        "/api/projects/1/responses": {"status": 201, "body": {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"fn": "setCurrentUserId", "args": ["42"]},
            {
                "evaluate": (
                    "document.getElementById('suggestion').value = "
                    + json.dumps(suggestion_text)
                    + "; true"
                )
            },
            *FILL_FORM,
            {"submitId": "response-form"},
            {
                "evaluate": "document.getElementById('message').getAttribute('aria-live')",
                "as": "message_live",
            },
        ],
        fetch=fetch,
        location="/project/1",
    )

    posts = [
        r
        for r in result["requests"]
        if r["method"] == "POST" and r["url"].endswith("/responses")
    ]
    assert len(posts) == 1
    assert json.loads(posts[0]["body"]) == {
        "clarity": "very_clear",
        "would_use": "yes",
        "suggestion": suggestion_text,
    }

    message = result["ids"]["message"]
    assert_success_privacy_copy(message)
    assert suggestion_text not in message
    assert result["values"]["message_live"] == "polite"
    assert result["flags"]["message"]["role"] == "status"
    assert "critique_responded_42_1" in result["storage"]["session"]
    assert "critique_feedback_42_1" not in result["storage"]["session"]

    # The private note is sent only in the submission body, never in URLs,
    # analytics, rendered confirmation, or retained draft state.
    for request in result["requests"]:
        assert suggestion_text not in str(request.get("url") or "")
        if request is posts[0]:
            continue
        assert suggestion_text not in str(request.get("body") or "")
    for html in result["ids"].values():
        assert suggestion_text not in str(html)
    for store in result["storage"].values():
        for value in store.values():
            assert suggestion_text not in str(value)

    assert len(events(result, "feedback_submit_attempt")) == 1
    assert len(events(result, "feedback_submit")) == 1
    assert events(result, "feedback_submit_error") == []


def test_success_privacy_copy_is_not_shown_on_initial_load(tmp_path):
    """The form page alone never shows the post-submit explanation."""
    fetch = {
        "/api/projects/1/responses": {"status": 200, "body": []},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [{"fn": "renderProject", "args": [PROJECT, []]}],
        fetch=fetch,
        location="/project/1",
        read={"byId": "content"},
    )

    html = result["html"]
    assert "Feedback submitted successfully!" not in html
    assert PUBLIC_RATINGS_COPY not in html
    assert SUGGESTION_PRIVACY_COPY not in html


def test_next_step_falls_back_to_the_real_project_list(tmp_path):
    """If the feed does not answer, the action still lands on real projects."""
    fetch = {
        "/api/projects/1/responses": {"status": 201, "body": {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
        # /api/projects/? stays unmatched -> harness default 404.
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    assert len(events(result, "feedback_submit")) == 1
    links = help_links(result)
    assert links, f"no next-step link built: {result['createdMeta']}"
    assert links[0]["href"] == "/discover"


def test_reload_after_success_shows_recorded_state_not_the_form(tmp_path):
    """A same-session reload must not offer the form the server would 409."""
    fetch = {
        "/api/projects/1/responses": {"status": 401, "body": {"detail": "Not authenticated"}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
        "/api/projects/?": {
            "status": 200,
            "body": {"total": 1, "items": [{"id": 2, "title": "Biohome"}]},
        },
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"fn": "markFeedbackSubmitted", "args": []},
            {"fn": "renderProject", "args": [PROJECT, []]},
            {
                "evaluate": "document.getElementById('feedback-thanks').getAttribute('aria-live')",
                "as": "thanks_live",
            },
        ],
        fetch=fetch,
        location="/project/1",
    )

    thanks = result["ids"].get("feedback-thanks", "")
    assert_success_privacy_copy(thanks)
    assert result["values"]["thanks_live"] == "polite"
    assert result["flags"]["feedback-thanks"]["role"] == "status"
    links = help_links(result)
    assert links, f"no next-step link built: {result['createdMeta']}"
    assert links[0]["href"] == "/project/2"
    # No submit was attempted on this render.
    assert events(result, "feedback_submit_attempt") == []
    assert events(result, "feedback_submit") == []
    assert events(result, "feedback_submit_error") == []


# ---------------------------------------------------------------------------
# The gate reads as the middle of the submission, not a wall in front of it
# ---------------------------------------------------------------------------


def test_sign_in_gate_reads_as_the_next_step(tmp_path):
    """Phase 2: ready -> one sign-in step -> your feedback is saved.

    Regression: the gate sat under a live "Submit feedback" button that could
    only ever answer 401, so visitors pressed it repeatedly while their
    answer was already written out below.
    """
    result = run(
        tmp_path,
        "project_detail.html",
        submit(
            [
                {
                    "evaluate": "document.getElementById('submit-btn').disabled",
                    "as": "submit_disabled",
                }
            ]
        ),
        fetch=DETAIL_ROUTES,
        location="/project/1",
    )
    html = " ".join(result["created"])

    assert "Your feedback is ready." in html
    assert "One quick step: sign in so we can send it to the builder." in html
    assert "Your feedback is saved." in html
    assert "Continue with GitHub" in html
    assert "Continue with email" in html
    # Inline inside the form: a narrow screen never has to scroll a dialog up.
    assert "modal-backdrop" not in html
    # The button that can only answer 401 stops pretending otherwise.
    assert result["values"]["submit_disabled"] is True
    # And the answers themselves are kept for after the sign-in.
    assert "critique_feedback_1" in result["storage"]["session"]


def test_draft_is_restored_into_the_form_field_for_field(tmp_path):
    """Phase 11 (draft preserved): nothing is retyped after a reload."""
    seed = (
        "sessionStorage.setItem('critique_feedback_1', JSON.stringify("
        "{clarity: 'confusing', would_use: 'no', suggestion: 'spell out the pricing'}))"
    )
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"evaluate": seed, "as": "seeded"},
            {"fn": "renderProject", "args": [PROJECT, []]},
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
        location="/project/1",
    )

    assert result["values"]["clarity"] == "confusing"
    assert result["values"]["would_use"] == "no"
    assert result["values"]["suggestion"] == "spell out the pricing"
    # Restoring a draft is not evidence that anyone signed in.
    assert events(result, "login_success") == []
    assert events(result, "email_verification_success") == []


def test_draft_restore_updates_suggestion_char_count(tmp_path):
    """The counter must reflect a restored draft, not only typed input.

    ``restoreFeedbackDraft()`` assigns ``textarea.value`` directly, which does
    not fire an ``input`` event. Without a refresh after the restore paths a
    visitor returning to a saved answer still sees "0 / 2000".
    """
    seed = (
        "sessionStorage.setItem('critique_feedback_1', JSON.stringify("
        "{clarity: 'confusing', would_use: 'no', suggestion: 'spell out the pricing'}))"
    )
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"evaluate": seed, "as": "seeded"},
            {"fn": "renderProject", "args": [PROJECT, []]},
            {"evaluate": "document.getElementById('suggestion').value", "as": "suggestion"},
            {
                "evaluate": "document.getElementById('suggestion-char-count').textContent",
                "as": "counter",
            },
        ],
        fetch=DETAIL_ROUTES,
        location="/project/1",
    )

    assert result["values"]["suggestion"] == "spell out the pricing"
    assert result["values"]["counter"] == "21 / 2000"


def test_suggestion_char_count_starts_at_zero_without_a_draft(tmp_path):
    """A fresh form starts at 0 / 2000, so the counter never shows a stale value."""
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"fn": "renderProject", "args": [PROJECT, []]},
            {
                "evaluate": "document.getElementById('suggestion-char-count').textContent",
                "as": "counter",
            },
        ],
        fetch=DETAIL_ROUTES,
        location="/project/1",
    )

    assert result["values"]["counter"] == "0 / 2000"


# ---------------------------------------------------------------------------
# Returning from sign-in continues the submission (Phase 2 / Phase 11)
# ---------------------------------------------------------------------------


def _feed_route():
    return (
        "/api/projects/?",
        {
            "status": 200,
            "body": {
                "total": 2,
                "items": [{"id": 1, "title": "Sentry bot"}, {"id": 2, "title": "Biohome"}],
            },
        },
    )


def _posts(result):
    return [
        r for r in result["requests"] if r["method"] == "POST" and r["url"].endswith("/responses")
    ]


def test_returning_from_github_continues_the_submission(tmp_path):
    """The sign-in detour must not cost the visitor a second submit click."""
    feed_url, feed_body = _feed_route()
    fetch = {
        "/api/projects/1/responses": {"status": 201, "body": {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
        feed_url: feed_body,
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [*FILL_FORM, {"fn": "saveFeedbackDraft", "args": []}, {"fn": "renderProject", "args": [PROJECT, []]}],
        fetch=fetch,
        location="/project/1?resume=feedback",
    )

    posts = _posts(result)
    assert len(posts) == 1, result["requests"]
    assert json.loads(posts[0]["body"]) == {
        "clarity": "very_clear",
        "would_use": "yes",
        "suggestion": None,
    }
    assert len(events(result, "feedback_submit_attempt")) == 1
    assert len(events(result, "feedback_submit")) == 1
    assert events(result, "feedback_submit_error") == []
    assert len(events(result, "feedback_resume")) == 1
    assert len(events(result, "login_success")) == 1
    assert_success_privacy_copy(result["ids"]["message"])
    assert "critique_responded_1" in result["storage"]["session"]


def test_returning_from_the_email_link_continues_the_submission(tmp_path):
    """Same continuation on the new-tab email path (localStorage fallback)."""
    feed_url, feed_body = _feed_route()
    fetch = {
        "/api/projects/1/responses": {"status": 201, "body": {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
        feed_url: feed_body,
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [
            *FILL_FORM,
            {"fn": "saveEmailFallbackDraft", "args": []},
            {"fn": "renderProject", "args": [PROJECT, []]},
        ],
        fetch=fetch,
        location="/project/1?resume=feedback",
    )

    posts = _posts(result)
    assert len(posts) == 1, result["requests"]
    assert len(events(result, "email_verification_success")) == 1
    assert len(events(result, "feedback_resume")) == 1
    assert len(events(result, "feedback_submit")) == 1
    assert events(result, "feedback_submit_error") == []
    assert_success_privacy_copy(result["ids"]["message"])


def test_an_incomplete_draft_is_not_sent_automatically(tmp_path):
    """Continuation is for finished answers only; a partial one stays a draft."""
    fetch = {
        "/api/projects/1/responses": {"status": 201, "body": {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"checkInput": {"name": "clarity", "value": "confusing"}},
            {"fn": "saveFeedbackDraft", "args": []},
            {"fn": "renderProject", "args": [PROJECT, []]},
        ],
        fetch=fetch,
        location="/project/1?resume=feedback",
    )

    assert _posts(result) == [], result["requests"]
    assert events(result, "feedback_submit_attempt") == []
    # The half-finished answer is still there for its author to finish.
    assert "critique_feedback_1" in result["storage"]["session"]
    assert "Submit feedback" in result["ids"]["content"]
    assert "Continue with GitHub" not in " ".join(result["created"])


# ---------------------------------------------------------------------------
# Already responded (Phase 3 / Phase 11)
# ---------------------------------------------------------------------------


def test_duplicate_response_is_a_completed_state_not_a_red_error(tmp_path):
    """Phase 3: the server already has it, so the screen says so calmly."""
    fetch = {
        "/api/projects/1/responses": {
            "status": 409,
            "body": {"detail": "You have already responded to this question"},
        },
        "/api/projects/1": {"status": 200, "body": PROJECT},
        _feed_route()[0]: _feed_route()[1],
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    lines = {
        m["className"]: m["text"]
        for m in result["createdMeta"]
        if m.get("className") and m.get("text")
    }
    assert lines.get("response-done-title", "").endswith(
        "You already gave feedback on this project."
    )
    assert lines.get("response-done-note", "") == "Thanks for helping this builder."
    # The server's wording for the duplicate is never shown to the visitor.
    assert "You have already responded" not in " ".join(result["created"])
    assert "Feedback submitted successfully!" not in result["ids"]["message"]
    assert PUBLIC_RATINGS_COPY not in result["ids"]["message"]
    assert SUGGESTION_PRIVACY_COPY not in result["ids"]["message"]
    # Finished-state styling, never the red error treatment.
    assert result["flags"]["message"]["className"] == "response-done"
    assert "alert-error" not in result["flags"]["message"]["className"]
    # No live submit button is left on a form the server would refuse again.
    assert result["flags"]["submit-btn"]["display"] == "none"
    assert "critique_responded_1" in result["storage"]["session"]

    explore = [
        m
        for m in result["createdMeta"]
        if m.get("text") and "Explore another project" in str(m["text"])
    ]
    assert explore, f"no onward link built: {result['createdMeta']}"
    assert explore[0]["href"] == "/project/2"
    # A 409 emits feedback_already_responded, not feedback_submit_error (#270).
    assert len(events(result, "feedback_already_responded")) == 1
    assert events(result, "feedback_submit_error") == []
    assert events(result, "feedback_submit") == []


# ---------------------------------------------------------------------------
# Which loads may claim a sign-in (Phase 9)
# ---------------------------------------------------------------------------


def test_sign_in_events_fire_only_on_a_real_return(tmp_path):
    """A reload with a draft is not a login; the resume flag is."""
    fetch = {
        "/api/projects/1/responses": {"status": 401, "body": {"detail": "Not authenticated"}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    seed = [*FILL_FORM, {"fn": "saveFeedbackDraft", "args": []}, {"fn": "renderProject", "args": [PROJECT, []]}]

    reloaded = run(tmp_path, "project_detail.html", seed, fetch=fetch, location="/project/1")
    assert events(reloaded, "login_success") == []
    assert events(reloaded, "email_verification_success") == []

    returned = run(
        tmp_path,
        "project_detail.html",
        seed,
        fetch=fetch,
        location="/project/1?resume=feedback",
    )
    assert len(events(returned, "login_success")) == 1
    # Coming back from the gate also means the draft goes out -- and, because
    # the session is still anonymous, it lands on the gate again as designed.
    assert len(events(returned, "feedback_submit_attempt")) == 1
    assert events(returned, "feedback_submit_error") == []


def test_feedback_draft_and_responded_keys_are_namespaced_per_account(tmp_path):
    """Different accounts in the same tab get independent draft and responded state (fixes #315)."""
    fetch = {
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"fn": "renderProject", "args": [PROJECT, []]},
            # User A
            {"fn": "setCurrentUserId", "args": ["user_123"]},
            {"evaluate": "feedbackStorageKey()", "as": "userA_storageKey"},
            {"evaluate": "feedbackSubmittedKey()", "as": "userA_submittedKey"},
            # User B
            {"fn": "setCurrentUserId", "args": ["user_456"]},
            {"evaluate": "feedbackStorageKey()", "as": "userB_storageKey"},
            {"evaluate": "feedbackSubmittedKey()", "as": "userB_submittedKey"},
            # Anonymous
            {"fn": "setCurrentUserId", "args": [None]},
            {"evaluate": "feedbackStorageKey()", "as": "anon_storageKey"},
            {"evaluate": "feedbackSubmittedKey()", "as": "anon_submittedKey"},
        ],
        fetch=fetch,
        location="/project/1",
    )
    assert result["values"]["userA_storageKey"] == "critique_feedback_user_123_1"
    assert result["values"]["userA_submittedKey"] == "critique_responded_user_123_1"
    assert result["values"]["userB_storageKey"] == "critique_feedback_user_456_1"
    assert result["values"]["userB_submittedKey"] == "critique_responded_user_456_1"
    assert result["values"]["anon_storageKey"] == "critique_feedback_1"
    assert result["values"]["anon_submittedKey"] == "critique_responded_1"


# ---------------------------------------------------------------------------
# Client-side validation before submission
# ---------------------------------------------------------------------------


def test_missing_required_selection_shows_validation_message(tmp_path):
    """Submitting without both ratings never leaves the page or fires an attempt."""
    fetch = {
        "/api/projects/1/responses": {"status": 201, "body": {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [{"submitId": "response-form"}, {"evaluate": "document.getElementById('submit-btn').disabled", "as": "btn_disabled"}],
        fetch=fetch,
        location="/project/1",
    )

    assert "Please answer both required questions before submitting." in result["ids"]["message"]
    assert "Feedback submitted successfully!" not in result["ids"]["message"]
    assert PUBLIC_RATINGS_COPY not in result["ids"]["message"]
    assert SUGGESTION_PRIVACY_COPY not in result["ids"]["message"]
    # No attempt event and no request were produced.
    assert events(result, "feedback_submit_attempt") == []
    posts = [r for r in result["requests"] if r["method"] == "POST" and r["url"].endswith("/responses")]
    assert posts == []
    # Button stays enabled so the visitor can fix and retry.
    assert result["values"]["btn_disabled"] is False


def test_feedback_form_has_progress_indicator(tmp_path):
    """The feedback form displays an accessible progress indicator (fixes #329)."""
    fetch = {
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        [{"fn": "renderProject", "args": [PROJECT, []]}],
        fetch=fetch,
        location="/project/1",
        read={"byId": "content"},
    )
    assert 'role="progressbar"' in result["html"]
    assert 'aria-label="Feedback progress"' in result["html"]
    assert 'aria-valuenow="0"' in result["html"]
    assert 'aria-valuemax="2"' in result["html"]
    assert 'aria-valuetext="0 of 2 required questions answered"' in result["html"]
    assert "0 of 2 required questions answered" in result["html"]


def test_project_detail_shows_response_count_to_owner(tmp_path):
    """Owner sees response count badge in project header; non-owners do not (fixes #327)."""
    owner_data = {
        "project": {
            "id": 1,
            "title": "Owner's App",
            "description": "App description",
            "response_count": 4,
            "image_url": None,
            "url": None,
        },
        "question": {
            "id": 1,
            "text": "What do you think?",
            "is_active": True,
            "project_id": 1,
        },
        "is_owner": True,
    }
    non_owner_data = {
        "project": {
            "id": 2,
            "title": "Visitor's App",
            "description": "App description",
            "response_count": 4,
            "image_url": None,
            "url": None,
        },
        "question": {
            "id": 2,
            "text": "What do you think?",
            "is_active": True,
            "project_id": 2,
        },
        "is_owner": False,
    }

    owner_res = run(tmp_path, "project_detail.html", [{"fn": "renderProject", "args": [owner_data, []]}], read={"byId": "content"})
    assert "owner-response-count" in owner_res["html"]
    assert "4 responses" in owner_res["html"]

    non_owner_res = run(tmp_path, "project_detail.html", [{"fn": "renderProject", "args": [non_owner_data, []]}], read={"byId": "content"})
    assert "owner-response-count" not in non_owner_res["html"]


def test_owner_view_replaces_feedback_form_with_owner_banner(tmp_path):
    """An owner never gets the feedback section: no "Your feedback" label,
    no form controls — instead a PROJECT OWNER note that links to the
    results page (fixes #814). A non-owner still sees the form."""
    owner_data = {
        "project": {
            "id": 1,
            "title": "Owner's App",
            "description": "App description",
            "response_count": 1,
            "image_url": None,
            "url": None,
        },
        "question": {
            "id": 1,
            "text": "What do you think?",
            "is_active": True,
            "project_id": 1,
        },
        "is_owner": True,
    }
    owner_html = run(
        tmp_path, "project_detail.html",
        [{"fn": "renderProject", "args": [owner_data, []]}],
        read={"byId": "content"},
    )["html"]

    # The banner replaces the whole feedback section.
    assert '<div class="eyebrow">Project owner</div>' in owner_html
    assert "This is your project" in owner_html
    assert 'href="/project/1/results"' in owner_html
    assert 'class="response-form-card"' in owner_html

    # Nothing of the form leaks through: no label, no container, no controls.
    assert '<div class="eyebrow">Your feedback</div>' not in owner_html
    assert 'id="response-form"' not in owner_html
    assert 'name="clarity"' not in owner_html
    assert "Submit feedback" not in owner_html


    non_owner_html = run(
        tmp_path, "project_detail.html",
        [{"fn": "renderProject", "args": [PROJECT, []]}],
        read={"byId": "content"},
    )["html"]

    # A visitor (no is_owner flag) still gets the label and the full form.
    assert '<div class="eyebrow">Your feedback</div>' in non_owner_html
    assert 'id="response-form"' in non_owner_html
    assert 'id="owner-note"' not in non_owner_html


def test_feedback_form_suggestion_textarea_has_maxlength(tmp_path):
    """The suggestion textarea caps input at 2000 characters to match the API schema (fixes #279)."""
    result = run(
        tmp_path,
        "project_detail.html",
        [{"fn": "renderProject", "args": [PROJECT, []]}],
        read={"byId": "content"},
    )
    assert '<textarea class="form-textarea" id="suggestion" maxlength="2000"' in result["html"]


def test_server_error_events_carry_the_request_id_for_log_correlation(tmp_path):
    """A failed submit reports the server's X-Request-ID with its error events.

    Analytics can only say *that* a submission failed. Echoing the request id
    lets the ``feedback_submit_error`` event be joined to the server log line
    that recorded the status, without storing anything about the visitor.
    """
    fetch = {
        "/api/projects/1/responses": {
            "status": 500,
            "body": {"detail": "Boom on the server"},
            "headers": {"X-Request-ID": "req-abc-123"},
        },
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    server_error = events(result, "feedback_submit_server_error")
    legacy_error = events(result, "feedback_submit_error")
    assert len(server_error) == 1
    assert len(legacy_error) == 1
    for event in (server_error[0], legacy_error[0]):
        assert "request_id=req-abc-123" in event["url"]
    # The reference is visible to the person who might report the failure.
    assert "Reference: req-abc-123" in result["ids"]["message"]
    # The correlation id is not a place for the visitor's own words.
    assert "private" not in server_error[0]["url"]


def test_an_invalid_request_id_is_not_forwarded(tmp_path):
    """A header that is not the server's id shape is dropped, not echoed."""
    fetch = {
        "/api/projects/1/responses": {
            "status": 500,
            "body": {"detail": "Boom"},
            "headers": {"X-Request-ID": "bad id; drop table"},
        },
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=fetch,
        location="/project/1",
    )

    for event in events(result, "feedback_submit_error"):
        assert "request_id=" not in event["url"]
    assert "bad id" not in result["ids"]["message"]


# ---------------------------------------------------------------------------
# Share this project after a successful feedback submission (#1034)
# ---------------------------------------------------------------------------

SHARE_PROJECT_URL = "http://testserver/project/1"
SHARE_POST = (
    "I just shared my project, Sentry bot, on Critique and would love some "
    "honest feedback.\n\nMy question: Is the alerting clear enough?\n\n"
    + SHARE_PROJECT_URL
)


def _share_fetch(status=201, body=None):
    return {
        "/api/projects/1/responses": {"status": status, "body": body or {}},
        "/api/projects/1": {"status": 200, "body": PROJECT},
    }


def _success_share_controls(result):
    """The feedback success state's Share toggle and dedicated panel."""
    created = result["createdMeta"]
    toggle = next(
        (m for m in created if m.get("id") == "feedback-share-toggle"), None
    )
    panel = next(
        (m for m in created if m.get("id") == "feedback-share-panel"), None
    )
    return toggle, panel


def test_success_shows_an_accessible_lazy_share_action_and_renders_existing_panel(
    tmp_path,
):
    result = run(
        tmp_path,
        "project_detail.html",
        submit([{"clickCreatedContaining": "Share this project"}]),
        fetch=_share_fetch(),
        location="/project/1",
    )

    toggle, panel = _success_share_controls(result)
    assert toggle is not None, result["createdMeta"]
    assert toggle["tag"].lower() == "button"
    assert toggle["type"] == "button"
    assert toggle["text"] == "Share this project"
    assert "btn btn-secondary" in (toggle["className"] or "")
    assert panel is not None
    assert result["flags"]["feedback-share-toggle"]["ariaExpanded"] == "true"
    assert result["flags"]["feedback-share-panel"]["hidden"] is False

    # The existing shared implementation rendered the actions inside the
    # dedicated panel, with the live project's data.
    group = next(
        m for m in result["createdMeta"] if m.get("className") == "share-panel-actions"
    )
    assert group["role"] == "group"
    assert group["ariaLabel"] == "Share Sentry bot"
    assert any(
        m.get("className") == "share-grid" for m in result["createdMeta"]
    )
    anchors = [m for m in result["createdMeta"] if (m.get("tag") or "").lower() == "a"]
    x = next(a for a in anchors if a.get("text") == "X")
    reddit = next(a for a in anchors if a.get("text") == "Reddit")
    assert x["href"].startswith("https://twitter.com/intent/tweet?text=")
    assert unquote(x["href"].split("text=", 1)[1]) == SHARE_POST
    assert x["ariaLabel"] == "Share this project on X"
    assert reddit["href"].startswith("https://www.reddit.com/submit?url=")
    params = reddit["href"].split("?", 1)[1].split("&")
    assert unquote(params[0].split("=", 1)[1]) == SHARE_PROJECT_URL
    assert unquote(params[1].split("title=", 1)[1]) == "Sentry bot"
    for label in ("Copy link", "Copy post"):
        assert any(m.get("text") == label for m in result["createdMeta"])

    # Success copy and the existing onward actions remain intact.
    assert_success_privacy_copy(result["ids"]["message"])
    assert any(
        m.get("id") == "discover-more-projects"
        and m.get("href") == "/discover"
        for m in result["createdMeta"]
    )
    assert any(
        m.get("ariaLabel") == "Dismiss confirmation"
        for m in result["createdMeta"]
    )
    assert help_links(result)

    assert len(events(result, "share_ui_shown")) == 1
    assert events(result, "share_option_clicked") == []
    assert len(events(result, "feedback_submit")) == 1
    assert events(result, "feedback_submit_error") == []


def test_success_share_action_is_lazy_and_tracks_shown_only_once(tmp_path):
    before = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=_share_fetch(),
        location="/project/1",
    )
    toggle, panel = _success_share_controls(before)
    assert toggle is not None and panel is not None
    assert before["flags"]["feedback-share-toggle"]["ariaExpanded"] == "false"
    assert before["flags"]["feedback-share-panel"]["hidden"] is True
    assert events(before, "share_ui_shown") == []
    assert not any(
        m.get("className") == "share-panel-actions"
        for m in before["createdMeta"]
    )
    assert not any(m.get("text") == "X" for m in before["createdMeta"])

    result = run(
        tmp_path,
        "project_detail.html",
        submit(
            [
                {"clickCreatedContaining": "Share this project"},
                {"clickCreatedContaining": "Share this project"},
                {"clickCreatedContaining": "Share this project"},
            ]
        ),
        fetch=_share_fetch(),
        location="/project/1",
    )
    assert result["flags"]["feedback-share-panel"]["hidden"] is False
    assert result["flags"]["feedback-share-toggle"]["ariaExpanded"] == "true"
    assert len(events(result, "share_ui_shown")) == 1
    assert (
        sum(
            1
            for m in result["createdMeta"]
            if m.get("className") == "share-panel-actions"
        )
        == 1
    )
    assert (
        sum(
            1
            for m in result["createdMeta"]
            if (m.get("tag") or "").lower() == "a" and m.get("text") == "X"
        )
        == 1
    )


def test_success_share_actions_use_the_shared_copy_and_platform_behavior(tmp_path):
    result = run(
        tmp_path,
        "project_detail.html",
        submit(
            [
                {"clickCreatedContaining": "Share this project"},
                {"clickCreatedContaining": "Copy link"},
                {"clickCreatedContaining": "Copy post"},
                {"clickCreatedContaining": "X"},
            ]
        ),
        fetch=_share_fetch(),
        location="/project/1",
    )

    assert result["clipboard"] == [SHARE_PROJECT_URL, SHARE_POST]
    assert len(result["opened"]) == 1
    opened = result["opened"][0]
    assert opened["url"].startswith("https://twitter.com/intent/tweet?text=")
    assert unquote(opened["url"].split("text=", 1)[1]) == SHARE_POST
    assert "noopener" in (opened["features"] or "")
    assert len(events(result, "share_ui_shown")) == 1
    assert len(events(result, "share_copy_link")) == 1
    assert len(events(result, "share_copy_post")) == 1
    assert len(events(result, "share_option_clicked")) == 1


def test_success_share_uses_native_device_share_when_supported(tmp_path):
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {
                "evaluate": (
                    "navigator.share = function(payload) { "
                    "window.__sharedPayload = payload; return Promise.resolve(); }; "
                    "navigator.canShare = function() { return true; }; true"
                )
            },
            *FILL_FORM,
            {"submitId": "response-form"},
            {"clickCreatedContaining": "Share this project"},
            {"clickCreatedContaining": "Share via device"},
            {"evaluate": "window.__sharedPayload", "as": "sharedPayload"},
        ],
        fetch=_share_fetch(),
        location="/project/1",
    )

    payload = result["values"]["sharedPayload"]
    assert payload["title"] == "Sentry bot"
    assert payload["url"] == SHARE_PROJECT_URL
    assert payload["text"] == SHARE_POST
    assert len(events(result, "share_ui_shown")) == 1
    assert len(events(result, "share_option_clicked")) == 1


def test_success_share_falls_back_to_card_row_without_duplicate_tracking(tmp_path):
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {
                "evaluate": (
                    "delete window.CritiqueShare.renderSharePanel; "
                    "typeof window.CritiqueShare.renderCardShareRow"
                ),
                "as": "fallback",
            },
            *FILL_FORM,
            {"submitId": "response-form"},
            {"clickCreatedContaining": "Share this project"},
        ],
        fetch=_share_fetch(),
        location="/project/1",
    )

    assert result["values"]["fallback"] == "function"
    assert result["flags"]["feedback-share-panel"]["hidden"] is False
    assert any(
        m.get("className") == "share-grid card-share"
        for m in result["createdMeta"]
    )
    assert len(events(result, "share_ui_shown")) == 1
    assert events(result, "share_option_clicked") == []


def test_share_action_is_absent_before_submission_and_after_validation_errors(
    tmp_path,
):
    initial = run(
        tmp_path,
        "project_detail.html",
        [{"fn": "renderProject", "args": [PROJECT, []]}],
        fetch=_share_fetch(),
        location="/project/1",
        read={"byId": "content"},
    )
    assert "feedback-share-toggle" not in initial["html"]
    assert "Share this project" not in initial["html"]
    assert events(initial, "share_ui_shown") == []

    client_validation = run(
        tmp_path,
        "project_detail.html",
        [{"submitId": "response-form"}],
        fetch=_share_fetch(),
        location="/project/1",
    )
    toggle, panel = _success_share_controls(client_validation)
    assert toggle is None and panel is None
    assert (
        "Please answer both required questions before submitting."
        in client_validation["ids"]["message"]
    )
    assert events(client_validation, "share_ui_shown") == []
    assert events(client_validation, "feedback_submit_attempt") == []

    server_validation = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=_share_fetch(
            422,
            {"detail": "Validation failed"},
        ),
        location="/project/1",
    )
    toggle, panel = _success_share_controls(server_validation)
    assert toggle is None and panel is None
    assert "Feedback submitted successfully!" not in server_validation["ids"]["message"]
    assert events(server_validation, "share_ui_shown") == []
    assert len(events(server_validation, "feedback_submit_error")) == 1


def test_share_action_is_absent_after_server_errors(tmp_path):
    result = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch=_share_fetch(500, {"detail": "Boom on the server"}),
        location="/project/1",
    )

    toggle, panel = _success_share_controls(result)
    assert toggle is None and panel is None
    assert "Feedback submitted successfully!" not in result["ids"]["message"]
    assert "Something went wrong on our side" in result["ids"]["message"]
    assert events(result, "share_ui_shown") == []
    assert len(events(result, "feedback_submit_error")) == 1


def test_share_action_is_absent_in_409_and_already_responded_states(tmp_path):
    duplicate = run(
        tmp_path,
        "project_detail.html",
        submit(),
        fetch={
            "/api/projects/1/responses": {
                "status": 409,
                "body": {"detail": "You have already responded to this question"},
            },
            "/api/projects/1": {"status": 200, "body": PROJECT},
        },
        location="/project/1",
    )
    toggle, panel = _success_share_controls(duplicate)
    assert toggle is None and panel is None
    assert duplicate["flags"]["message"]["className"] == "response-done"
    assert "Feedback submitted successfully!" not in duplicate["ids"]["message"]
    assert events(duplicate, "share_ui_shown") == []

    responded_project = dict(PROJECT, has_responded=True)
    server_responded = run(
        tmp_path,
        "project_detail.html",
        [{"fn": "renderProject", "args": [responded_project, []]}],
        fetch=_share_fetch(),
        location="/project/1",
    )
    toggle, panel = _success_share_controls(server_responded)
    assert toggle is None and panel is None
    assert (
        "Feedback submitted successfully!" not in server_responded["ids"]["message"]
    )
    assert events(server_responded, "share_ui_shown") == []


def test_missing_or_failing_critique_share_does_not_break_the_success_state(
    tmp_path,
):
    missing = run(
        tmp_path,
        "project_detail.html",
        [
            {"evaluate": "delete window.CritiqueShare; typeof window.CritiqueShare", "as": "missing"},
            *FILL_FORM,
            {"submitId": "response-form"},
        ],
        fetch=_share_fetch(),
        location="/project/1",
    )
    assert missing["values"]["missing"] == "undefined"
    toggle, panel = _success_share_controls(missing)
    assert toggle is None and panel is None
    assert_success_privacy_copy(missing["ids"]["message"])
    assert any(
        m.get("id") == "discover-more-projects" and m.get("href") == "/discover"
        for m in missing["createdMeta"]
    )
    assert any(
        m.get("ariaLabel") == "Dismiss confirmation"
        for m in missing["createdMeta"]
    )
    assert help_links(missing)

    failing = run(
        tmp_path,
        "project_detail.html",
        [
            *FILL_FORM,
            {"submitId": "response-form"},
            {
                "evaluate": (
                    "window.CritiqueShare.renderSharePanel = function() { "
                    "throw new Error('broken share'); }; true"
                )
            },
            {"clickCreatedContaining": "Share this project"},
        ],
        fetch=_share_fetch(),
        location="/project/1",
    )
    toggle, panel = _success_share_controls(failing)
    assert toggle is None and panel is None
    assert_success_privacy_copy(failing["ids"]["message"])
    assert any(
        m.get("id") == "discover-more-projects" and m.get("href") == "/discover"
        for m in failing["createdMeta"]
    )
    assert help_links(failing)
    assert events(failing, "share_ui_shown") == []


def test_success_share_interaction_keeps_written_suggestions_private(tmp_path):
    suggestion_text = "PrivateSuggestionOnlyMakerSees"
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"fn": "setCurrentUserId", "args": ["42"]},
            {
                "evaluate": (
                    "document.getElementById('suggestion').value = "
                    + json.dumps(suggestion_text)
                    + "; true"
                )
            },
            *FILL_FORM,
            {"submitId": "response-form"},
            {"clickCreatedContaining": "Share this project"},
            {"clickCreatedContaining": "Copy post"},
            {"clickCreatedContaining": "X"},
        ],
        fetch=_share_fetch(),
        location="/project/1",
    )

    assert_success_privacy_copy(result["ids"]["message"])
    assert result["clipboard"] == [SHARE_POST]
    assert len(result["opened"]) == 1
    assert (
        unquote(result["opened"][0]["url"].split("text=", 1)[1]) == SHARE_POST
    )
    for request in result["requests"]:
        if (
            request["method"] == "POST"
            and request["url"].endswith("/api/projects/1/responses")
        ):
            continue
        assert suggestion_text not in str(request.get("url") or "")
        assert suggestion_text not in str(request.get("body") or "")
    for html in result["ids"].values():
        assert suggestion_text not in str(html)
    for html in result["created"]:
        assert suggestion_text not in str(html)
    for store in result["storage"].values():
        for value in store.values():
            assert suggestion_text not in str(value)
    assert len(events(result, "share_ui_shown")) == 1
    assert len(events(result, "share_copy_post")) == 1
    assert len(events(result, "share_option_clicked")) == 1


def test_success_share_action_preserves_links_accessibility_focus_and_dismissal(
    tmp_path,
):
    result = run(
        tmp_path,
        "project_detail.html",
        submit(
            [
                {
                    "evaluate": (
                        "document.querySelector('.confirmation-dismiss-btn').focus(); true"
                    ),
                    "as": "focused",
                },
                {"clickCreatedContaining": "Share this project"},
                {
                    "evaluate": (
                        "document.getElementById('message').getAttribute('aria-live')"
                    ),
                    "as": "message_live",
                },
                {
                    "evaluate": (
                        "var btn = document.querySelector('.confirmation-dismiss-btn'); "
                        "btn.onclick(); document.getElementById('message').style.display"
                    ),
                    "as": "dismissed_display",
                },
            ]
        ),
        fetch=_share_fetch(),
        location="/project/1",
    )

    toggle, panel = _success_share_controls(result)
    assert toggle is not None and panel is not None
    assert toggle["tag"].lower() == "button"
    assert toggle["type"] == "button"
    assert toggle["text"] == "Share this project"
    # Opening the panel must not move keyboard focus away from the control
    # the visitor was already on.
    assert result["focused"]["className"] == "confirmation-dismiss-btn"
    assert result["flags"]["feedback-share-panel"]["hidden"] is False
    assert result["values"]["dismissed_display"] == "none"
    assert result["flags"]["message"]["role"] == "status"
    assert result["values"]["message_live"] == "polite"
    assert_success_privacy_copy(result["ids"]["message"])
    assert any(
        m.get("id") == "discover-more-projects"
        and m.get("href") == "/discover"
        and m.get("text") == "Discover more projects"
        for m in result["createdMeta"]
    )
    assert any(
        m.get("ariaLabel") == "Dismiss confirmation"
        for m in result["createdMeta"]
    )
    assert help_links(result)


def test_project_detail_timeout_and_retry_recovery(tmp_path):
    """Project detail load timeout shows actionable message and recovers on retry."""
    setup_timeout = """
    window.__detailAttempts = 0;
    window.CritiqueUI.fetchWithTimeout = function(url) {
        if (url.indexOf('/responses') !== -1) {
            return Promise.resolve({ ok: true, status: 200, json: function() { return Promise.resolve([]); } });
        }
        window.__detailAttempts += 1;
        if (window.__detailAttempts === 1) {
            var err = new Error('Request timed out');
            err.name = 'AbortError';
            err.isTimeout = true;
            return Promise.reject(err);
        }
        return Promise.resolve({
            ok: true,
            status: 200,
            json: function() {
                return Promise.resolve({
                    project: {
                        id: 1,
                        title: 'Recovered Project',
                        description: 'Works after retry',
                        url: 'https://example.com'
                    },
                    question: { id: 10, text: 'Is it clear?' },
                    is_owner: false,
                    has_responded: false
                });
            }
        });
    };
    """
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"evaluate": setup_timeout},
            {"fn": "loadProject", "args": []},
            {"evaluate": "document.getElementById('content').children.map(function(c) { return c.innerHTML; }).join('')", "as": "timeout_html"},
            {"fn": "loadProject", "args": []},
            {"evaluate": "document.getElementById('content').innerHTML", "as": "retry_html"},
        ],
        location="/project/1",
    )
    assert "This is taking too long" in result["values"]["timeout_html"]
    assert "Recovered Project" in result["values"]["retry_html"]


def test_project_detail_responses_timeout_and_retry(tmp_path):
    """Responses timeout shows timeout copy and recovers when Retry is clicked."""
    setup_responses_timeout = """
    window.__responsesAttempts = 0;
    window.CritiqueUI.fetchWithTimeout = function(url) {
        if (url.indexOf('/responses') === -1) {
            return Promise.resolve({
                ok: true,
                status: 200,
                json: function() {
                    return Promise.resolve({
                        project: {
                            id: 1,
                            title: 'Detail Project',
                            description: 'Desc',
                            url: 'https://example.com'
                        },
                        question: { id: 10, text: 'Is it clear?' },
                        is_owner: false,
                        has_responded: false
                    });
                }
            });
        }
        window.__responsesAttempts += 1;
        if (window.__responsesAttempts === 1) {
            var err = new Error('Request timed out');
            err.name = 'AbortError';
            err.isTimeout = true;
            return Promise.reject(err);
        }
        return Promise.resolve({
            ok: true,
            status: 200,
            json: function() {
                return Promise.resolve([
                    { clarity: 'very_clear', would_use: 'yes', suggestion: 'Recovered note' }
                ]);
            }
        });
    };
    """
    result = run(
        tmp_path,
        "project_detail.html",
        [
            {"evaluate": setup_responses_timeout},
            {"fn": "loadProject", "args": []},
            {"evaluate": "document.getElementById('responses-section').innerHTML", "as": "timeout_html"},
            {"dispatchEventId": "responses-retry", "eventType": "click"},
            {"evaluate": "window.__wait = function() { return new Promise(function(r) { setTimeout(r, 10); }); };"},
            {"fn": "window.__wait", "args": []},
            {"evaluate": "document.getElementById('responses-section').innerHTML", "as": "retry_html"},
        ],
        location="/project/1",
    )
    assert "Written feedback is taking too long to load." in result["values"]["timeout_html"]
    assert "Recovered note" in result["values"]["retry_html"]
