"""The two forms: what the visitor sees, and what the APIs receive.

Phases 4, 5 and 11 of the UX pass. The project form had grown flat -- every
field in one column with the question, the only reason to submit, lost among
them -- and the feedback page read like an open-ended questionnaire. The
project form now reads project -> about it -> your question -> optional (the
question carrying the only accent), and the feedback page reads as a brief
task with an end: what am I reviewing, three numbered questions, submit. One
form, one page -- no wizard, no dialog.

Nothing about the submissions changed: same field names, same limits as the
schemas in ``backend/app/schemas.py``, same CSRF header, same draft-then-gate
behaviour on 401. Structure is asserted against the source; behaviour runs
through the Node rendering harness.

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

HOMEPAGE_URL = "/api/projects/?page=1&page_size=6"
SUBMIT_URL = "/api/projects/"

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

# Values are set the way a visitor types them: the harness reads element
# values directly, and the submit handler builds its payload from them.
FILL_PROJECT = [
    {
        "evaluate": (
            "document.getElementById('title').value = 'Akiya Scout'; "
            "document.getElementById('description').value = 'Scans listings for abandoned houses'; "
            "document.getElementById('url').value = 'https://akiya-scout.example'; "
            "document.getElementById('image_url').value = ''; "
            "document.getElementById('question').value = 'Is the price shown up front?'; "
            "'filled'"
        ),
        "as": "filled",
    },
    {"submitId": "project-form"},
]


def run(tmp_path, page, calls, fetch=None, location="/", read=None, session=None):
    """Execute the page's scripts and return the harness result."""
    scenario = {
        "page": (FRONTEND_DIR / page).as_posix(),
        "calls": calls,
        "read": read or {"created": True},
        "fetch": fetch or {},
        "location": location,
        "sessionStorage": session or {},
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
    return [
        r
        for r in result["requests"]
        if (i := r["url"].find(marker)) != -1
        and (i + len(marker) == len(r["url"]) or r["url"][i + len(marker)] == "&")
    ]


def posts(result):
    """The project submissions themselves (analytics also posts, elsewhere)."""
    return [
        r for r in result["requests"]
        if r["method"] == "POST" and r["url"] == SUBMIT_URL
    ]


def page_source(page):
    return (FRONTEND_DIR / page).read_text(encoding="utf-8")


def project_form(source):
    """The markup between the form's tags, nothing else on the page."""
    import re
    match = re.search(r'<form[^>]*\bid="project-form"[^>]*>', source)
    assert match, "no form with id=project-form"
    start = match.start()
    return source[start:source.index("</form>", start)]


@pytest.mark.parametrize("question", [
    "Is the main purpose of this website clear within the first 5 seconds?",
    "Which part of this onboarding flow feels confusing?",
    "Does my portfolio communicate my skills and experience clearly?",
    "Is the navigation easy to understand?",
    "Would you understand what this product offers and who it is for?",
])
def test_question_example_fills_focuses_and_saves_without_submitting(tmp_path, question):
    result = run(tmp_path, "index.html", [
        {"fn": "renderQuestionExamples"},
        {"clickCreatedContaining": question},
        {"evaluate": "document.getElementById('question').value", "as": "question"},
        {"evaluate": "document.getElementById('question-examples').children.map(b => b.type)", "as": "types"},
    ])
    assert result["values"]["question"] == question
    assert result["values"]["types"] == ["button", "button", "button", "button", "button"]
    assert result["focused"]["id"] == "question"
    assert json.loads(result["storage"]["session"]["critique_project_draft"])["question"] == question
    assert posts(result) == []


def test_selected_question_can_be_edited_and_saved(tmp_path):
    result = run(tmp_path, "index.html", [
        {"fn": "renderQuestionExamples"},
        {"clickCreatedContaining": "Is the main purpose of this website clear within the first 5 seconds?"},
        {"evaluate": "document.getElementById('question').value = 'Is the export button easy to find?'; saveProjectDraft();"},
    ])
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["question"] == "Is the export button easy to find?"
    assert posts(result) == []


def tag_with_id(html, field_id):
    """The opening tag of `field_id`, whatever order its attributes are in."""
    match = re.search(r'<[a-z]+[^>]*\bid="' + re.escape(field_id) + r'"[^>]*>', html)
    assert match, f"no element with id={field_id!r}"
    return match.group(0)


def first_rule_body(source, selector):
    """The declarations of the first `selector { ... }` in the stylesheet."""
    match = re.search(re.escape(selector) + r"\s*\{", source)
    assert match, selector
    return source[match.end():source.index("}", match.end())]


def mobile_blocks(source):
    """Bodies of every phone-width media query in the stylesheet."""
    blocks = []
    for match in re.finditer(r"@media[^{]*max-width:\s*600px[^{]*\{", source):
        depth = 1
        index = match.end()
        while index < len(source) and depth:
            if source[index] == "{":
                depth += 1
            elif source[index] == "}":
                depth -= 1
            index += 1
        blocks.append(source[match.end():index - 1])
    return blocks


# ---------------------------------------------------------------------------
# The project form's hierarchy and validation (Phase 5 / Phase 11)
# ---------------------------------------------------------------------------


def test_project_form_walks_project_then_about_then_question_then_optional():
    """Reading order is the layout: the eye never has to guess what's next."""
    form = project_form(page_source("index.html"))

    marks = [
        "Share your project",
        ">Project</h3>",
        ">About it</h3>",
        ">Your question</h3>",
        ">Optional</h3>",
        "Submit for feedback",
    ]
    positions = [form.index(mark) for mark in marks]
    assert positions == sorted(positions), marks


def test_project_form_keeps_every_field_the_api_needs():
    """Names and limits as the schemas enforce them (schemas.py: 200/5000/500/500/500)."""
    form = project_form(page_source("index.html"))

    title = tag_with_id(form, "title")
    assert 'name="title"' in title and "required" in title
    assert 'type="text"' in title and 'maxlength="200"' in title

    url = tag_with_id(form, "url")
    assert 'name="url"' in url and 'type="url"' in url and 'maxlength="500"' in url
    # Option B (#191): URL matches the optional backend field — label tells the truth.
    assert "required" not in url
    assert re.search(
        r'for="url">[^<]*<span class="form-optional-tag">optional</span>', form
    )

    description = tag_with_id(form, "description")
    assert 'name="description"' in description and 'maxlength="5000"' in description
    assert "required" not in description
    assert re.search(
        r'for="description">[^<]*<span class="form-optional-tag">optional</span>', form
    )

    question = tag_with_id(form, "question")
    assert 'name="question"' in question and "required" in question
    assert 'maxlength="500"' in question

    image_url = tag_with_id(form, "image_url")
    assert 'name="image_url"' in image_url and 'maxlength="500"' in image_url
    # The screenshot stays optional: an unanswered field never blocks a submit.
    assert "required" not in image_url

    assert "(required)" in form  # title + question still required
    assert form.count("form-optional-tag") >= 3  # url, description, image_url


def test_project_form_gives_the_question_the_only_accent():
    """One accent in the whole form, and it belongs to the question."""
    form = project_form(page_source("index.html"))

    assert form.count("section-heading-accent") == 1
    assert '<h3 class="section-heading section-heading-accent">Your question</h3>' in form
    assert 'class="form-section form-question-section"' in form
    assert '<h3 class="section-heading">Optional</h3>' in form
    assert 'class="form-section form-optional"' in form


def test_screenshot_helper_text_is_short_and_never_repeats_itself():
    """The optional screenshot field gets one benefit line and one how-to line.

    The label plus its badge already say the field is optional, so the helper
    text must not restate that -- and the example lives in the placeholder
    instead of a third paragraph.
    """
    page = page_source("index.html")
    match = re.search(
        r'<label class="form-label" for="image_url">.*?</div>', page, re.S
    )
    assert match, "screenshot form group not found"
    group = match.group(0)

    assert "Project screenshot" in group
    assert "form-optional-tag" in group
    assert group.count("form-helper") == 2, "helper text must not pile up"
    assert "Help others see what you've built." in group
    assert (
        "Paste a direct https:// image link. Leave blank if you don't have one."
        in group
    )
    assert 'placeholder="https://example.com/screenshot.png"' in group

    # The repetitive copy this replaced is gone for good.
    assert "add a screenshot so builders" not in page
    assert "Have a public screenshot?" not in page
    assert "https://your-site.com/screenshot.png" not in page

    # The field contract itself is untouched: optional direct image URL.
    image_url = tag_with_id(page, "image_url")
    assert 'type="url"' in image_url and 'maxlength="500"' in image_url
    assert "required" not in image_url


def test_the_project_post_carries_the_csrf_header():
    """The API rejects these posts without it (test_csrf.py), so the page sends it."""
    assert "'X-CSRF-Token': csrfToken" in page_source("index.html")
    assert "'X-CSRF-Token': csrfToken" in page_source("project_detail.html")


# ---------------------------------------------------------------------------
# Submitting it (Phase 11: project submission validation)
# ---------------------------------------------------------------------------


def test_project_form_submits_the_payload_the_api_expects(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        FILL_PROJECT,
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {
                "status": 201,
                "body": {
                    "project": {
                        "id": 9,
                        "title": "Akiya Scout",
                        "description": "Scans listings for abandoned houses",
                        "url": "https://akiya-scout.example",
                        "image_url": None,
                        "response_count": 0,
                    },
                    "question": {
                        "id": 9,
                        "project_id": 9,
                        "text": "Is the price shown up front?",
                        "is_active": True,
                    },
                },
            },
        },
    )

    assert result["values"]["filled"] == "filled"
    sent = posts(result)
    assert len(sent) == 1, result["requests"]

    payload = json.loads(sent[0]["body"])
    assert payload["project_data"] == {
        "title": "Akiya Scout",
        "description": "Scans listings for abandoned houses",
        "url": "https://akiya-scout.example",
        "image_url": None,
    }
    assert payload["question_data"] == {"text": "Is the price shown up front?"}
    # The success is recorded, reported as the live-project state (the share
    # section lives inside it), and leaves no draft behind.
    assert len(events(result, "project_submit")) == 1
    seen = [m["text"] for m in result["createdMeta"] if m.get("text")]
    assert "Your project is live" in seen
    assert "critique_project_draft" not in result["storage"]["session"]


def test_an_anonymous_project_submission_keeps_the_draft_and_offers_sign_in(tmp_path):
    """401 is the designed gate, for this form too: kept draft, no dead end."""
    result = run(
        tmp_path,
        "index.html",
        FILL_PROJECT,
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {"status": 401, "body": {"detail": "Not authenticated"}},
        },
    )

    assert len(posts(result)) == 1, result["requests"]

    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout"
    assert draft["question"] == "Is the price shown up front?"

    html = " ".join(result["created"])
    assert "Almost there" in html
    assert "Your project is ready to submit." in html
    assert "Continue with GitHub" in html and "Continue with email" in html
    # Inline in the form, never an overlay.
    assert "modal-backdrop" not in html
    assert len(events(result, "login_prompt_shown")) == 1
    # Nothing failed: the gate is not a submit error.
    assert "alert-error" not in result["flags"]["message"]["className"]


def test_a_stale_session_project_submission_keeps_the_draft(tmp_path):
    """403 means refresh; the refresh must not empty the form."""
    result = run(
        tmp_path,
        "index.html",
        FILL_PROJECT,
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {"status": 403, "body": {"detail": "CSRF failed"}},
        },
    )

    assert len(posts(result)) == 1, result["requests"]
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout"
    assert draft["question"] == "Is the price shown up front?"
    assert "Session expired." in result["ids"]["message"]


def test_a_stale_session_project_submission_offers_a_refresh(tmp_path):
    """The homepage 403 also gets a Refresh and retry button that keeps the project (#295)."""
    result = run(
        tmp_path,
        "index.html",
        [
            *FILL_PROJECT,
            {"evaluate": "location.reload = function () { window.__reloads = (window.__reloads || 0) + 1; }; true", "as": "stubbed"},
            {"evaluate": "document.getElementById('title').value = 'Akiya Scout 2'; true", "as": "edited"},
            {"clickCreatedContaining": "Refresh and retry"},
            {"evaluate": "window.__reloads || 0", "as": "reloads"},
        ],
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {"status": 403, "body": {"detail": "CSRF failed"}},
        },
    )

    assert len(posts(result)) == 1, result["requests"]
    assert result["values"]["reloads"] == 1
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout 2"
    assert result["storage"]["session"]["critique_session_retry"] == "1"


def test_a_second_stale_session_right_after_refreshing_gets_a_stable_message(tmp_path):
    """A 403 again straight after Refresh and retry does not offer the same
    reload in a loop: the visitor is told what to do instead (#295)."""
    result = run(
        tmp_path,
        "index.html",
        FILL_PROJECT,
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {"status": 403, "body": {"detail": "CSRF failed"}},
        },
        session={"critique_session_retry": "1"},
    )

    message = result["ids"]["message"]
    assert "still could not be confirmed" in message and "Sign out and back in" in message
    assert not any("Refresh and retry" in html for html in result["created"])
    assert "critique_session_retry" not in result["storage"]["session"]  # it lasts one load
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout"


def test_a_failed_project_submission_shows_the_detail_not_raw_json(tmp_path):
    """The API's detail sentence is shown; the response body is never
    stringified into the visitor's error message (#225)."""
    result = run(
        tmp_path,
        "index.html",
        FILL_PROJECT,
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {
                "status": 400,
                "body": {"detail": "Title is already taken"},
            },
        },
    )

    message = result["flags"]["message"]
    assert "alert-error" in message["className"]
    assert result["ids"]["message"] == "Title is already taken"
    # No fragment of the raw response body reaches the visitor.
    assert "detail" not in result["ids"]["message"]


def test_a_validation_failure_names_the_field_without_leaking_json(tmp_path):
    """422 detail is a list of objects; stringifying it would dump JSON at the
    visitor, so one field-specific sentence is used instead (#225)."""
    result = run(
        tmp_path,
        "index.html",
        FILL_PROJECT,
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {
                "status": 422,
                "body": {
                    "detail": [
                        {
                            "loc": ["body", "project_data", "title"],
                            "msg": "Field required",
                            "type": "value_error.missing",
                        }
                    ]
                },
            },
        },
    )

    message = result["flags"]["message"]
    assert "alert-error" in message["className"]
    assert result["ids"]["message"] == (
        "Add a project title, then try again. Your answers are still here."
    )
    assert "value_error" not in result["ids"]["message"]
    assert "project_data" not in result["ids"]["message"]
    # The failure also persists the words for a reload, not just this render.
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout"
    assert draft["question"] == "Is the price shown up front?"


# ---------------------------------------------------------------------------
# Maker activation sprint 2: less friction before and after submission
# ---------------------------------------------------------------------------


def test_form_sets_expectations_and_question_guidance_before_submit():
    form_html = project_form(page_source("index.html"))

    # No template is forced; the guidance just names what a good answer needs.
    assert "One specific question gets a useful answer." in form_html
    assert "Name the part you want reviewed, not the whole project." in form_html
    # The sign-in expectation sits next to the button, not only in the hero.
    assert "You'll sign in when you submit." in form_html


def test_typing_saves_the_draft_without_waiting_for_sign_in(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [
            {
                "evaluate": (
                    "document.getElementById('title').value = 'Akiya Scout'; "
                    "document.getElementById('question').value = 'Is the price clear?'; "
                    "'filled'"
                ),
                "as": "filled",
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
        ],
        fetch={HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}}},
    )

    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout"
    assert draft["question"] == "Is the price clear?"
    assert posts(result) == []


def test_a_draft_is_restored_on_a_normal_page_load(tmp_path):
    draft = json.dumps({"title": "Akiya Scout", "question": "Is the price clear?"})
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": "document.getElementById('title').value", "as": "title"},
            {"evaluate": "document.getElementById('question').value", "as": "question"},
        ],
        fetch={HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}}},
        session={"critique_project_draft": draft},
    )

    assert result["values"]["title"] == "Akiya Scout"
    assert result["values"]["question"] == "Is the price clear?"
    # Restoration alone is not a sign-in.
    assert events(result, "login_success") == []


def test_resume_flag_still_tracks_the_real_sign_in(tmp_path):
    draft = json.dumps({"title": "Akiya Scout", "question": "Is the price clear?"})
    result = run(
        tmp_path,
        "index.html",
        [
            {"fn": "restoreProjectDraftOnLoad"},
            {"evaluate": "document.getElementById('title').value", "as": "title"},
        ],
        fetch={HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}}},
        location="/?resume=project_submit",
        session={"critique_project_draft": draft},
    )

    assert result["values"]["title"] == "Akiya Scout"
    assert len(events(result, "login_success")) == 1


def test_rate_limit_error_explains_the_wait_and_keeps_answers(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        FILL_PROJECT,
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {
                "status": 429,
                "body": {"detail": "Too many requests. Please slow down."},
                "headers": {"Retry-After": "42"},
            },
        },
    )

    assert result["ids"]["message"] == (
        "Too many submissions. Try again in 42 seconds. Your answers are still here."
    )
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout"
    assert draft["question"] == "Is the price shown up front?"


def test_network_failure_saves_the_draft_and_reassures(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        FILL_PROJECT,
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {"networkError": True, "message": "Failed to fetch", "body": {}},
        },
    )

    assert result["ids"]["message"] == "Network error. Your answers are still here."
    assert "Failed to fetch" not in result["ids"]["message"]
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout"
    assert draft["question"] == "Is the price shown up front?"


# ---------------------------------------------------------------------------
# The feedback page's hierarchy (Phase 4)
# ---------------------------------------------------------------------------


def test_feedback_form_reads_as_a_brief_task_not_a_wizard(tmp_path):
    result = run(
        tmp_path,
        "project_detail.html",
        [{"fn": "renderProject", "args": [PROJECT, []]}],
        location="/project/1",
    )
    html = result["ids"]["content"]

    # What am I reviewing, in order, before anything is asked of the visitor.
    marks = [
        "Sentry bot",
        "Watches your logs",
        "The Maker's Question",
        "Is the alerting clear enough?",
        "Your feedback",
        "1. How clear is it?",
        "2. Would you use it?",
        "3. What would you change?",
        "Submit feedback",
    ]
    positions = [html.index(mark) for mark in marks]
    assert positions == sorted(positions), marks

    # One form, three numbered questions, one page: no wizard, no dialog.
    assert html.count("<form") == 1
    assert html.count("1. ") == 1
    assert "modal-backdrop" not in " ".join(result["created"])


# ---------------------------------------------------------------------------
# Light on a phone (Phase 11: mobile form behavior)
# ---------------------------------------------------------------------------


def test_project_form_is_lightweight_on_mobile():
    source = page_source("index.html")
    mobile = " ".join(mobile_blocks(source))

    # The reduction lives in the phone breakpoint: the same rules, tightened...
    assert ".form-section" in mobile
    assert "margin-bottom: var(--space-4)" in mobile
    assert ".form-question-section" in mobile
    assert "padding: var(--space-4)" in mobile
    # ...while the desktop rule above the breakpoint keeps its room.
    assert "margin-bottom: var(--space-5)" in first_rule_body(source, ".form-section")


def test_feedback_form_is_lightweight_on_mobile():
    source = page_source("project_detail.html")
    mobile = " ".join(mobile_blocks(source))

    assert ".response-form-card" in mobile
    assert "padding: var(--space-4)" in mobile
    assert ".form-section" in mobile
    assert ".question-block" in mobile
    # Same reduction against the roomier desktop rules.
    assert "padding: var(--space-6)" in first_rule_body(source, ".response-form-card")
    assert "padding: var(--space-5)" in first_rule_body(source, ".question-block")


# ---------------------------------------------------------------------------
# Live character counters (Phase 5 / #767)
# ---------------------------------------------------------------------------


def test_project_form_markup_contains_char_counters():
    """Assert the HTML source contains character count elements associated with inputs."""
    source = page_source("index.html")
    assert 'id="title-char-count"' in source
    assert 'id="question-char-count"' in source
    assert 'aria-describedby="title-char-count"' in source
    assert 'aria-describedby="question-char-count"' in source
    assert "form-char-count" in source


def test_project_form_char_counters_start_at_zero(tmp_path):
    """The title and question fields expose live character counters starting at 0/200 and 0/500."""
    result = run(
        tmp_path,
        "index.html",
        [
            {"fn": "syncProjectFormCharCounts"},
            {
                "evaluate": "document.getElementById('title-char-count').textContent",
                "as": "title_counter",
            },
            {
                "evaluate": "document.getElementById('question-char-count').textContent",
                "as": "question_counter",
            },
        ],
        fetch={HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}}},
    )
    assert result["values"]["title_counter"] == "0/200"
    assert result["values"]["question_counter"] == "0/500"


def test_project_form_char_counters_update_on_input(tmp_path):
    """Typing into title and question updates character counters live."""
    script = (
        "document.getElementById('title').value = 'Akiya Scout'; "
        "document.getElementById('question').value = 'Is the price clear?'; "
        "syncProjectFormCharCounts(); "
        "'updated'"
    )
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": script, "as": "script_result"},
            {
                "evaluate": "document.getElementById('title-char-count').textContent",
                "as": "title_counter",
            },
            {
                "evaluate": "document.getElementById('question-char-count').textContent",
                "as": "question_counter",
            },
        ],
        fetch={HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}}},
    )
    assert result["values"]["title_counter"] == "11/200"
    assert result["values"]["question_counter"] == "19/500"


def test_project_form_char_counters_reflect_restored_draft(tmp_path):
    """Restoring a draft updates the counters so they do not show stale counts."""
    seed = (
        "sessionStorage.setItem('critique_project_draft', JSON.stringify("
        "{title: 'Akiya Scout', question: 'Is the price clear?'}))"
    )
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": seed, "as": "seeded"},
            {"fn": "restoreProjectDraft"},
            {
                "evaluate": "document.getElementById('title-char-count').textContent",
                "as": "title_counter",
            },
            {
                "evaluate": "document.getElementById('question-char-count').textContent",
                "as": "question_counter",
            },
        ],
        fetch={HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}}},
    )
    assert result["values"]["title_counter"] == "11/200"
    assert result["values"]["question_counter"] == "19/500"





def test_project_submit_uses_safe_analytics_wrapper():
    """Project create analytics must be wrapped so failures never interrupt submit."""
    text = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    assert "function safeTrack(name)" in text
    start = text.index("function safeTrack(name)")
    end = text.index("safeTrack('project_create_attempt');", start)
    block = text[start:end]
    assert "window.CritiqueAnalytics" in block
    assert "trackEvent" in block
    assert "catch (_)" in block or "catch(_" in block
    assert "safeTrack('project_create_attempt')" in text
    assert "safeTrack('project_submit')" in text
    assert "safeTrack('project_create_network_error')" in text
    assert "safeTrack('project_create_unauthorized')" in text


# ---------------------------------------------------------------------------
# Visible draft save status and Clear draft action (#1028)
# ---------------------------------------------------------------------------


DRAFT_FIELDS = ["title", "description", "url", "image_url", "question"]
FULL_DRAFT = {
    "title": "Akiya Scout",
    "description": "Scans listings for abandoned houses",
    "url": "https://akiya-scout.example",
    "image_url": "https://cdn.example/akiya-scout.png",
    "question": "Is the price shown up front?",
}
EMPTY_FIELDS = ["", "", "", "", ""]


def field_values_expression():
    return (
        "['title','description','url','image_url','question']"
        ".map(function(id) { return document.getElementById(id).value; })"
    )


def homepage_fetch():
    return {HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}}}


TITLE_FOCUS_SPY = (
    "var titleField = document.getElementById('title');"
    "window.__titleFocused = false;"
    "var originalTitleFocus = titleField.focus;"
    "titleField.focus = function () {"
    "window.__titleFocused = true;"
    "return originalTitleFocus.apply(titleField, arguments);"
    "};"
    "true"
)


def test_project_draft_status_controls_are_accessible_and_quiet():
    form = project_form(page_source("index.html"))

    status = tag_with_id(form, "project-draft-status")
    assert "draft-status" in status and "hidden" in status

    status_text = tag_with_id(form, "project-draft-status-text")
    assert 'role="status"' in status_text
    assert 'aria-live="polite"' in status_text
    assert 'aria-atomic="true"' in status_text

    clear = tag_with_id(form, "clear-project-draft")
    assert 'type="button"' in clear
    assert "hidden" in clear
    assert re.search(
        r'<button[^>]*id="clear-project-draft"[^>]*>Clear draft</button>', form
    )

    announcement = tag_with_id(form, "project-draft-announcement")
    assert 'class="sr-only"' in announcement
    assert 'role="status"' in announcement
    assert 'aria-live="polite"' in announcement


def test_empty_project_form_with_no_draft_hides_status_and_clear_action(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": field_values_expression(), "as": "fields"},
            {"evaluate": "projectFormDirty", "as": "dirty"},
        ],
        fetch=homepage_fetch(),
    )

    assert result["flags"]["project-draft-status"]["hidden"] is True
    assert result["flags"]["clear-project-draft"]["hidden"] is True
    assert result["ids"]["project-draft-status-text"] == ""
    assert result["values"]["fields"] == EMPTY_FIELDS
    assert result["values"]["dirty"] is False
    assert "critique_project_draft" not in result["storage"]["session"]
    assert posts(result) == []


@pytest.mark.parametrize(
    "field_id,value",
    [
        ("title", "Akiya Scout"),
        ("description", "Scans listings for abandoned houses"),
        ("url", "https://akiya-scout.example"),
        ("image_url", "https://cdn.example/akiya-scout.png"),
        ("question", "Is the price shown up front?"),
    ],
)
def test_changing_each_project_field_shows_saved_status_and_persists_draft(
    tmp_path, field_id, value
):
    result = run(
        tmp_path,
        "index.html",
        [
            {
                "evaluate": (
                    "document.getElementById(" + json.dumps(field_id) + ").value = "
                    + json.dumps(value) + "; true"
                )
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "status",
            },
            {
                "evaluate": "document.getElementById('project-draft-status').hidden",
                "as": "hidden",
            },
            {"evaluate": "projectFormDirty", "as": "dirty"},
        ],
        fetch=homepage_fetch(),
    )

    assert result["values"]["status"] == "Draft saved in this tab"
    assert result["values"]["hidden"] is False
    assert result["flags"]["clear-project-draft"]["hidden"] is False
    assert result["values"]["dirty"] is True
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert set(draft) == set(DRAFT_FIELDS)
    assert draft[field_id] == value
    for other in DRAFT_FIELDS:
        if other != field_id:
            assert draft[other] == ""
    assert posts(result) == []


def test_page_load_restores_every_field_and_shows_restored_status(tmp_path):
    draft_json = json.dumps(FULL_DRAFT)
    result = run(
        tmp_path,
        "index.html",
        [
            {"fn": "restoreProjectDraft"},
            {"evaluate": field_values_expression(), "as": "fields"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "status",
            },
            {
                "evaluate": "document.getElementById('project-draft-status').hidden",
                "as": "hidden",
            },
        ],
        fetch=homepage_fetch(),
        session={"critique_project_draft": draft_json},
    )

    assert result["values"]["fields"] == [FULL_DRAFT[f] for f in DRAFT_FIELDS]
    assert result["values"]["status"] == "Draft restored"
    assert result["values"]["hidden"] is False
    assert result["flags"]["clear-project-draft"]["hidden"] is False
    # No changes to the draft still leave the stored payload untouched.
    assert result["storage"]["session"]["critique_project_draft"] == draft_json
    assert posts(result) == []


def test_editing_a_restored_draft_switches_status_to_saved(tmp_path):
    draft_json = json.dumps(FULL_DRAFT)
    result = run(
        tmp_path,
        "index.html",
        [
            {
                "evaluate": (
                    "document.getElementById('title').value = 'Akiya Scout revised'; true"
                )
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "status",
            },
        ],
        fetch=homepage_fetch(),
        session={"critique_project_draft": draft_json},
    )

    assert result["values"]["status"] == "Draft saved in this tab"
    draft = json.loads(result["storage"]["session"]["critique_project_draft"])
    assert draft["title"] == "Akiya Scout revised"
    assert draft["image_url"] == FULL_DRAFT["image_url"]
    assert draft["description"] == FULL_DRAFT["description"]


def test_draft_status_stays_stable_across_keystrokes(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": "document.getElementById('title').value = 'A'; true"},
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "first",
            },
            {"evaluate": "document.getElementById('title').value = 'Ak'; true"},
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "second",
            },
            {
                "evaluate": "document.getElementById('project-draft-announcement').textContent",
                "as": "announcement",
            },
        ],
        fetch=homepage_fetch(),
    )

    assert result["values"]["first"] == "Draft saved in this tab"
    assert result["values"]["second"] == result["values"]["first"]
    assert result["values"]["announcement"] == ""


def test_changes_reverted_to_empty_original_values_remove_draft_and_hide_status(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [
            {
                "evaluate": (
                    "document.getElementById('title').value = 'Akiya Scout'; "
                    "document.getElementById('description').value = 'Scans listings'; "
                    "document.getElementById('image_url').value = 'https://cdn.example/shot.png'; "
                    "true"
                )
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "saved_status",
            },
            {"evaluate": "projectFormDirty", "as": "saved_dirty"},
            {
                "evaluate": (
                    "document.getElementById('title').value = ''; "
                    "document.getElementById('description').value = ''; "
                    "document.getElementById('image_url').value = ''; "
                    "true"
                )
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "reverted_status",
            },
            {
                "evaluate": "document.getElementById('project-draft-status').hidden",
                "as": "reverted_hidden",
            },
            {"evaluate": "projectFormDirty", "as": "reverted_dirty"},
        ],
        fetch=homepage_fetch(),
    )

    assert result["values"]["saved_status"] == "Draft saved in this tab"
    assert result["values"]["saved_dirty"] is True
    assert result["values"]["reverted_status"] == ""
    assert result["values"]["reverted_hidden"] is True
    assert result["values"]["reverted_dirty"] is False
    assert "critique_project_draft" not in result["storage"]["session"]


def test_reverting_edits_to_restored_values_keeps_the_saved_draft(tmp_path):
    draft_json = json.dumps(FULL_DRAFT)
    result = run(
        tmp_path,
        "index.html",
        [
            {
                "evaluate": (
                    "document.getElementById('title').value = 'Temporary title'; "
                    "document.getElementById('image_url').value = 'https://cdn.example/temp.png'; "
                    "true"
                )
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": (
                    "document.getElementById('title').value = 'Akiya Scout'; "
                    "document.getElementById('image_url').value = 'https://cdn.example/akiya-scout.png'; "
                    "true"
                )
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "status",
            },
            {
                "evaluate": "document.getElementById('project-draft-status').hidden",
                "as": "hidden",
            },
        ],
        fetch=homepage_fetch(),
        session={"critique_project_draft": draft_json},
    )

    assert result["values"]["status"] == "Draft saved in this tab"
    assert result["values"]["hidden"] is False
    assert json.loads(result["storage"]["session"]["critique_project_draft"]) == FULL_DRAFT


@pytest.mark.parametrize(
    "draft",
    [
        {"title": "Akiya Scout"},
        FULL_DRAFT,
    ],
)
def test_clear_draft_button_resets_fields_counters_storage_and_focus(tmp_path, draft):
    result = run(
        tmp_path,
        "index.html",
        [
            {
                "evaluate": (
                    "document.getElementById('title').value = 'Akiya Scout revised'; true"
                )
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
            {"evaluate": "projectFormDirty", "as": "dirty_before"},
            {"evaluate": TITLE_FOCUS_SPY, "as": "spy_ready"},
            {"clickId": "clear-project-draft"},
            {"evaluate": "window.__titleFocused", "as": "title_focused"},
            {"evaluate": field_values_expression(), "as": "fields"},
            {
                "evaluate": (
                    "['title-char-count','question-char-count']"
                    ".map(function(id) { return document.getElementById(id).textContent; })"
                ),
                "as": "counters",
            },
            {
                "evaluate": "document.getElementById('project-draft-status').hidden",
                "as": "hidden",
            },
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "status",
            },
            {
                "evaluate": "document.getElementById('project-draft-announcement').textContent",
                "as": "announcement",
            },
            {"evaluate": "projectFormDirty", "as": "dirty_after"},
        ],
        fetch=homepage_fetch(),
        session={"critique_project_draft": json.dumps(draft)},
    )

    assert result["values"]["dirty_before"] is True
    assert result["values"]["title_focused"] is True
    assert result["values"]["fields"] == EMPTY_FIELDS
    assert result["values"]["counters"] == ["0/200", "0/500"]
    assert result["values"]["hidden"] is True
    assert result["flags"]["clear-project-draft"]["hidden"] is True
    assert result["values"]["status"] == ""
    assert "Draft cleared" in result["values"]["announcement"]
    assert result["values"]["dirty_after"] is False
    assert "critique_project_draft" not in result["storage"]["session"]
    assert result["focused"] is not None
    assert posts(result) == []


def test_reloading_after_clearing_draft_keeps_fields_and_storage_empty(tmp_path):
    cleared = run(
        tmp_path,
        "index.html",
        [{"clickId": "clear-project-draft"}],
        fetch=homepage_fetch(),
        session={"critique_project_draft": json.dumps(FULL_DRAFT)},
    )
    assert "critique_project_draft" not in cleared["storage"]["session"]

    reloaded = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": field_values_expression(), "as": "fields"},
            {
                "evaluate": "document.getElementById('project-draft-status').hidden",
                "as": "hidden",
            },
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "status",
            },
        ],
        fetch=homepage_fetch(),
        session=cleared["storage"]["session"],
    )

    assert reloaded["values"]["fields"] == EMPTY_FIELDS
    assert reloaded["values"]["hidden"] is True
    assert reloaded["values"]["status"] == ""
    assert "critique_project_draft" not in reloaded["storage"]["session"]
    assert posts(reloaded) == []


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps({field: "" for field in DRAFT_FIELDS}),
        "{not valid json",
        json.dumps(["not", "an", "object"]),
    ],
)
def test_empty_or_corrupt_saved_draft_is_cleaned_without_showing_status(tmp_path, raw):
    result = run(
        tmp_path,
        "index.html",
        [{"evaluate": field_values_expression(), "as": "fields"}],
        fetch=homepage_fetch(),
        session={"critique_project_draft": raw},
    )

    assert result["values"]["fields"] == EMPTY_FIELDS
    assert result["flags"]["project-draft-status"]["hidden"] is True
    assert result["ids"]["project-draft-status-text"] == ""
    assert "critique_project_draft" not in result["storage"]["session"]
    assert posts(result) == []


def test_storage_write_failure_shows_unsaved_state_and_clear_still_resets(tmp_path):
    result = run(
        tmp_path,
        "index.html",
        [
            {
                "evaluate": (
                    "sessionStorage.setItem = function () { throw new Error('quota'); }; true"
                )
            },
            {
                "evaluate": (
                    "document.getElementById('image_url').value = "
                    "'https://cdn.example/shot.png'; true"
                )
            },
            {"dispatchEventId": "project-form", "eventType": "input"},
            {
                "evaluate": "document.getElementById('project-draft-status-text').textContent",
                "as": "status",
            },
            {
                "evaluate": "document.getElementById('project-draft-status').hidden",
                "as": "hidden",
            },
            {"evaluate": "projectFormDirty", "as": "dirty"},
            {"evaluate": TITLE_FOCUS_SPY, "as": "spy_ready"},
            {"clickId": "clear-project-draft"},
            {"evaluate": "window.__titleFocused", "as": "title_focused"},
            {"evaluate": field_values_expression(), "as": "fields"},
            {
                "evaluate": "document.getElementById('project-draft-status').hidden",
                "as": "hidden_after",
            },
            {"evaluate": "projectFormDirty", "as": "dirty_after"},
        ],
        fetch=homepage_fetch(),
    )

    assert result["values"]["status"] == "Draft couldn't be saved in this tab."
    assert result["values"]["hidden"] is False
    assert result["values"]["dirty"] is True
    assert result["values"]["title_focused"] is True
    assert result["values"]["fields"] == EMPTY_FIELDS
    assert result["values"]["hidden_after"] is True
    assert result["values"]["dirty_after"] is False
    assert "critique_project_draft" not in result["storage"]["session"]
    assert result["focused"] is not None
    assert posts(result) == []


def test_project_creation_idempotency_replay_and_isolation(auth_client):
    """Same Idempotency-Key replays existing project & single publish event."""
    from app.database import SessionLocal
    from app.models import AnalyticsEvent, Project

    payload = {
        "project_data": {"title": "Idem App", "description": "Desc"},
        "question_data": {"text": "Is it clear?"},
    }
    headers = {"Idempotency-Key": "idem-key-123"}
    r1 = auth_client.post("/api/projects/", json=payload, headers=headers)
    assert r1.status_code == 201
    p1 = r1.json()

    r2 = auth_client.post("/api/projects/", json=payload, headers=headers)
    assert r2.status_code == 201
    p2 = r2.json()
    assert p2["project"]["id"] == p1["project"]["id"]
    assert p2["question"]["id"] == p1["question"]["id"]

    r3 = auth_client.post(
        "/api/projects/",
        json=payload,
        headers={"Idempotency-Key": "idem-key-456"},
    )
    assert r3.status_code == 201
    assert r3.json()["project"]["id"] != p1["project"]["id"]

    r_bad = auth_client.post(
        "/api/projects/",
        json=payload,
        headers={"Idempotency-Key": "   "},
    )
    assert r_bad.status_code == 400

    db = SessionLocal()
    try:
        pub_events = (
            db.query(AnalyticsEvent)
            .filter(
                AnalyticsEvent.event_name == "project_published",
                AnalyticsEvent.project_id == p1["project"]["id"],
            )
            .count()
        )
        assert pub_events == 1
        assert db.query(Project).filter(Project.id == p1["project"]["id"]).count() == 1

        from app.auth import get_current_user
        from app.main import app
        from app.models import User

        other = User(github_id=888002, username="other_maker")
        db.add(other)
        db.commit()
        db.refresh(other)
        prev_override = app.dependency_overrides.get(get_current_user)
        app.dependency_overrides[get_current_user] = lambda: other
        try:
            r_other = auth_client.post("/api/projects/", json=payload, headers=headers)
            assert r_other.status_code == 201
            assert r_other.json()["project"]["id"] != p1["project"]["id"]
        finally:
            if prev_override is not None:
                app.dependency_overrides[get_current_user] = prev_override
            else:
                app.dependency_overrides.pop(get_current_user, None)
    finally:
        db.close()
        cleanup_db = SessionLocal()
        try:
            from app.models import Question
            cleanup_db.query(AnalyticsEvent).delete()
            cleanup_db.query(Question).delete()
            cleanup_db.query(Project).delete()
            cleanup_db.commit()
        finally:
            cleanup_db.close()


def test_project_form_reuses_idempotency_key_on_retry(tmp_path):
    """Retrying after a network error reuses the exact same Idempotency-Key."""
    capture_headers = """
    window.__postKeys = [];
    var origFetch = globalThis.fetch;
    globalThis.fetch = function(url, opts) {
        if (typeof url === 'string' && url.indexOf('/api/projects/') === 0 && opts && opts.method === 'POST') {
            window.__postKeys.push((opts.headers && opts.headers['Idempotency-Key']) || '');
        }
        return origFetch(url, opts);
    };
    """
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": capture_headers},
            *FILL_PROJECT,
            {"dispatchEventId": "project-form", "eventType": "submit"},
            {"evaluate": "window.__postKeys", "as": "keys"},
        ],
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: [
                {"networkError": True},
                {"status": 201, "body": {"project": {"id": 99, "title": "My App"}, "question": {"id": 1, "text": "Clear?"}}},
            ],
        },
    )
    keys = result["values"]["keys"]
    assert len(keys) == 2
    assert keys[0] and keys[0] == keys[1]


def test_project_form_reuses_idempotency_key_after_reload(tmp_path):
    """An Idempotency-Key persisted in sessionStorage is reused after a reload."""
    capture_headers = """
    window.__postKeys = [];
    var origFetch = globalThis.fetch;
    globalThis.fetch = function(url, opts) {
        if (typeof url === 'string' && url.indexOf('/api/projects/') === 0 && opts && opts.method === 'POST') {
            window.__postKeys.push((opts.headers && opts.headers['Idempotency-Key']) || '');
        }
        return origFetch(url, opts);
    };
    """
    first_load = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": capture_headers},
            *FILL_PROJECT,
            {"evaluate": "window.__postKeys", "as": "keys"},
        ],
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {"networkError": True},
        },
    )
    first_key = first_load["values"]["keys"][0]
    assert first_key
    assert first_load["storage"]["session"].get("critique_project_idempotency_key") == first_key

    second_load = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": capture_headers},
            *FILL_PROJECT,
            {"evaluate": "window.__postKeys", "as": "keys"},
        ],
        session=dict(first_load["storage"]["session"]),
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: {"status": 201, "body": {"project": {"id": 99, "title": "My App"}, "question": {"id": 1, "text": "Clear?"}}},
        },
    )
    assert second_load["values"]["keys"] == [first_key]
    assert "critique_project_idempotency_key" not in second_load["storage"]["session"]


def test_project_form_clears_idempotency_key_on_draft_reset(tmp_path):
    """Clearing the draft removes the stored Idempotency-Key so a new project gets a fresh key."""
    capture_headers = """
    window.__postKeys = [];
    var origFetch = globalThis.fetch;
    globalThis.fetch = function(url, opts) {
        if (typeof url === 'string' && url.indexOf('/api/projects/') === 0 && opts && opts.method === 'POST') {
            window.__postKeys.push((opts.headers && opts.headers['Idempotency-Key']) || '');
        }
        return origFetch(url, opts);
    };
    """
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": capture_headers},
            *FILL_PROJECT,
            {"clickId": "clear-project-draft"},
            {"evaluate": "sessionStorage.getItem('critique_project_idempotency_key')", "as": "after_clear"},
            *FILL_PROJECT,
            {"evaluate": "window.__postKeys", "as": "keys"},
        ],
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: [
                {"networkError": True},
                {"status": 201, "body": {"project": {"id": 99, "title": "New App"}, "question": {"id": 1, "text": "Clear?"}}},
            ],
        },
    )
    assert result["values"]["after_clear"] is None
    keys = result["values"]["keys"]
    assert len(keys) == 2
    assert keys[0] and keys[1] and keys[0] != keys[1]


def test_project_form_rotates_idempotency_key_when_edited_after_failure(tmp_path):
    """Editing the form after a failed submit rotates the Idempotency-Key."""
    capture_headers = """
    window.__postKeys = [];
    var origFetch = globalThis.fetch;
    globalThis.fetch = function(url, opts) {
        if (typeof url === 'string' && url.indexOf('/api/projects/') === 0 && opts && opts.method === 'POST') {
            window.__postKeys.push((opts.headers && opts.headers['Idempotency-Key']) || '');
        }
        return origFetch(url, opts);
    };
    """
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": capture_headers},
            *FILL_PROJECT,
            {"dispatchEventId": "project-form", "eventType": "input"},
            {"dispatchEventId": "project-form", "eventType": "submit"},
            {"evaluate": "window.__postKeys", "as": "keys"},
        ],
        fetch={
            HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}},
            SUBMIT_URL: [
                {"networkError": True},
                {"status": 201, "body": {"project": {"id": 99, "title": "Edited App"}, "question": {"id": 1, "text": "Clear?"}}},
            ],
        },
    )
    keys = result["values"]["keys"]
    assert len(keys) == 2
    assert keys[0] and keys[1] and keys[0] != keys[1]


def test_project_creation_integrity_error_race_replays_existing(auth_client, monkeypatch):
    """Concurrent IntegrityError on insert rolls back and replays winner's project+question."""
    from app.models import Project
    from sqlalchemy.orm import Session

    payload = {
        "project_data": {"title": "Race App", "description": "Desc"},
        "question_data": {"text": "Is it clear?"},
    }
    headers = {"Idempotency-Key": "race-key-001"}
    r1 = auth_client.post("/api/projects/", json=payload, headers=headers)
    assert r1.status_code == 201
    p1 = r1.json()

    orig_query = Session.query
    calls = {"n": 0}

    def racing_query(self, *entities, **kwargs):
        q = orig_query(self, *entities, **kwargs)
        if entities and entities[0] is Project and calls["n"] == 0:
            calls["n"] += 1

            class _MissFirst:
                def filter(self, *a, **kw):
                    return self

                def first(self):
                    return None

            return _MissFirst()
        return q

    monkeypatch.setattr(Session, "query", racing_query)
    try:
        r2 = auth_client.post("/api/projects/", json=payload, headers=headers)
        assert r2.status_code == 201
        p2 = r2.json()
        assert p2["project"]["id"] == p1["project"]["id"]
        assert p2["question"]["id"] == p1["question"]["id"]
    finally:
        from app.database import SessionLocal
        from app.models import AnalyticsEvent, Question
        cleanup_db = SessionLocal()
        try:
            cleanup_db.query(AnalyticsEvent).delete()
            cleanup_db.query(Question).delete()
            cleanup_db.query(Project).delete()
            cleanup_db.commit()
        finally:
            cleanup_db.close()

def test_project_form_timeout_shows_message_and_reuses_key(tmp_path):
    """Project submit timeout shows timeout copy, re-enables button, and keeps Idempotency-Key."""
    setup_timeout = """
    window.__submitKeys = [];
    window.__submitAttempts = 0;
    window.CritiqueUI.fetchWithTimeout = function(url, opts) {
        if (typeof url === 'string' && url.indexOf('/api/projects/') === 0 && opts && opts.method === 'POST') {
            window.__submitKeys.push((opts.headers && opts.headers['Idempotency-Key']) || '');
            window.__submitAttempts += 1;
            if (window.__submitAttempts === 1) {
                var err = new Error('Request timed out');
                err.name = 'AbortError';
                err.isTimeout = true;
                return Promise.reject(err);
            }
            return Promise.resolve({
                ok: true,
                status: 201,
                json: function() {
                    return Promise.resolve({ project: { id: 99, title: 'My App' }, question: { id: 1, text: 'Clear?' } });
                }
            });
        }
        return Promise.resolve({ ok: true, status: 200, json: function() { return Promise.resolve({ total: 0, items: [] }); } });
    };
    """
    result = run(
        tmp_path,
        "index.html",
        [
            {"evaluate": setup_timeout},
            *FILL_PROJECT,
            {"evaluate": "document.getElementById('message').textContent", "as": "timeout_msg"},
            {"evaluate": "document.getElementById('submit-btn').disabled", "as": "btn_disabled"},
            {"dispatchEventId": "project-form", "eventType": "submit"},
            {"evaluate": "window.__submitKeys", "as": "keys"},
        ],
        fetch={HOMEPAGE_URL: {"status": 200, "body": {"total": 0, "items": []}}},
    )
    assert "taking too long" in result["values"]["timeout_msg"]
    assert result["values"]["btn_disabled"] is False
    keys = result["values"]["keys"]
    assert len(keys) == 2 and keys[0] and keys[0] == keys[1]

