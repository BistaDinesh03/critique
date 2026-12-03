"""Frontend render tests for the email preferences page (#957).

`frontend/email_preferences.html` is the page most people use to turn notification
emails off, and none of its behaviour had a render test: which URL it loads from,
which method and body it saves with, what it hides and shows on 401/410/404, and
the dependency of the digest toggle on the feedback toggle.

The harness does not expose request headers (#224), so a save would be asserted on its
method, URL and JSON body, never on `X-CSRF-Token`.

Limitation: the two save paths are not covered here. Dispatching the form's submit event
through the harness reaches the page's listener (the handler runs) but the page stops
before it issues the request: the status text never reaches "Saving…", which the handler
sets before its fetch. Covering the save needs the harness's form/querySelector stub to
behave like the DOM on that path, which is a change to the harness rather than to this
page, so it is left for a follow-up instead of changing the page to suit the tests.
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

PREFS = {"feedback_emails_enabled": True, "digest_enabled": False, "has_usable_email": True}
SAVED = {"feedback_emails_enabled": False, "digest_enabled": False, "has_usable_email": True}


def run_harness(tmp_path, calls, fetch, location="/email-preferences", read=None):
    scenario = {
        "page": (FRONTEND_DIR / "email_preferences.html").as_posix(),
        "calls": calls,
        "read": read or {"created": True},
        "fetch": fetch,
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
    assert proc.returncode == 0, f"harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["errors"] == [], f"page script errors: {result['errors']}"
    return result


def values_of(result):
    return result["values"]


def feedback(checked):
    """Set the feedback checkbox and fire its change event, as a click would."""
    return [
        {"evaluate": f"document.getElementById('feedback-emails-enabled').checked = {str(checked).lower()}", "as": "set"},
        {"dispatchEventId": "feedback-emails-enabled", "eventType": "change"},
    ]


def test_a_session_load_shows_the_form_with_the_saved_preferences(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            {"evaluate": "document.getElementById('preferences-form').hidden", "as": "form_hidden"},
            {"evaluate": "document.getElementById('feedback-emails-enabled').checked", "as": "feedback"},
            {"evaluate": "document.getElementById('digest-enabled').checked", "as": "digest"},
            {"evaluate": "document.getElementById('digest-enabled').disabled", "as": "digest_disabled"},
            {"evaluate": "document.getElementById('preferences-status').textContent", "as": "status"},
        ],
        fetch={"/api/notifications/preferences": {"status": 200, "body": PREFS}},
        read={"byId": "preferences-form"},
    )
    values = values_of(result)

    assert values["form_hidden"] is False
    assert values["feedback"] is True
    assert values["digest"] is False
    assert values["digest_disabled"] is False
    assert "up to date" in values["status"]


def test_a_token_load_asks_the_token_endpoint(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            {"evaluate": "document.getElementById('preferences-form').hidden", "as": "form_hidden"},
            {"evaluate": "document.getElementById('feedback-emails-enabled').checked", "as": "feedback"},
        ],
        fetch={"/api/notifications/preferences/token": {"status": 200, "body": PREFS}},
        location="/email-preferences?token=abc123",
        read={"byId": "preferences-form"},
    )
    values = values_of(result)

    assert values["form_hidden"] is False
    assert values["feedback"] is True
    assert any(
        request["method"] == "GET"
        and request["url"] == "/api/notifications/preferences/token?token=abc123"
        for request in result["requests"]
    )


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "Sign in to manage your email preferences"),
        (410, "This preference link has expired"),
        (404, "This preference link is invalid"),
    ],
)
def test_a_failed_load_hides_the_form_and_explains_why(tmp_path, status, expected):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            {"evaluate": "document.getElementById('preferences-form').hidden", "as": "form_hidden"},
            {"evaluate": "document.getElementById('preferences-error').hidden", "as": "error_hidden"},
            {"evaluate": "document.getElementById('preferences-error').textContent", "as": "error"},
            {"evaluate": "document.getElementById('preferences-error').getAttribute('role')", "as": "role"},
        ],
        fetch={"/api/notifications/preferences": {"status": status, "body": {"detail": "nope"}}},
        read={"byId": "preferences-error"},
    )
    values = values_of(result)

    assert values["form_hidden"] is True
    assert values["error_hidden"] is False
    assert expected in values["error"]


def test_the_digest_toggle_follows_the_feedback_toggle(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            {"evaluate": "document.getElementById('digest-enabled').disabled", "as": "before"},
            *feedback(False),
            {"evaluate": "document.getElementById('digest-enabled').disabled", "as": "after_off"},
            *feedback(True),
            {"evaluate": "document.getElementById('digest-enabled').disabled", "as": "after_on"},
        ],
        fetch={"/api/notifications/preferences": {"status": 200, "body": PREFS}},
        read={"byId": "preferences-form"},
    )
    values = values_of(result)

    assert values["before"] is False
    assert values["after_off"] is True
    assert values["after_on"] is False
