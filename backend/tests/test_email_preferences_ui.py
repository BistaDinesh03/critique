"""Frontend render tests for the email preferences page (#957).

`frontend/email_preferences.html` is where makers choose which notification
emails they receive and verify a notification email address. These tests drive
the real inline script through the shared Node render harness and assert on the
markup and request contracts:

- session loads/saves hit `/api/notifications/preferences` with PUT + JSON;
- token loads/saves stay on `/api/notifications/preferences/token` and carry
  the token (including a token rotated by a save);
- load failures hide the form and explain 401/410/404/500/network errors;
- save failures either keep the unsaved form (server/network errors) or hide it
  when the session/link is no longer valid;
- the digest toggle follows the feedback toggle and disabled states are real;
- no-change, dirty, saving, saved and error states are announced in the live
  status/alert regions;
- the notification email address section covers verified, unverified, missing,
  verification pending, success, invalid, rate-limited, failure and 401 states;
- duplicate verification requests are prevented while one is in flight and
  after a successful send until the address changes.

The harness does not expose request headers (#224), so writes are asserted on
method, URL and JSON body rather than `X-CSRF-Token`.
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

PREFS = {
    "feedback_emails_enabled": True,
    "digest_enabled": False,
    "has_usable_email": True,
    "has_email": True,
    "email_verified": True,
}
PREFS_ON = {
    "feedback_emails_enabled": True,
    "digest_enabled": True,
    "has_usable_email": True,
    "has_email": True,
    "email_verified": True,
}
SAVED = {
    "feedback_emails_enabled": False,
    "digest_enabled": False,
    "has_usable_email": True,
    "has_email": True,
    "email_verified": True,
}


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


def evaluate(expression, key):
    return {"evaluate": expression, "as": key}


def set_toggle(element_id, checked):
    """Set a checkbox and fire its change event, as a click would."""
    return [
        evaluate(
            f"document.getElementById('{element_id}').checked = {str(checked).lower()}",
            "set_checked",
        ),
        {"dispatchEventId": element_id, "eventType": "change"},
    ]


def type_email(value):
    return [
        evaluate(
            f"document.getElementById('notification-email').value = {json.dumps(value)}",
            "set_email",
        ),
        {"dispatchEventId": "notification-email", "eventType": "input"},
    ]


def submit_form(form_id="preferences-form"):
    return [{"submitId": form_id}]


def requests_for(result, method, url_part):
    return [
        request
        for request in result["requests"]
        if request["method"] == method and url_part in request["url"]
    ]


def test_a_session_load_shows_the_form_with_the_saved_preferences(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('feedback-emails-enabled').checked", "feedback"),
            evaluate("document.getElementById('digest-enabled').checked", "digest"),
            evaluate("document.getElementById('digest-enabled').disabled", "digest_disabled"),
            evaluate("document.getElementById('save-preferences-btn').disabled", "save_disabled"),
            evaluate("document.getElementById('preferences-card').getAttribute('aria-busy')", "card_busy"),
            evaluate("document.getElementById('preferences-form').getAttribute('aria-busy')", "form_busy"),
            evaluate("document.getElementById('preferences-status').textContent", "status"),
            evaluate("document.getElementById('preferences-error').hidden", "error_hidden"),
            evaluate("document.getElementById('email-address-section').hidden", "email_section_hidden"),
            evaluate("document.getElementById('email-address-badge').textContent", "badge"),
            evaluate("document.getElementById('email-address-badge').className", "badge_class"),
            evaluate("document.getElementById('email-address-status').textContent", "email_status"),
            evaluate("document.getElementById('email-address-hint').textContent", "email_hint"),
            evaluate("document.getElementById('email-requirement-note').hidden", "requirement_hidden"),
        ],
        fetch={"/api/notifications/preferences": {"status": 200, "body": PREFS}},
    )
    values = result["values"]

    assert values["form_hidden"] is False
    assert values["feedback"] is True
    assert values["digest"] is False
    assert values["digest_disabled"] is False
    assert values["save_disabled"] is False
    assert values["card_busy"] == "false"
    assert values["form_busy"] == "false"
    assert values["status"] == "No unsaved changes."
    assert values["error_hidden"] is True
    assert values["email_section_hidden"] is False
    assert values["badge"] == "Verified"
    assert "is-verified" in values["badge_class"]
    assert "verified email address" in values["email_status"]
    assert values["email_hint"].startswith("Verified.")
    assert values["requirement_hidden"] is True
    get_requests = requests_for(result, "GET", "/api/notifications/preferences")
    # Session loads ask the session endpoint, never the token endpoint.
    assert len(get_requests) == 1
    assert get_requests[0]["url"] == "/api/notifications/preferences"
    assert get_requests[0]["credentials"] == "same-origin"


def test_a_token_load_asks_the_token_endpoint(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('feedback-emails-enabled').checked", "feedback"),
            evaluate("document.getElementById('email-address-section').hidden", "email_section_hidden"),
            evaluate("document.getElementById('preferences-status').textContent", "status"),
        ],
        fetch={"/api/notifications/preferences/token": {"status": 200, "body": PREFS}},
        location="/email-preferences?token=abc123",
    )
    values = result["values"]

    assert values["form_hidden"] is False
    assert values["feedback"] is True
    assert values["email_section_hidden"] is True
    assert values["status"] == "No unsaved changes."
    assert any(
        request["method"] == "GET"
        and request["url"] == "/api/notifications/preferences/token?token=abc123"
        for request in result["requests"]
    )


def test_initial_loading_state_keeps_the_form_hidden_and_card_busy(tmp_path):
    result = run_harness(
        tmp_path,
        [
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('email-address-section').hidden", "email_hidden"),
            evaluate("document.getElementById('email-requirement-note').hidden", "note_hidden"),
            evaluate("document.getElementById('preferences-error').hidden", "error_hidden"),
            evaluate("document.getElementById('preferences-card').getAttribute('aria-busy')", "busy"),
            evaluate("document.getElementById('preferences-status').getAttribute('role')", "role"),
            evaluate("document.getElementById('preferences-status').getAttribute('aria-live')", "live"),
        ],
        fetch={"/api/notifications/preferences": {"pending": True}},
    )
    values = result["values"]

    assert values["form_hidden"] is True
    assert values["email_hidden"] is True
    assert values["note_hidden"] is True
    assert values["error_hidden"] is True
    assert values["busy"] == "true"
    assert values["role"] == "status"
    assert values["live"] == "polite"
    source = (FRONTEND_DIR / "email_preferences.html").read_text(encoding="utf-8")
    assert "Loading preferences" in source


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "Sign in to manage your email preferences"),
        (410, "This preference link has expired"),
        (404, "This preference link is invalid"),
        (500, "Could not load your preferences"),
    ],
)
def test_a_failed_load_hides_the_form_and_explains_why(tmp_path, status, expected):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('email-address-section').hidden", "email_hidden"),
            evaluate("document.getElementById('preferences-card').getAttribute('aria-busy')", "busy"),
            evaluate("document.getElementById('preferences-status').textContent", "status"),
            evaluate("document.getElementById('preferences-error').hidden", "error_hidden"),
            evaluate("document.getElementById('preferences-error').textContent", "error"),
            evaluate("document.getElementById('preferences-error').getAttribute('role')", "role"),
        ],
        fetch={"/api/notifications/preferences": {"status": status, "body": {"detail": "nope"}}},
    )
    values = result["values"]

    assert values["form_hidden"] is True
    assert values["email_hidden"] is True
    assert values["busy"] == "false"
    assert values["status"] == ""
    assert values["error_hidden"] is False
    assert values["role"] == "alert"
    assert expected in values["error"]


def test_a_network_error_on_load_shows_a_generic_retryable_error(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('preferences-error').hidden", "error_hidden"),
            evaluate("document.getElementById('preferences-error').textContent", "error"),
            evaluate("document.getElementById('preferences-card').getAttribute('aria-busy')", "busy"),
        ],
        fetch={"/api/notifications/preferences": {"networkError": True, "message": "offline"}},
    )
    values = result["values"]

    assert values["form_hidden"] is True
    assert values["error_hidden"] is False
    assert "Could not load your preferences" in values["error"]
    assert values["busy"] == "false"


def test_the_digest_toggle_follows_the_feedback_toggle_and_tracks_dirty_state(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            evaluate("document.getElementById('digest-enabled').disabled", "before"),
            evaluate("document.getElementById('preferences-status').textContent", "initial_status"),
            *set_toggle("feedback-emails-enabled", False),
            evaluate("document.getElementById('digest-enabled').disabled", "after_off"),
            evaluate("document.getElementById('digest-row').className", "digest_row_off"),
            evaluate("document.getElementById('preferences-status').textContent", "dirty_status"),
            *set_toggle("feedback-emails-enabled", True),
            evaluate("document.getElementById('digest-enabled').disabled", "after_on"),
            evaluate("document.getElementById('digest-row').className", "digest_row_on"),
            evaluate("document.getElementById('preferences-status').textContent", "reverted_status"),
            *set_toggle("digest-enabled", False),
            evaluate("document.getElementById('preferences-status').textContent", "dirty_digest_status"),
        ],
        fetch={"/api/notifications/preferences": {"status": 200, "body": PREFS_ON}},
    )
    values = result["values"]

    assert values["before"] is False
    assert values["initial_status"] == "No unsaved changes."
    assert values["after_off"] is True
    assert "is-disabled" in values["digest_row_off"]
    assert values["dirty_status"] == "You have unsaved changes."
    assert values["after_on"] is False
    assert "is-disabled" not in values["digest_row_on"]
    assert values["reverted_status"] == "No unsaved changes."
    assert values["dirty_digest_status"] == "You have unsaved changes."


def test_saving_from_a_session_puts_the_toggles_to_the_preferences_endpoint(tmp_path):
    result = run_harness(
        tmp_path,
        [
            *set_toggle("feedback-emails-enabled", False),
            *submit_form(),
            evaluate("document.getElementById('preferences-status').textContent", "status"),
            evaluate("document.getElementById('preferences-status').className", "status_class"),
            evaluate("document.getElementById('preferences-error').hidden", "error_hidden"),
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('feedback-emails-enabled').checked", "feedback"),
            evaluate("document.getElementById('save-preferences-btn').disabled", "save_disabled"),
            evaluate("document.getElementById('preferences-form').getAttribute('aria-busy')", "busy"),
            evaluate("document.getElementById('preferences-card').getAttribute('aria-busy')", "card_busy"),
        ],
        fetch={
            "/api/notifications/preferences": [
                {"status": 200, "body": PREFS_ON},
                {"status": 200, "body": SAVED},
            ]
        },
    )
    values = result["values"]

    puts = requests_for(result, "PUT", "/api/notifications/preferences")
    assert len(puts) == 1
    assert puts[0]["url"] == "/api/notifications/preferences"
    assert puts[0]["credentials"] == "same-origin"
    # Switching feedback off also switches the digest off, whatever it was.
    assert json.loads(puts[0]["body"]) == {
        "feedback_emails_enabled": False,
        "digest_enabled": False,
    }
    assert requests_for(result, "POST", "/api/notifications/preferences") == []
    assert values["status"] == "Preferences saved."
    assert "is-success" in values["status_class"]
    assert values["error_hidden"] is True
    assert values["form_hidden"] is False
    assert values["feedback"] is False
    assert values["save_disabled"] is False
    assert values["busy"] == "false"
    assert values["card_busy"] == "false"


def test_saving_from_a_token_link_posts_the_token_with_the_toggles(tmp_path):
    rotated = {**SAVED, "token": "fresh-token"}
    result = run_harness(
        tmp_path,
        [
            *set_toggle("feedback-emails-enabled", False),
            *submit_form(),
            evaluate("document.getElementById('preferences-status').textContent", "status"),
        ],
        fetch={
            "/api/notifications/preferences/token": [
                {"status": 200, "body": PREFS_ON},
                {"status": 200, "body": rotated},
            ]
        },
        location="/email-preferences?token=abc123",
    )

    posts = requests_for(result, "POST", "/api/notifications/preferences/token")
    assert len(posts) == 1
    assert posts[0]["url"] == "/api/notifications/preferences/token"
    assert posts[0]["credentials"] == "same-origin"
    assert json.loads(posts[0]["body"]) == {
        "feedback_emails_enabled": False,
        "digest_enabled": False,
        "token": "abc123",
    }
    assert requests_for(result, "PUT", "/api/notifications/preferences") == []
    assert result["values"]["status"] == "Preferences saved."


def test_a_token_returned_by_a_save_is_used_by_the_next_save_without_a_reload(tmp_path):
    with_token = {**SAVED, "token": "fresh-token"}
    result = run_harness(
        tmp_path,
        [
            *submit_form(),
            *submit_form(),
        ],
        fetch={
            # The token route must be listed first: the harness matches route
            # keys by substring, and the session path is a prefix of it.
            "/api/notifications/preferences/token": {"status": 200, "body": SAVED},
            "/api/notifications/preferences": [
                {"status": 200, "body": PREFS_ON},
                {"status": 200, "body": with_token},
            ],
        },
    )

    puts = requests_for(result, "PUT", "/api/notifications/preferences")
    assert len(puts) == 1
    posts = requests_for(result, "POST", "/api/notifications/preferences/token")
    assert len(posts) == 1
    assert json.loads(posts[0]["body"])["token"] == "fresh-token"


@pytest.mark.parametrize(
    ("status", "expected", "form_hidden"),
    [
        (401, "Your session expired", True),
        (410, "no longer valid", True),
        (404, "no longer valid", True),
        (500, "Could not save your preferences", False),
    ],
)
def test_a_failed_save_shows_the_matching_error(tmp_path, status, expected, form_hidden):
    result = run_harness(
        tmp_path,
        [
            *set_toggle("feedback-emails-enabled", False),
            *submit_form(),
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('email-address-section').hidden", "email_hidden"),
            evaluate("document.getElementById('preferences-error').hidden", "error_hidden"),
            evaluate("document.getElementById('preferences-error').textContent", "error"),
            evaluate("document.getElementById('preferences-status').textContent", "status"),
            evaluate("document.getElementById('save-preferences-btn').disabled", "save_disabled"),
            evaluate("document.getElementById('preferences-form').getAttribute('aria-busy')", "busy"),
            evaluate("document.getElementById('feedback-emails-enabled').checked", "feedback"),
            evaluate("document.getElementById('preferences-card').getAttribute('aria-busy')", "card_busy"),
        ],
        fetch={
            "/api/notifications/preferences": [
                {"status": 200, "body": PREFS_ON},
                {"status": status, "body": {"detail": "nope"}},
            ]
        },
    )
    values = result["values"]

    assert len(requests_for(result, "PUT", "/api/notifications/preferences")) == 1
    assert values["error_hidden"] is False
    assert expected in values["error"]
    assert values["form_hidden"] is form_hidden
    assert values["email_hidden"] is form_hidden
    assert values["save_disabled"] is False
    assert values["busy"] == "false"
    assert values["card_busy"] == "false"
    if form_hidden:
        assert values["status"] == ""
    else:
        # A server/network failure leaves the maker's unsaved choices intact.
        assert values["status"] == ""
        assert values["feedback"] is False


def test_a_network_error_on_save_keeps_the_unsaved_form_visible(tmp_path):
    result = run_harness(
        tmp_path,
        [
            *set_toggle("feedback-emails-enabled", False),
            *submit_form(),
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('preferences-error').hidden", "error_hidden"),
            evaluate("document.getElementById('preferences-error').textContent", "error"),
            evaluate("document.getElementById('preferences-status').textContent", "status"),
            evaluate("document.getElementById('feedback-emails-enabled').checked", "feedback"),
            evaluate("document.getElementById('save-preferences-btn').disabled", "save_disabled"),
            evaluate("document.getElementById('preferences-form').getAttribute('aria-busy')", "busy"),
        ],
        fetch={
            "/api/notifications/preferences": [
                {"status": 200, "body": PREFS_ON},
                {"networkError": True, "message": "offline"},
            ]
        },
    )
    values = result["values"]

    assert values["form_hidden"] is False
    assert values["error_hidden"] is False
    assert "Could not save your preferences" in values["error"]
    assert values["status"] == ""
    assert values["feedback"] is False
    assert values["save_disabled"] is False
    assert values["busy"] == "false"


def test_saving_state_disables_controls_and_blocks_duplicate_submits(tmp_path):
    result = run_harness(
        tmp_path,
        [
            *set_toggle("feedback-emails-enabled", False),
            *submit_form(),
            evaluate("document.getElementById('preferences-status').textContent", "status"),
            evaluate("document.getElementById('save-preferences-btn').disabled", "save_disabled"),
            evaluate("document.getElementById('feedback-emails-enabled').disabled", "feedback_disabled"),
            evaluate("document.getElementById('digest-enabled').disabled", "digest_disabled"),
            evaluate("document.getElementById('preferences-form').getAttribute('aria-busy')", "busy"),
            *submit_form(),
        ],
        fetch={
            "/api/notifications/preferences": [
                {"status": 200, "body": PREFS_ON},
                {"pending": True},
            ]
        },
    )
    values = result["values"]

    assert values["status"] == "Saving…"
    assert values["save_disabled"] is True
    assert values["feedback_disabled"] is True
    assert values["digest_disabled"] is True
    assert values["busy"] == "true"
    assert len(requests_for(result, "PUT", "/api/notifications/preferences")) == 1


@pytest.mark.parametrize(
    ("prefs", "badge", "badge_class", "status_contains", "hint_contains", "note_hidden"),
    [
        (
            PREFS,
            "Verified",
            "is-verified",
            "verified email address is connected",
            "Verified.",
            True,
        ),
        (
            {
                "feedback_emails_enabled": True,
                "digest_enabled": True,
                "has_usable_email": False,
                "has_email": True,
                "email_verified": False,
            },
            "Not verified",
            "is-pending",
            "not verified yet",
            "Enter the address again",
            False,
        ),
        (
            {
                "feedback_emails_enabled": True,
                "digest_enabled": True,
                "has_usable_email": False,
                "has_email": False,
                "email_verified": False,
            },
            "No email connected",
            "is-none",
            "No email address is connected",
            "confirmation link",
            False,
        ),
        (
            {
                "feedback_emails_enabled": False,
                "digest_enabled": False,
                "has_usable_email": False,
                "has_email": False,
                "email_verified": False,
            },
            "No email connected",
            "is-none",
            "No email address is connected",
            "confirmation link",
            True,
        ),
    ],
)
def test_notification_email_address_states(
    tmp_path, prefs, badge, badge_class, status_contains, hint_contains, note_hidden
):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            evaluate("document.getElementById('email-address-section').hidden", "section_hidden"),
            evaluate("document.getElementById('email-address-badge').textContent", "badge"),
            evaluate("document.getElementById('email-address-badge').className", "badge_class"),
            evaluate("document.getElementById('email-address-status').textContent", "status"),
            evaluate("document.getElementById('email-address-hint').textContent", "hint"),
            evaluate("document.getElementById('email-requirement-note').hidden", "note_hidden"),
            evaluate("document.getElementById('email-address-form').hidden", "form_hidden"),
        ],
        fetch={"/api/notifications/preferences": {"status": 200, "body": prefs}},
    )
    values = result["values"]

    assert values["section_hidden"] is False
    assert values["form_hidden"] is False
    assert values["badge"] == badge
    assert badge_class in values["badge_class"]
    assert status_contains in values["status"]
    assert hint_contains in values["hint"]
    assert values["note_hidden"] is note_hidden


@pytest.mark.parametrize(
    ("prefs", "expected_status", "expected_label", "expected_button"),
    [
        (
            {**PREFS_ON, "has_usable_email": True, "has_email": True, "email_verified": True},
            "New feedback notifications and digest summaries are sent there.",
            "New email address",
            "Send verification link",
        ),
        (
            {**PREFS_ON, "digest_enabled": False, "has_usable_email": True, "has_email": True, "email_verified": True},
            "New feedback notifications are sent there; digest summaries are off.",
            "New email address",
            "Send verification link",
        ),
        (
            {**PREFS_ON, "feedback_emails_enabled": False, "has_usable_email": True, "has_email": True, "email_verified": True},
            "Feedback emails are currently off, so nothing is sent there.",
            "New email address",
            "Send verification link",
        ),
        (
            {**PREFS_ON, "feedback_emails_enabled": False, "has_usable_email": False, "has_email": True, "email_verified": False},
            "Feedback emails are off; verify this address before turning them on.",
            "Email address",
            "Send verification link",
        ),
        (
            {**PREFS_ON, "feedback_emails_enabled": False, "has_usable_email": False, "has_email": False, "email_verified": False},
            "No email address is connected. Feedback emails are off; add and verify one before turning them on.",
            "Email address",
            "Send verification link",
        ),
    ],
)
def test_email_address_copy_reflects_saved_delivery_state(
    tmp_path, prefs, expected_status, expected_label, expected_button
):
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            evaluate("document.getElementById('email-address-status').textContent", "status"),
            evaluate("document.getElementById('email-address-label').textContent", "label"),
            evaluate("document.getElementById('send-verification-btn').textContent", "button"),
        ],
        fetch={"/api/notifications/preferences": {"status": 200, "body": prefs}},
    )
    values = result["values"]

    assert expected_status in values["status"]
    assert values["label"] == expected_label
    assert values["button"] == expected_button


def test_requirement_note_appears_when_feedback_is_toggled_on_without_a_usable_email(tmp_path):
    prefs = {
        "feedback_emails_enabled": False,
        "digest_enabled": True,
        "has_usable_email": False,
        "has_email": True,
        "email_verified": False,
    }
    result = run_harness(
        tmp_path,
        [
            evaluate("document.getElementById('email-requirement-note').hidden", "before_hidden"),
            *set_toggle("feedback-emails-enabled", True),
            evaluate("document.getElementById('email-requirement-note').hidden", "after_hidden"),
            evaluate("document.getElementById('email-requirement-note').textContent", "after_text"),
            evaluate("document.getElementById('preferences-status').textContent", "dirty"),
        ],
        fetch={"/api/notifications/preferences": {"status": 200, "body": prefs}},
    )
    values = result["values"]

    assert values["before_hidden"] is True
    assert values["after_hidden"] is False
    assert "paused until your account has a verified email address" in values["after_text"]
    assert "Add or verify one below" in values["after_text"]
    assert values["dirty"] == "You have unsaved changes."


def verification_fetch(status=200, body=None, **extra):
    spec = {"status": status, "body": body if body is not None else {"ok": True}}
    spec.update(extra)
    return {"/auth/email/verification/start": spec}


def test_verification_success_is_generic_and_prevents_duplicate_requests(tmp_path):
    fetch = {
        "/api/notifications/preferences": {"status": 200, "body": PREFS},
        "/auth/email/verification/start": {"status": 200, "body": {"ok": True}},
    }
    result = run_harness(
        tmp_path,
        [
            *type_email("maker@example.com"),
            *submit_form("email-address-form"),
            evaluate("document.getElementById('email-address-feedback').textContent", "feedback"),
            evaluate("document.getElementById('email-address-feedback').className", "feedback_class"),
            evaluate("document.getElementById('send-verification-btn').disabled", "button_disabled"),
            evaluate("document.getElementById('notification-email').value", "input_value"),
            # A second submit before typing a new address must not resend.
            *submit_form("email-address-form"),
            evaluate("document.getElementById('email-address-feedback').textContent", "still_feedback"),
            # Typing a new address re-enables the button and clears old success.
            *type_email("second@example.com"),
            evaluate("document.getElementById('send-verification-btn').disabled", "button_after_typing"),
            evaluate("document.getElementById('email-address-feedback').textContent", "feedback_after_typing"),
            *submit_form("email-address-form"),
        ],
        fetch=fetch,
    )
    values = result["values"]

    posts = requests_for(result, "POST", "/auth/email/verification/start")
    assert len(posts) == 2
    assert posts[0]["credentials"] == "same-origin"
    assert json.loads(posts[0]["body"]) == {"email": "maker@example.com"}
    assert json.loads(posts[1]["body"]) == {"email": "second@example.com"}
    assert "Check your inbox" in values["feedback"]
    assert "verification link is on its way" in values["feedback"]
    assert "is-success" in values["feedback_class"]
    assert values["button_disabled"] is True
    assert values["input_value"] == ""
    assert values["still_feedback"] == values["feedback"]
    assert values["button_after_typing"] is False
    assert values["feedback_after_typing"] == ""


def test_verification_pending_state_disables_the_button_and_blocks_resends(tmp_path):
    fetch = {
        "/api/notifications/preferences": {"status": 200, "body": PREFS},
        "/auth/email/verification/start": {"pending": True},
    }
    result = run_harness(
        tmp_path,
        [
            *type_email("maker@example.com"),
            *submit_form("email-address-form"),
            evaluate("document.getElementById('email-address-feedback').textContent", "feedback"),
            evaluate("document.getElementById('email-address-feedback').className", "feedback_class"),
            evaluate("document.getElementById('send-verification-btn').disabled", "button_disabled"),
            evaluate("document.getElementById('send-verification-btn').textContent", "button_text"),
            evaluate("document.getElementById('email-address-form').getAttribute('aria-busy')", "busy"),
            *submit_form("email-address-form"),
        ],
        fetch=fetch,
    )
    values = result["values"]

    assert len(requests_for(result, "POST", "/auth/email/verification/start")) == 1
    assert "Sending verification link" in values["feedback"]
    assert values["feedback_class"] == "form-status"
    assert values["button_disabled"] is True
    assert values["button_text"] == "Sending…"
    assert values["busy"] == "true"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (422, "Enter a valid email address"),
        (429, "Too many verification requests"),
        (500, "Could not send the verification link"),
    ],
)
def test_verification_failures_are_announced_and_allow_retry(tmp_path, status, expected):
    fetch = {
        "/api/notifications/preferences": {"status": 200, "body": PREFS},
        "/auth/email/verification/start": {"status": status, "body": {"detail": "nope"}},
    }
    result = run_harness(
        tmp_path,
        [
            *type_email("maker@example.com"),
            *submit_form("email-address-form"),
            evaluate("document.getElementById('email-address-feedback').textContent", "feedback"),
            evaluate("document.getElementById('email-address-feedback').className", "feedback_class"),
            evaluate("document.getElementById('send-verification-btn').disabled", "button_disabled"),
            evaluate("document.getElementById('preferences-card').getAttribute('aria-busy')", "busy"),
        ],
        fetch=fetch,
    )
    values = result["values"]

    assert expected in values["feedback"]
    assert "is-error" in values["feedback_class"]
    assert values["button_disabled"] is False
    assert values["busy"] == "false"


def test_verification_network_error_is_announced_and_keeps_the_email_section(tmp_path):
    fetch = {
        "/api/notifications/preferences": {"status": 200, "body": PREFS},
        "/auth/email/verification/start": {"networkError": True, "message": "offline"},
    }
    result = run_harness(
        tmp_path,
        [
            *type_email("maker@example.com"),
            *submit_form("email-address-form"),
            evaluate("document.getElementById('email-address-feedback').textContent", "feedback"),
            evaluate("document.getElementById('email-address-feedback').className", "feedback_class"),
            evaluate("document.getElementById('send-verification-btn').disabled", "button_disabled"),
            evaluate("document.getElementById('email-address-section').hidden", "section_hidden"),
        ],
        fetch=fetch,
    )
    values = result["values"]

    assert "Could not send the verification link" in values["feedback"]
    assert "is-error" in values["feedback_class"]
    assert values["button_disabled"] is False
    assert values["section_hidden"] is False


def test_verification_401_shows_session_error_and_hides_forms(tmp_path):
    fetch = {
        "/api/notifications/preferences": {"status": 200, "body": PREFS},
        "/auth/email/verification/start": {"status": 401, "body": {"detail": "expired"}},
    }
    result = run_harness(
        tmp_path,
        [
            *type_email("maker@example.com"),
            *submit_form("email-address-form"),
            evaluate("document.getElementById('preferences-form').hidden", "form_hidden"),
            evaluate("document.getElementById('email-address-section').hidden", "email_hidden"),
            evaluate("document.getElementById('preferences-error').hidden", "error_hidden"),
            evaluate("document.getElementById('preferences-error').textContent", "error"),
            evaluate("document.getElementById('send-verification-btn').disabled", "button_disabled"),
        ],
        fetch=fetch,
    )
    values = result["values"]

    assert values["form_hidden"] is True
    assert values["email_hidden"] is True
    assert values["error_hidden"] is False
    assert "Your session expired" in values["error"]
    assert values["button_disabled"] is False


def test_empty_verification_submit_is_blocked_locally(tmp_path):
    fetch = {
        "/api/notifications/preferences": {"status": 200, "body": PREFS},
        "/auth/email/verification/start": {"status": 200, "body": {"ok": True}},
    }
    result = run_harness(
        tmp_path,
        [
            *submit_form("email-address-form"),
            evaluate("document.getElementById('email-address-feedback').textContent", "feedback"),
            evaluate("document.getElementById('email-address-feedback').className", "feedback_class"),
            evaluate("document.getElementById('notification-email').getAttribute('aria-invalid')", "invalid"),
        ],
        fetch=fetch,
    )
    values = result["values"]

    assert values["feedback"] == "Enter an email address first."
    assert "is-error" in values["feedback_class"]
    assert values["invalid"] == "true"
    assert requests_for(result, "POST", "/auth/email/verification/start") == []


def test_invalid_verification_response_marks_the_input_and_restores_the_button(tmp_path):
    fetch = {
        "/api/notifications/preferences": {"status": 200, "body": PREFS},
        "/auth/email/verification/start": {"status": 422, "body": {"detail": "nope"}},
    }
    result = run_harness(
        tmp_path,
        [
            {"fn": "loadPreferences", "args": []},
            *type_email("not-an-email"),
            *submit_form("email-address-form"),
            evaluate("document.getElementById('email-address-feedback').textContent", "feedback"),
            evaluate("document.getElementById('notification-email').getAttribute('aria-invalid')", "invalid"),
            evaluate("document.getElementById('send-verification-btn').disabled", "button_disabled"),
            evaluate("document.getElementById('send-verification-btn').textContent", "button_text"),
            evaluate("document.getElementById('email-address-form').getAttribute('aria-busy')", "busy"),
        ],
        fetch=fetch,
    )
    values = result["values"]

    assert "Enter a valid email address" in values["feedback"]
    assert values["invalid"] == "true"
    assert values["button_disabled"] is False
    assert values["button_text"] == "Send verification link"
    assert values["busy"] == "false"


def test_login_returns_to_email_preferences_and_logout_starts_hidden():
    """The navbar starts logged out, even before /auth/check answers."""
    source = (FRONTEND_DIR / "email_preferences.html").read_text(encoding="utf-8")
    login_tag = re.search(r'<a[^>]*id="login-btn"[^>]*>', source).group(0)
    logout_tag = re.search(r'<a[^>]*id="logout-btn"[^>]*>', source).group(0)

    assert 'href="/auth/login?return_to=/email-preferences"' in login_tag
    # Login is visible in the initial HTML; logout is not.
    assert "style=" not in login_tag
    assert 'style="display: none;"' in logout_tag


@pytest.mark.parametrize(
    ("status", "login_display", "logout_display"),
    [
        (200, "none", "inline"),
        (401, "inline", "none"),
        (500, "inline", "none"),
    ],
)
def test_auth_check_controls_login_and_logout_visibility(
    tmp_path, status, login_display, logout_display
):
    result = run_harness(
        tmp_path,
        [
            {"fn": "checkAuth", "args": []},
            evaluate("document.getElementById('login-btn').style.display", "login"),
            evaluate("document.getElementById('logout-btn').style.display", "logout"),
        ],
        fetch={
            "/auth/check": {"status": status, "body": {"authenticated": status == 200}},
            "/api/notifications/preferences": {"status": 200, "body": PREFS},
        },
    )
    values = result["values"]

    assert values["login"] == login_display
    assert values["logout"] == logout_display


def test_auth_check_network_error_keeps_the_logged_out_header(tmp_path):
    result = run_harness(
        tmp_path,
        [
            {"fn": "checkAuth", "args": []},
            evaluate("document.getElementById('login-btn').style.display", "login"),
            evaluate("document.getElementById('logout-btn').style.display", "logout"),
        ],
        fetch={
            "/auth/check": {"networkError": True, "message": "offline"},
            "/api/notifications/preferences": {"status": 200, "body": PREFS},
        },
    )
    values = result["values"]

    assert values["login"] == "inline"
    assert values["logout"] == "none"


def test_markup_has_accessible_sections_controls_and_privacy_note():
    source = (FRONTEND_DIR / "email_preferences.html").read_text(encoding="utf-8")

    for needle in (
        'name="viewport"',
        'id="main-content"',
        "Email preferences",
        "Choose which updates you receive from Critique.",
        "Feedback notifications",
        "Notification email address",
        'for="feedback-emails-enabled"',
        'id="feedback-emails-enabled"',
        'name="feedback_emails_enabled"',
        'for="digest-enabled"',
        'id="digest-enabled"',
        'name="digest_enabled"',
        'id="save-preferences-btn"',
        "Save preferences",
        'href="/my-projects"',
        "Back to My Projects",
        'role="status"',
        'role="alert"',
        'aria-live="polite"',
        'aria-atomic="true"',
        'type="email"',
        'name="email"',
        "required",
        'autocomplete="email"',
        'inputmode="email"',
        'aria-describedby="email-address-hint"',
        "Send verification link",
        "Privacy.",
        "No marketing",
        "never include written feedback or reviewer identities",
        "queued emails",
        "@media (max-width: 520px)",
        "max-width: 860px",
        'id="theme-toggle"',
        'id="navbar-toggle"',
        'aria-label="Toggle navigation menu"',
        'aria-controls="navbar-nav"',
        "prefers-color-scheme: dark",
    ):
        assert needle in source, f"missing {needle!r} in email_preferences.html"

    # Warnings are inline status/alert regions; no toast that would duplicate
    # the same save/verification message for screen-reader users.
    assert "CritiqueUI.showToast" not in source
    # The address itself is never requested or rendered from the API; only
    # verified/unverified/missing states are shown.
    assert "user.email" not in source
    assert "email_address" not in source
