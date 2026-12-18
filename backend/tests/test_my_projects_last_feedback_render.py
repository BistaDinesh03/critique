"""Frontend render tests for last-feedback recency on My Projects cards.

These run the page's real JavaScript in the shared Node render harness and
assert on the card markup. Valid API timestamps become semantic ``<time>``
elements with relative text and a full UTC accessible label; missing or
invalid timestamps never produce a fake date.
"""

import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
HARNESS = TESTS_DIR / "frontend_render_harness.js"
MY_PROJECTS_HTML = FRONTEND_DIR / "my_projects.html"

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(
        shutil.which("node") is None,
        reason="node is required to run the frontend rendering harness",
    ),
]

MY_PROJECTS_ENDPOINT = "/api/projects/my/list"
MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


def run_harness(tmp_path, calls, fetch=None, location="/my-projects"):
    scenario = {
        "page": MY_PROJECTS_HTML.as_posix(),
        "calls": calls,
        "read": {"byId": "content"},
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


def served(value):
    """A timestamp the way the API serves it: naive UTC, microsecond precision."""
    return (
        value.astimezone(timezone.utc)
        .replace(tzinfo=None)
        .strftime("%Y-%m-%dT%H:%M:%S.%f")
    )


def full_label(value):
    """The full UTC accessible label rendered for a timestamp."""
    return (
        f"Last feedback: {MONTHS[value.month - 1]} {value.day}, {value.year} "
        f"at {value.hour:02d}:{value.minute:02d} UTC"
    )


def normalize_age(label):
    return label[0].lower() + label[1:] if label else ""


def project(project_id, title, response_count=0, last_feedback_at=None, **extra):
    item = {
        "id": project_id,
        "title": title,
        "description": f"Description for {title}",
        "image_url": None,
        "response_count": response_count,
        "unread_count": 0,
        "last_feedback_at": last_feedback_at,
    }
    item.update(extra)
    return item


def test_valid_timestamps_render_semantic_time_and_accessible_full_date(tmp_path):
    now = datetime.now(timezone.utc)
    recent = now - timedelta(seconds=10)
    two_hours = now - timedelta(hours=2, minutes=5)
    three_days = now - timedelta(days=3, hours=2)
    recent_raw = served(recent)
    two_hours_raw = served(two_hours)
    three_days_raw = served(three_days)

    projects = [
        project(1, "Recent project", response_count=1, last_feedback_at=recent_raw),
        project(2, "Earlier project", response_count=2, last_feedback_at=two_hours_raw),
        project(3, "Older project", response_count=4, last_feedback_at=three_days_raw),
    ]
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadProjects", "args": []},
            {"evaluate": f"formatAge({json.dumps(recent_raw)})", "as": "recent_age"},
            {"evaluate": f"formatAge({json.dumps(two_hours_raw)})", "as": "hours_age"},
            {"evaluate": f"formatAge({json.dumps(three_days_raw)})", "as": "days_age"},
        ],
        fetch={MY_PROJECTS_ENDPOINT: {"status": 200, "body": projects}},
    )
    html = result["html"]
    ages = [result["values"][key] for key in ("recent_age", "hours_age", "days_age")]
    assert ages[0] == "Just now"
    assert "2" in ages[1] and "ago" in ages[1]
    assert "3" in ages[2] and "ago" in ages[2]
    assert len(set(ages)) == 3

    for raw, raw_dt, age in zip(
        (recent_raw, two_hours_raw, three_days_raw),
        (recent, two_hours, three_days),
        ages,
    ):
        label = full_label(raw_dt)
        expected = (
            f'<time class="last-feedback" datetime="{raw}" '
            f'title="{label}" aria-label="{label}">'
            f"Last feedback {normalize_age(age)}</time>"
        )
        assert expected in html, f"missing semantic time markup for {raw}"

    assert "Last feedback just now" in html
    assert html.count('<time class="last-feedback"') == 3
    assert html.count('class="last-feedback"') == 3
    assert "Date unavailable" not in html
    assert "No feedback yet" not in html
    assert html.index("Recent project") < html.index("Earlier project") < html.index(
        "Older project"
    )


def test_null_timestamp_uses_honest_states_without_inventing_dates(tmp_path):
    projects = [
        project(1, "Brand new project", response_count=0, last_feedback_at=None),
        project(2, "Legacy project", response_count=2, last_feedback_at=None),
        project(3, "Missing field project", response_count=0),
        project(
            4,
            "Legacy unread project",
            response_count=3,
            last_feedback_at=None,
            unread_count=1,
        ),
    ]
    del projects[2]["last_feedback_at"]
    for item in projects:
        item["suggestion"] = "PRIVATE_SUGGESTION_TEXT"

    result = run_harness(
        tmp_path,
        [{"fn": "loadProjects", "args": []}],
        fetch={MY_PROJECTS_ENDPOINT: {"status": 200, "body": projects}},
    )
    html = result["html"]

    assert html.count(
        '<span class="last-feedback">No feedback yet</span>'
    ) == 2
    assert html.count(
        '<span class="last-feedback">Feedback received \u00b7 Date unavailable</span>'
    ) == 2
    assert "<time" not in html
    assert "datetime=" not in html
    assert "Invalid Date" not in html
    assert "NaN" not in html
    assert "PRIVATE_SUGGESTION_TEXT" not in html
    # Existing response pills and unread state remain intact.
    assert html.count("No responses yet") == 2
    assert "2 responses" in html
    assert "3 responses" in html
    assert 'class="unread-pill"' in html


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "not-a-date",
        "2026-01-01",
        "2026-02-30T10:00:00",
        "2026-13-01T10:00:00Z",
        "2026-02-29T10:00:00Z",
        " 2026-01-01T10:00:00Z ",
        "2026-01-01T25:00:00Z",
        "2026-01-01T10:00:00+25:00",
        "<img src=x onerror=alert(1)>",
    ],
)
def test_invalid_timestamps_render_fallbacks_and_never_a_time_element(
    tmp_path, invalid
):
    projects = [
        project(1, "Invalid with feedback", response_count=1, last_feedback_at=invalid),
        project(2, "Invalid without feedback", response_count=0, last_feedback_at=invalid),
    ]
    result = run_harness(
        tmp_path,
        [{"fn": "loadProjects", "args": []}],
        fetch={MY_PROJECTS_ENDPOINT: {"status": 200, "body": projects}},
    )
    html = result["html"]

    assert '<span class="last-feedback">Feedback received \u00b7 Date unavailable</span>' in html
    assert '<span class="last-feedback">No feedback yet</span>' in html
    assert "<time" not in html
    assert "datetime=" not in html
    assert "Invalid Date" not in html
    assert "NaN" not in html
    if invalid:
        assert invalid not in html
    assert "onerror=" not in html


def test_valid_offset_and_leap_day_timestamp_render_a_time_element(tmp_path):
    raw = "2024-02-29T23:30:00+02:00"
    result = run_harness(
        tmp_path,
        [{"fn": "loadProjects", "args": []}],
        fetch={
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [project(1, "Leap day project", 1, raw)],
            }
        },
    )
    html = result["html"]

    assert (
        f'<time class="last-feedback" datetime="{raw}" '
        f'title="Last feedback: February 29, 2024 at 21:30 UTC" '
        f'aria-label="Last feedback: February 29, 2024 at 21:30 UTC">'
    ) in html


def test_last_feedback_metadata_wraps_compactly_on_mobile():
    source = MY_PROJECTS_HTML.read_text(encoding="utf-8")

    meta_rule = re.search(r"\.feedback-meta\s*\{([^}]*)\}", source, re.S)
    assert meta_rule is not None
    meta = meta_rule.group(1)
    assert "display: flex" in meta
    assert "flex-wrap: wrap" in meta
    assert "min-width: 0" in meta
    assert "gap: var(--space-2)" in meta

    last_feedback_rule = re.search(r"\.last-feedback\s*\{([^}]*)\}", source, re.S)
    assert last_feedback_rule is not None
    last_feedback = last_feedback_rule.group(1)
    assert "display: inline-block" in last_feedback
    assert "min-width: 0" in last_feedback
    assert "overflow-wrap: anywhere" in last_feedback
    assert "font-size: var(--text-xs)" in last_feedback

    mobile_grid = re.search(
        r"@media \(max-width: 768px\)\s*\{\s*\.projects-grid\s*\{([^}]*)\}",
        source,
        re.S,
    )
    assert mobile_grid is not None
    assert "grid-template-columns: 1fr" in mobile_grid.group(1)

    assert "formatLastFeedbackHtml(p.last_feedback_at, count)" in source
    assert '<div class="feedback-meta">' in source
