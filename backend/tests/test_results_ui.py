"""Regression tests for the feedback results page rendering.

The results page renders every state through its own inline JavaScript, so
these tests exercise the real code path: the Node harness executes the page
and the assertions run against the exact HTML assigned to innerHTML.

Requires `node` on PATH; the whole module is skipped when it is missing.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
FRONTEND_DIR = REPO_DIR / "frontend"
HARNESS = Path(__file__).resolve().parent / "frontend_render_harness.js"


def test_each_frontend_page_has_one_top_level_heading():
    for page in sorted(FRONTEND_DIR.glob("*.html")):
        html = page.read_text(encoding="utf-8")
        headings = re.findall(r"<h1(?:\s|>)", html, flags=re.IGNORECASE)
        assert len(headings) == 1, f"{page.name} has {len(headings)} <h1> headings"


def test_no_page_hardcodes_a_test_count():
    """Every hard-coded count drifts (#73, #164, #182, #229): the public pages
    and scripts must never claim a number of passing tests."""
    static_dir = REPO_DIR / "static"
    offenders = []
    for folder in (FRONTEND_DIR, static_dir):
        for page in sorted(folder.glob("*.html")):
            text = page.read_text(encoding="utf-8")
            if re.search(r"\d[\d,]*\s*\+?\s*tests?\s+passing", text, flags=re.IGNORECASE):
                offenders.append(page.name)
    assert not offenders, f"hard-coded test count in: {', '.join(offenders)}"


pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(
        shutil.which("node") is None,
        reason="node is required to run the frontend rendering harness",
    ),
]


def run(tmp_path, page, calls, read=None, fetch=None, location="/"):
    """Run the page's real JS in Node and return the full harness result."""
    scenario = {
        "page": (FRONTEND_DIR / page).as_posix(),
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
        timeout=120,
    )
    assert proc.returncode == 0, f"harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["errors"] == [], f"page script errors: {result['errors']}"
    return result


def render_results(tmp_path, data, location="/project/1/results"):
    """Render the results page for `data` the way the page's loader does."""
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "countResponses", "args": [data]},
            {"fn": "renderPage", "args": [data]},
        ],
        read={"byId": "content"},
        location=location,
    )
    html = result["html"]
    assert html.strip(), "page rendered no HTML"
    return html


def results_data(
    total,
    clarity,
    would_use,
    owner=False,
    responses=None,
    title="Sample Project",
    question="Would you understand this in 10 seconds?",
):
    """Build the payload GET /api/projects/{id}/results returns.

    `clarity` and `would_use` are the percentage dicts the backend sends
    (rounded to one decimal), exactly as calculated by calculate_stats().
    """
    return {
        "project_title": title,
        "question_text": question,
        "is_owner": owner,
        "responses": responses or [],
        "stats": {"total": total, "clarity": clarity, "would_use": would_use},
    }


def mixed_stats():
    """A 3-response distribution: 2 very clear/confusing + 1 confusing/no."""
    return (
        {"very_clear": 66.7, "mostly_clear": 0, "confusing": 33.3},
        {"yes": 66.7, "maybe": 0, "no": 33.3},
    )


# ---------------------------------------------------------------------------
# Header, summary cards, and bars
# ---------------------------------------------------------------------------


def test_mixed_results_show_header_question_counts_and_bars(tmp_path):
    clarity, would_use = mixed_stats()
    data = results_data(
        3,
        clarity,
        would_use,
        owner=True,
        responses=[
            {"id": 1, "clarity": "very_clear", "would_use": "yes",
             "suggestion": "Clear and useful."},
            {"id": 2, "clarity": "very_clear", "would_use": "yes",
             "suggestion": "Nice work."},
            {"id": 3, "clarity": "confusing", "would_use": "no",
             "suggestion": None},
        ],
    )
    html = render_results(tmp_path, data)

    # Compact header: section title, project name, question, exact total.
    assert "<h1>Feedback results</h1>" in html
    assert "3 total responses" in html
    assert "Sample Project" in html
    assert "Would you understand this in 10 seconds?" in html

    # Every category shows its percentage and its exact count of the total.
    assert "66.7% · 2 of 3" in html
    assert "33.3% · 1 of 3" in html
    assert "0% · 0 of 3" in html

    # The most common answer is called out in each summary card header.
    assert "Most common: </span>Very clear" in html
    assert "Most common: </span>Yes" in html

    # Sample-size note is present and flags the small sample.
    assert 'class="sample-note"' in html
    assert "Small sample" in html

    # Both actions are present and point at the right places.
    assert 'href="/project/1" class="btn btn-primary">Get more feedback' in html
    assert 'href="/discover" class="btn btn-secondary">Discover projects' in html


def test_results_share_is_one_collapsed_disclosure(tmp_path):
    """Sharing must not compete with the charts: one Share control, one
    compact panel, and reopening never duplicates its actions."""
    clarity, would_use = mixed_stats()
    data = results_data(3, clarity, would_use, owner=True)
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "countResponses", "args": [data]},
            {"fn": "renderPage", "args": [data]},
            {
                "evaluate": "document.querySelectorAll('.share-action').length",
                "as": "before",
            },
            {"clickId": "toggle-results-share"},
            {
                "evaluate": "document.querySelectorAll('.share-action').length",
                "as": "opened",
            },
            {"clickId": "toggle-results-share"},
            {"clickId": "toggle-results-share"},
            {
                "evaluate": "document.querySelectorAll('.share-action').length",
                "as": "reopened",
            },
        ],
        read={"byId": "content"},
        location="/project/1/results",
    )

    assert result["values"]["before"] == 0
    assert result["values"]["opened"] == 4
    assert result["values"]["reopened"] == 4
    assert result["flags"]["results-share-panel"]["hidden"] is False
    assert result["flags"]["toggle-results-share"]["ariaExpanded"] == "true"
    assert result["ids"]["content"].count('id="toggle-results-share"') == 1


def test_non_owner_with_responses_gets_give_feedback_cta(tmp_path):
    """A visitor on a public results page must not be told to get feedback (#902)."""
    clarity, would_use = mixed_stats()
    html = render_results(tmp_path, results_data(3, clarity, would_use, owner=False))

    assert 'href="/project/1" class="btn btn-primary">Give feedback</a>' in html
    assert "Get more feedback" not in html
    assert "Download CSV" not in html


def test_owner_with_responses_keeps_owner_actions(tmp_path):
    clarity, would_use = mixed_stats()
    html = render_results(tmp_path, results_data(3, clarity, would_use, owner=True))

    assert 'href="/project/1" class="btn btn-primary">Get more feedback</a>' in html
    assert 'id="download-csv-btn"' in html


def test_each_percentage_appears_exactly_once(tmp_path):
    """The old page repeated every percentage in a signal card and a bar.

    Distinct percentages per category make each visible mention countable:
    every number must appear once (in its bar) and nowhere else. The only
    other occurrence of a percentage is the bar fill's width, which is a
    style attribute, not rendered text.
    """
    data = results_data(
        3,
        {"very_clear": 66.7, "mostly_clear": 0, "confusing": 33.3},
        {"yes": 100, "maybe": 0, "no": 0},
    )
    html = render_results(tmp_path, data)

    assert html.count("66.7% · 2 of 3") == 1
    assert html.count("33.3% · 1 of 3") == 1
    assert html.count("100% · 3 of 3") == 1
    assert html.count("66.7%") == 2  # visible meta + fill width, nothing more
    assert html.count("3 total responses") == 1


def test_summary_cards_and_bars_are_semantic(tmp_path):
    clarity, would_use = mixed_stats()
    html = render_results(tmp_path, results_data(3, clarity, would_use))

    # Two labelled summary cards, bar lists as real lists, decorative track
    # hidden from assistive technology (the visible text carries the numbers).
    assert '<section class="summary-card" aria-labelledby="clarity-summary-title">' in html
    assert '<section class="summary-card" aria-labelledby="would-use-summary-title">' in html
    assert html.count('<ul class="bar-list">') == 2
    assert html.count('<div class="bar-track" aria-hidden="true">') == 6
    assert '<h2 id="clarity-summary-title">How clear is it?</h2>' in html
    assert '<h2 id="would-use-summary-title">Would you use it?</h2>' in html

    # No inline event handlers may ever be rendered (XSS invariant).
    assert " onclick=" not in html
    assert " onerror=" not in html


@pytest.mark.parametrize(
    "total, owner, sections",
    [
        (0, False, ["No feedback yet"]),
        (0, True, ["No feedback yet"]),
        (3, False, ["How clear is it?", "Would you use it?"]),
        (3, True, ["How clear is it?", "Would you use it?", "Written feedback"]),
    ],
)
def test_results_sections_are_h2_under_the_one_h1(tmp_path, total, owner, sections):
    """Screen reader users navigate by heading level: every top-level section of
    the results (empty state, summary cards, written feedback) is an h2 directly
    under the page's single h1, never an h3 (#925)."""
    clarity, would_use = mixed_stats() if total else ({"very_clear": 0, "mostly_clear": 0, "confusing": 0}, {"yes": 0, "maybe": 0, "no": 0})
    responses = [{"id": 1, "clarity": "very_clear", "would_use": "yes", "suggestion": "Add pricing."}] if total else None
    html = render_results(tmp_path, results_data(total, clarity, would_use, owner=owner, responses=responses))

    assert re.findall(r"<h1\b", html) == ["<h1"]
    assert "<h3" not in html
    assert [re.sub(r"<[^>]+>", "", h) for h in re.findall(r"<h2\b[^>]*>.*?</h2>", html)] == sections
    for target in re.findall(r'aria-labelledby="([^"]+)"', html):
        assert re.search(rf'<h2 id="{target}">', html), target


def test_rendered_output_escapes_user_controlled_content(tmp_path):
    """Quotes and angle brackets in title/question/suggestion stay literal."""
    data = results_data(
        1,
        {"very_clear": 100, "mostly_clear": 0, "confusing": 0},
        {"yes": 100, "maybe": 0, "no": 0},
        owner=True,
        title='t" onmouseover="alert(2)',
        question="Ampersand & <angle> check",
        responses=[
            {"id": 1, "clarity": "very_clear", "would_use": "yes",
             "suggestion": 'nice work" onmouseover="alert(9)'},
        ],
    )
    html = render_results(tmp_path, data)

    assert "onmouseover" in html  # the text round-trips...
    assert ' onmouseover="' not in html  # ...but never as a real attribute
    assert "&quot;" in html  # attribute-context escaping happened


# ---------------------------------------------------------------------------
# Zero, one, and larger response counts
# ---------------------------------------------------------------------------


def test_zero_responses_renders_visitor_empty_state(tmp_path):
    html = render_results(
        tmp_path,
        results_data(
            0,
            {"very_clear": 0, "mostly_clear": 0, "confusing": 0},
            {"yes": 0, "maybe": 0, "no": 0},
            owner=False,
        ),
    )

    assert "No feedback yet" in html
    assert "0 total responses" in html
    # The question is preserved even with no answers yet.
    assert "Would you understand this in 10 seconds?" in html
    assert "Be the first to give feedback on this project." in html
    assert 'href="/project/1" class="btn btn-primary">Give feedback</a>' in html
    assert 'href="/discover" class="btn btn-secondary">Discover projects</a>' in html
    assert "Share your project" not in html
    assert "Get more feedback" not in html


def test_zero_responses_renders_owner_empty_state(tmp_path):
    html = render_results(
        tmp_path,
        results_data(
            0,
            {"very_clear": 0, "mostly_clear": 0, "confusing": 0},
            {"yes": 0, "maybe": 0, "no": 0},
            owner=True,
        ),
    )

    assert "No feedback yet" in html
    assert "Share this link with 2" in html
    assert "people who can answer your question." in html
    assert 'id="owner-results-copy-link"' in html
    assert 'id="owner-results-share-project"' in html
    assert 'href="/project/1" class="btn btn-primary">Get more feedback</a>' in html
    assert 'href="/discover" class="btn btn-secondary">Discover projects</a>' in html
    assert "Be the first to give feedback on this project." not in html


def test_zero_responses_without_active_question_speaks_accurately(tmp_path):
    visitor_html = render_results(
        tmp_path,
        results_data(
            0,
            {"very_clear": 0, "mostly_clear": 0, "confusing": 0},
            {"yes": 0, "maybe": 0, "no": 0},
            owner=False,
            question=None,
        ),
    )
    assert "No feedback yet" in visitor_html
    assert "This project does not have an active question yet." in visitor_html
    assert 'href="/project/1" class="btn btn-primary">View project</a>' in visitor_html
    assert "Share your project" not in visitor_html
    assert "Be the first to give feedback" not in visitor_html

    owner_html = render_results(
        tmp_path,
        results_data(
            0,
            {"very_clear": 0, "mostly_clear": 0, "confusing": 0},
            {"yes": 0, "maybe": 0, "no": 0},
            owner=True,
            question=None,
        ),
    )
    assert "No feedback yet" in owner_html
    assert "This project has no active question yet." in owner_html
    assert 'href="/project/1" class="btn btn-primary">Open project</a>' in owner_html
    assert "Share your project" not in owner_html


def test_results_page_supports_print_styling_and_export_button(tmp_path):
    clarity, would_use = mixed_stats()
    html = render_results(tmp_path, results_data(3, clarity, would_use))
    assert 'id="print-results-btn"' in html
    assert "Print / PDF" in html
    assert "@media print" in (FRONTEND_DIR / "project_results.html").read_text(encoding="utf-8")
    for artifact in ("NaN", "Infinity", "undefined"):
        assert artifact not in html


def test_single_response_is_exact_and_humble(tmp_path):
    data = results_data(
        1,
        {"very_clear": 100, "mostly_clear": 0, "confusing": 0},
        {"yes": 100, "maybe": 0, "no": 0},
        owner=True,
        responses=[
            {"id": 1, "clarity": "very_clear", "would_use": "yes",
             "suggestion": "So clear."},
        ],
    )
    html = render_results(tmp_path, data)

    assert "100% · 1 of 1" in html
    assert "1 total response" in html
    assert "1 total responses" not in html
    assert "Based on 1 response" in html
    assert "not a pattern" in html
    assert "So clear." in html
    for artifact in ("NaN", "Infinity", "undefined"):
        assert artifact not in html


def test_larger_sample_uses_neutral_wording_and_exact_counts(tmp_path):
    """Counts recovered from rounded percentages must sum to the total."""
    html = render_results(
        tmp_path,
        results_data(
            12,
            {"very_clear": 50, "mostly_clear": 41.7, "confusing": 8.3},
            {"yes": 50, "maybe": 41.7, "no": 8.3},
        ),
    )

    assert "12 total responses" in html
    assert "50% · 6 of 12" in html
    assert "41.7% · 5 of 12" in html
    assert "8.3% · 1 of 12" in html

    # Wording stays honest: shares of the sample, never significance.
    assert "Based on 12 responses" in html
    assert "not statistical measures" in html
    assert "Small sample" not in html
    for phrase in ("statistically significant", "guaranteed", "proven"):
        assert phrase not in html


def test_public_view_shows_stats_without_written_feedback(tmp_path):
    clarity, would_use = mixed_stats()
    html = render_results(
        tmp_path,
        results_data(2, clarity, would_use, owner=False, responses=[]),
    )

    assert "2 total responses" in html
    assert "66.7% · ?" not in html  # counts are derived, never unknown
    assert "Written feedback" not in html


# ---------------------------------------------------------------------------
# Written feedback prominence
# ---------------------------------------------------------------------------


def test_written_feedback_comment_leads_choices_follow(tmp_path):
    data = results_data(
        2,
        {"very_clear": 100, "mostly_clear": 0, "confusing": 0},
        {"yes": 100, "maybe": 0, "no": 0},
        owner=True,
        responses=[
            {"id": 1, "clarity": "very_clear", "would_use": "yes",
             "suggestion": "Please add pricing."},
            {"id": 2, "clarity": "very_clear", "would_use": "yes",
             "suggestion": None},
        ],
    )
    html = render_results(tmp_path, data)

    assert "Written feedback" in html
    # Only the response with a suggestion is listed.
    assert "Please add pricing." in html

    # The comment is the primary content; choices are secondary metadata
    # rendered after it.
    comment_pos = html.index("Please add pricing.")
    meta_pos = html.index("Clarity: ")
    assert comment_pos < meta_pos, "comment must render before its metadata"
    assert html.index('class="feedback-text"') < html.index('class="feedback-meta"')
    assert "Would use: Yes" in html
    # With a comment to show, the empty note stays away.
    assert "No written comments yet." not in html


def test_owner_with_responses_but_no_comments_sees_the_empty_note(tmp_path):
    """Ratings without a comment are a normal state (#932), not a failed load."""
    data = results_data(
        2,
        {"very_clear": 50, "mostly_clear": 50, "confusing": 0},
        {"yes": 50, "maybe": 50, "no": 0},
        owner=True,
        responses=[
            {"id": 1, "clarity": "very_clear", "would_use": "yes",
             "suggestion": None},
            {"id": 2, "clarity": "mostly_clear", "would_use": "maybe",
             "suggestion": ""},
        ],
    )
    html = render_results(tmp_path, data)

    assert "2 total responses" in html
    assert "Written feedback" in html
    assert "No written comments yet." in html
    assert "The ratings above still count." in html
    # The heading stays; the filter bar and the empty cards do not appear.
    assert 'class="filter-bar"' not in html
    assert 'class="feedback-card"' not in html
    assert 'class="no-comments-note"' in html


def test_public_view_never_sees_the_empty_comment_note(tmp_path):
    data = results_data(
        2,
        {"very_clear": 100, "mostly_clear": 0, "confusing": 0},
        {"yes": 100, "maybe": 0, "no": 0},
        owner=False,
        responses=[
            {"id": 1, "clarity": "very_clear", "would_use": "yes",
             "suggestion": None},
        ],
    )
    html = render_results(tmp_path, data)

    assert "Written feedback" not in html
    assert "No written comments yet." not in html


def test_zero_response_owner_keeps_the_no_feedback_state(tmp_path):
    data = results_data(
        0,
        {"very_clear": 0, "mostly_clear": 0, "confusing": 0},
        {"yes": 0, "maybe": 0, "no": 0},
        owner=True,
        responses=[],
    )
    html = render_results(tmp_path, data)

    assert "No feedback yet" in html
    assert "No written comments yet." not in html


# ---------------------------------------------------------------------------
# Count derivation math (percentages -> exact counts)
# ---------------------------------------------------------------------------


DERIVE_CASES = [
    # (percentages, total, expected [very_clear, mostly_clear, confusing])
    ({"very_clear": 33.3, "mostly_clear": 33.3, "confusing": 33.3}, 3, [1, 1, 1]),
    ({"very_clear": 66.7, "mostly_clear": 0, "confusing": 33.3}, 3, [2, 0, 1]),
    ({"very_clear": 100, "mostly_clear": 0, "confusing": 0}, 1, [1, 0, 0]),
    ({"very_clear": 0, "mostly_clear": 0, "confusing": 100}, 1, [0, 0, 1]),
    ({"very_clear": 50, "mostly_clear": 41.7, "confusing": 8.3}, 12, [6, 5, 1]),
    ({"very_clear": 42.9, "mostly_clear": 57.1, "confusing": 0}, 7, [3, 4, 0]),
    # Percentages that do not sum to 100 because of per-key rounding.
    ({"very_clear": 33.4, "mostly_clear": 33.3, "confusing": 33.3}, 1000, [334, 333, 333]),
]


@pytest.mark.parametrize("pcts,total,expected", DERIVE_CASES)
def test_derive_counts_match_expectations_and_sum_to_total(tmp_path, pcts, total, expected):
    result = run(
        tmp_path,
        "project_results.html",
        [{"evaluate": "deriveCounts(" + json.dumps(pcts) + ", " + str(total) + ")",
          "as": "counts"}],
        location="/project/1/results",
    )
    counts = result["values"]["counts"]
    values = [counts["very_clear"], counts["mostly_clear"], counts["confusing"]]
    assert values == expected, f"got {values}, want {expected}"
    assert sum(values) == total


def test_derive_counts_survives_zero_total(tmp_path):
    """No division by zero: every count is 0 when there is nothing to count."""
    result = run(
        tmp_path,
        "project_results.html",
        [{"evaluate": "deriveCounts({very_clear: 50, mostly_clear: 50, confusing: 0}, 0)",
          "as": "counts"}],
        location="/project/1/results",
    )
    counts = result["values"]["counts"]
    assert counts == {"very_clear": 0, "mostly_clear": 0, "confusing": 0}


def test_format_pct_strips_float_noise(tmp_path):
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"evaluate": "formatPct(66.70000000000001)", "as": "a"},
            {"evaluate": "formatPct(100)", "as": "b"},
            {"evaluate": "formatPct(0)", "as": "c"},
            {"evaluate": "formatPct(NaN)", "as": "d"},
        ],
        location="/project/1/results",
    )
    values = result["values"]
    assert values["a"] == "66.7"
    assert values["b"] == "100"
    assert values["c"] == "0"
    assert values["d"] == "0"


# ---------------------------------------------------------------------------
# Runtime back link and API failure state
# ---------------------------------------------------------------------------


def test_back_link_is_filled_from_the_path_at_runtime(tmp_path):
    """The static markup ships href="/" and the script points it at the
    project -- the pre-redesign markup shipped a literal broken href."""
    source = (FRONTEND_DIR / "project_results.html").read_text(encoding="utf-8")
    assert '<a id="back-link" href="/"' in source
    assert ">Back to project</a>" in source
    assert "' + projectId + '" not in source, "no unexpanded template text"
    # The results fetch encodes the path segment like the back link does.
    assert "encodeURIComponent(String(projectId))" in source

    result = run(
        tmp_path,
        "project_results.html",
        [
            {"evaluate": "document.getElementById('back-link').getAttribute('href')",
             "as": "back_href"},
        ],
        location="/project/42/results",
    )
    assert result["values"]["back_href"] == "/project/42"


def test_api_failure_renders_the_friendly_error_state(tmp_path):
    """A failed results fetch lands on the friendly error state, never on a
    half-rendered page or raw error text."""
    # No route mocked: the harness answers /api/... with 404.
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "loadResults", "args": []}],
        location="/project/7/results",
    )
    html = result["html"]
    assert 'class="error-state"' in html
    assert 'role="alert"' in html
    assert "Something went wrong. Please try again." in html
    assert "Try again" in html
    assert "loadResults" in html
    assert "bar-track" not in html
    for artifact in ("NaN", "Infinity", "undefined", "[object Object]"):
        assert artifact not in html


def test_download_csv_button_visibility_for_owner_vs_visitor(tmp_path):
    """Verify that results page renders a Download CSV button for owners and hides it for visitors."""
    clarity, would_use = mixed_stats()
    owner_data = results_data(2, clarity, would_use, owner=True)
    owner_html = render_results(tmp_path, owner_data)

    assert 'id="download-csv-btn"' in owner_html
    assert '<button type="button"' in owner_html
    assert "Download CSV" in owner_html
    assert "/api/projects/1/results.csv" not in owner_html

    visitor_data = results_data(2, clarity, would_use, owner=False)
    visitor_html = render_results(tmp_path, visitor_data)
    assert 'id="download-csv-btn"' not in visitor_html
    assert "Download CSV" not in visitor_html


@pytest.mark.parametrize(
    ("headers", "expected_filename"),
    [
        ({"Content-Disposition": 'attachment; filename="feedback.csv"'}, "feedback.csv"),
        ({}, "project-1-feedback.csv"),
    ],
)
def test_csv_download_uses_blob_and_content_disposition_filename(
    tmp_path, headers, expected_filename
):
    clarity, would_use = mixed_stats()
    csv_content = "created_at,clarity,would_use,suggestion\r\n"
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "countResponses", "args": [results_data(2, clarity, would_use, owner=True)]},
            {"fn": "renderPage", "args": [results_data(2, clarity, would_use, owner=True)]},
            {"clickId": "download-csv-btn"},
        ],
        fetch={
            "results.csv": {
                "status": 200,
                "body": csv_content,
                "headers": headers,
            },
        },
        location="/project/1/results",
    )

    assert result["downloads"] == [
        {"href": "blob:render-harness/1", "download": expected_filename}
    ]
    assert result["objectUrls"][0]["content"] == csv_content

    csv_requests = [
        request for request in result["requests"]
        if "/api/projects/1/results.csv" in request["url"]
    ]
    assert csv_requests == [
        {
            "url": "/api/projects/1/results.csv",
            "method": "GET",
            "body": "",
            "credentials": "same-origin",
        }
    ]

    assert result["revokedObjectUrls"] == ["blob:render-harness/1"]


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "Your session expired. Please sign in again."),
        (403, "You can only export feedback for your own project."),
        (404, "Project not found. It may have been deleted."),
        (429, "Too many export requests. Please wait a moment and try again."),
        (500, "Could not download the CSV. Please try again."),
    ],
)
def test_csv_download_errors_show_toast_without_downloading(tmp_path, status, message):
    clarity, would_use = mixed_stats()
    data = results_data(2, clarity, would_use, owner=True)
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "countResponses", "args": [data]},
            {"fn": "renderPage", "args": [data]},
            {"clickId": "download-csv-btn"},
        ],
        fetch={"results.csv": {"status": status, "body": {"detail": "Request failed"}}},
        location="/project/1/results",
    )

    assert result["downloads"] == []
    assert result["toasts"] == [{"message": message, "type": "error"}]
    assert result["flags"]["download-csv-btn"]["disabled"] is False
    assert result["flags"]["download-csv-btn"]["ariaBusy"] == "false"


def test_csv_download_ignores_second_click_while_request_is_pending(tmp_path):
    clarity, would_use = mixed_stats()
    data = results_data(2, clarity, would_use, owner=True)
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "countResponses", "args": [data]},
            {"fn": "renderPage", "args": [data]},
            {"clickId": "download-csv-btn"},
            {"evaluate": "document.getElementById('download-csv-btn').disabled", "as": "disabled"},
            {
                "evaluate": "document.getElementById('download-csv-btn').getAttribute('aria-busy')",
                "as": "aria_busy",
            },
            {"clickId": "download-csv-btn"},
        ],
        fetch={"results.csv": {"pending": True}},
        location="/project/1/results",
    )

    assert result["values"]["disabled"] is True
    assert result["values"]["aria_busy"] == "true"

    csv_requests = [
        request for request in result["requests"]
        if "/api/projects/1/results.csv" in request["url"]
    ]
    assert len(csv_requests) == 1
    assert result["downloads"] == []


def test_owner_reach_metrics_rendering(tmp_path):
    """Verify owner sees reach metrics card and non-owner does not."""
    clarity, would_use = mixed_stats()
    owner_data = results_data(3, clarity, would_use, owner=True)
    owner_data["discover_impressions"] = 42
    owner_data["views_count"] = 7
    html = render_results(tmp_path, owner_data)

    assert 'class="reach-metrics"' in html
    assert "42</strong> discover impressions" in html
    assert "7</strong> page views" in html

    visitor_data = results_data(3, clarity, would_use, owner=False)
    visitor_data["discover_impressions"] = None
    visitor_data["views_count"] = None
    visitor_html = render_results(tmp_path, visitor_data)
    assert 'class="reach-metrics"' not in visitor_html


# ---------------------------------------------------------------------------
# Clarity filter announcements (#958)
# ---------------------------------------------------------------------------


def click_filter(filter_value, label):
    """Fire the filter bar's delegated click for one button.

    The harness cannot click a button that the page created through innerHTML
    (it only finds created elements by their own text), so the test hands the
    delegated handler the same event a real click would: a target that answers
    `closest('.filter-btn')` and carries the button's data-filter and label.
    """
    return (
        "(function(){"
        f"var value = {filter_value!r};"
        f"var label = {label!r};"
        "var fake = {"
        "  closest: function () { return this; },"
        "  getAttribute: function (name) { return name === 'data-filter' ? value : null; },"
        "  setAttribute: function () {},"
        "  classList: { add: function () {}, remove: function () {} },"
        "  textContent: label"
        "};"
        "var bar = document.querySelector('.filter-bar');"
        "bar.handlers.filter(function (h) { return h.type === 'click'; })"
        ".forEach(function (h) { h.fn({ target: fake, preventDefault: function () {} }); });"
        "return true;"
        "})()"
    )


def filter_click_calls(filter_value, label):
    """Render the results page, click one clarity filter, and read the announcement."""
    return [
        {"evaluate": click_filter(filter_value, label), "as": "clicked"},
        {"evaluate": "new Promise(function (resolve) { setTimeout(resolve, 5); })", "as": "tick"},
        {"evaluate": "document.getElementById('filter-status').textContent", "as": "announcement"},
        {"evaluate": "document.getElementById('filter-status').getAttribute('role')", "as": "role"},
        {"evaluate": "document.getElementById('filter-status').getAttribute('aria-live')", "as": "live"},
        {
            "evaluate": (
                "Array.prototype.map.call("
                "document.querySelectorAll('.filter-btn'),"
                "function (b) { return b.getAttribute('aria-controls'); }).join(',')"
            ),
            "as": "controls",
        },
    ]


def filtered_results(tmp_path, filter_value, label):
    data = results_data(
        3,
        {"very_clear": 66.7, "mostly_clear": 0, "confusing": 33.3},
        {"yes": 66.7, "maybe": 0, "no": 33.3},
        owner=True,
        responses=[
            {"id": 1, "clarity": "very_clear", "would_use": "yes", "suggestion": "Clear."},
            {"id": 2, "clarity": "very_clear", "would_use": "yes", "suggestion": "Nice."},
            {"id": 3, "clarity": "confusing", "would_use": "no", "suggestion": "Unclear."},
        ],
    )
    result = run(
        tmp_path,
        "project_results.html",
        [{"fn": "countResponses", "args": [data]}, {"fn": "renderPage", "args": [data]}]
        + filter_click_calls(filter_value, label),
        read={"byId": "content"},
        location="/project/1/results",
    )
    return result["values"]


def test_a_clarity_filter_announces_the_visible_count(tmp_path):
    values = filtered_results(tmp_path, "very_clear", "Very clear (2)")

    assert values["announcement"] == (
        "Showing 2 of 3 written feedback comments. Filter: Very clear."
    )
    assert values["role"] == "status"
    assert values["live"] == "polite"
    assert values["controls"] == "feedback-list,feedback-list,feedback-list,feedback-list"


def test_a_filter_with_no_matches_announces_that_none_match(tmp_path):
    values = filtered_results(tmp_path, "mostly_clear", "Mostly clear (0)")

    assert values["announcement"] == "No written feedback matches Mostly clear."


def test_paginated_results_use_aggregate_total_and_load_more(tmp_path):
    data = results_data(
        3,
        {"very_clear": 66.7, "mostly_clear": 0, "confusing": 33.3},
        {"yes": 66.7, "maybe": 0, "no": 33.3},
        owner=True,
        responses=[
            {"id": 3, "clarity": "very_clear", "would_use": "yes", "suggestion": "First page."},
        ],
    )
    data["responses_total"] = 3
    data["written_total"] = 2
    data["limit"] = 1
    data["offset"] = 0
    data["has_more"] = True

    next_page = {
        "stats": data["stats"],
        "responses": [
            {"id": 2, "clarity": "very_clear", "would_use": "yes", "suggestion": "Second page."},
        ],
        "responses_total": 3,
        "written_total": 2,
        "limit": 1,
        "offset": 1,
        "has_more": True,
    }

    result = run(
        tmp_path,
        "project_results.html",
        [
            {"fn": "countResponses", "args": [data]},
            {"fn": "renderPage", "args": [data]},
            {"clickId": "load-more-btn"},
        ],
        fetch={
            "/results?limit=1&offset=1": {
                "status": 200,
                "body": next_page,
            },
        },
        read={"byId": "content"},
        location="/project/1/results",
    )

    html = result["html"]
    assert "3 total responses" in html
    assert "66.7% · 2 of 3" in html
    assert "First page." in html
    assert "Second page." in html
    assert "Showing 2 of 3 responses" in html
    assert 'id="load-more-btn"' in html
    assert any(
        "/api/projects/1/results?limit=1&offset=1" in req["url"]
        for req in result["requests"]
    )


def test_visitor_never_sees_load_more_control(tmp_path):
    clarity, would_use = mixed_stats()
    data = results_data(3, clarity, would_use, owner=False, responses=[])
    data["has_more"] = False
    html = render_results(tmp_path, data)
    assert 'id="load-more-btn"' not in html


def test_results_load_timeout_and_retry_recovery(tmp_path):
    """Results load timeout shows actionable message and recovers on retry."""
    payload = json.dumps(
        results_data(
            0,
            {"very_clear": 0, "mostly_clear": 0, "confusing": 0},
            {"yes": 0, "maybe": 0, "no": 0},
        )
    )
    setup_timeout = f"""
    window.__resultsAttempts = 0;
    window.CritiqueUI.fetchWithTimeout = function(url) {{
        window.__resultsAttempts += 1;
        if (window.__resultsAttempts === 1) {{
            var err = new Error('Request timed out');
            err.name = 'AbortError';
            err.isTimeout = true;
            return Promise.reject(err);
        }}
        return Promise.resolve({{
            ok: true,
            status: 200,
            json: function() {{ return Promise.resolve({payload}); }}
        }});
    }};
    """
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"evaluate": setup_timeout},
            {"fn": "loadResults", "args": []},
            {"evaluate": "document.getElementById('content').innerHTML", "as": "timeout_html"},
            {"fn": "loadResults", "args": []},
            {"evaluate": "document.getElementById('content').innerHTML", "as": "retry_html"},
        ],
        location="/project/1/results",
    )
    assert "This is taking too long" in result["values"]["timeout_html"]
    assert "Try again" in result["values"]["timeout_html"]
    assert "Feedback results" in result["values"]["retry_html"]


def test_results_csv_download_timeout_shows_toast(tmp_path):
    """CSV download timeout shows a timeout toast and resets the button."""
    setup_csv_timeout = """
    window.CritiqueUI.fetchWithTimeout = function() {
        var err = new Error('Request timed out');
        err.name = 'AbortError';
        err.isTimeout = true;
        return Promise.reject(err);
    };
    window.__csvBtn = document.createElement('button');
    window.__csvBtn.textContent = 'Download CSV';
    """
    result = run(
        tmp_path,
        "project_results.html",
        [
            {"evaluate": setup_csv_timeout},
            {"evaluate": "downloadResultsCsv(window.__csvBtn)"},
            {"evaluate": "window.__csvBtn.disabled", "as": "disabled"},
            {"evaluate": "window.__csvBtn.textContent", "as": "label"},
        ],
        location="/project/1/results",
    )
    assert result["values"]["disabled"] is False
    assert result["values"]["label"] == "Download CSV"
    assert any("timed out" in t["message"].lower() for t in result.get("toasts", []))
