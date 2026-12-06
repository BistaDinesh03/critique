"""Frontend render tests for the My Projects action hierarchy and title editor.

These exercise the real inline JavaScript of ``my_projects.html`` through the
shared Node render harness, so they cover the markup the page actually builds,
the menu's state changes, and the request the editor sends.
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

MY_PROJECTS_ENDPOINT = "/api/projects/my/list"

WITHOUT_RESPONSES = {
    "id": 1,
    "title": "Weather App",
    "description": "A tiny forecast app",
    "response_count": 0,
    "unread_count": 0,
    "image_url": None,
}

WITH_RESPONSES = {
    "id": 2,
    "title": "Notes CLI",
    "description": "Plain-text notes",
    "response_count": 3,
    "unread_count": 2,
    "image_url": None,
}


def run_harness(tmp_path, calls, fetch=None, location="/my-projects"):
    scenario = {
        "page": (FRONTEND_DIR / "my_projects.html").as_posix(),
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
        timeout=60,
    )
    assert proc.returncode == 0, f"harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["errors"] == [], f"page script errors: {result['errors']}"
    return result


def load_cards(tmp_path, extra_calls=None, fetch=None):
    calls = [{"fn": "loadProjects", "args": []}] + (extra_calls or [])
    return run_harness(
        tmp_path,
        calls,
        fetch=fetch
        or {
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [WITHOUT_RESPONSES, WITH_RESPONSES],
            }
        },
    )


def test_cards_use_the_new_action_hierarchy(tmp_path):
    result = load_cards(tmp_path)
    html = result["html"]

    # Without responses: Share primary, View project secondary, menu has
    # Edit title + Delete (and no duplicate Share).
    assert (
        '<a href="/project/1" class="btn btn-secondary view-project" '
        'aria-label="View project: Weather App">View project</a>'
    ) in html
    assert (
        '<button type="button" id="share-toggle-1" onclick="toggleShare(this)" '
        'data-project="1" data-title="Weather App" aria-expanded="false" '
        'aria-controls="share-row-1" class="btn btn-primary share-trigger" '
        'aria-label="Share: Weather App">Share</button>'
    ) in html
    assert html.count('aria-label="Share: Weather App"') == 1

    # With responses: View feedback primary, View project secondary, and the
    # single Share entry point lives inside the menu.
    assert (
        '<a href="/project/2/results" class="btn btn-primary view-feedback" '
        'aria-label="View feedback: Notes CLI">View feedback</a>'
    ) in html
    assert (
        '<a href="/project/2" class="btn btn-ghost view-project" '
        'aria-label="View project: Notes CLI">View project</a>'
    ) in html
    assert html.count('aria-label="Share: Notes CLI"') == 1
    assert 'class="btn btn-primary share-trigger"' in html
    assert 'role="menuitem" id="share-toggle-2"' in html

    # Edit title is reachable from every menu.
    assert 'onclick="openTitleEditor(1)"' in html
    assert 'onclick="openTitleEditor(2)"' in html
    assert html.count('aria-haspopup="menu"') == 2
    assert html.count('role="menu"') == 2
    assert 'aria-label="Actions for Notes CLI"' in html


def test_menu_opens_with_focus_and_escape_returns_it_to_the_toggle(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "toggleCardMenu(document.getElementById('menu-toggle-2'));"
                    "document.getElementById('card-menu-2').hasAttribute('hidden')"
                ),
                "as": "open_hidden",
            },
            {
                "evaluate": (
                    "document.getElementById('menu-toggle-2')"
                    ".getAttribute('aria-expanded')"
                ),
                "as": "expanded",
            },
            {
                "evaluate": (
                    "document.getElementById('title-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "editor_hidden",
            },
            {"dispatchKeydown": "Escape"},
            {
                "evaluate": (
                    "document.getElementById('card-menu-2').hasAttribute('hidden')"
                ),
                "as": "closed_hidden",
            },
            {
                "evaluate": (
                    "document.getElementById('menu-toggle-2')"
                    ".getAttribute('aria-expanded')"
                ),
                "as": "collapsed",
            },
        ],
    )

    assert result["values"]["open_hidden"] is False
    assert result["values"]["expanded"] == "true"
    assert result["values"]["editor_hidden"] is True
    # Opening focuses the first menu item; Escape closes and refocuses the
    # ellipsis trigger.
    assert result["focused"]["id"] == "menu-toggle-2"
    assert result["values"]["closed_hidden"] is True
    assert result["values"]["collapsed"] == "false"


def test_arrow_keys_move_between_menu_items(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "toggleCardMenu(document.getElementById('menu-toggle-2'))"
                )
            },
            {"dispatchKeydown": "ArrowDown"},
        ],
    )

    # Edit title is first, Share second.
    assert result["focused"]["id"] == "share-toggle-2"


def test_editor_prefills_the_current_title_and_cancel_restores_it(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "openTitleEditor(2);"
                    "document.getElementById('title-input-2').value"
                ),
                "as": "prefill",
            },
            {
                "evaluate": (
                    "document.getElementById('title-input-2').value = 'Draft';"
                    "cancelTitleEdit(2);"
                    "document.getElementById('title-input-2').value"
                ),
                "as": "after_cancel",
            },
            {
                "evaluate": (
                    "document.getElementById('title-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "hidden",
            },
        ],
    )

    assert result["values"]["prefill"] == "Notes CLI"
    assert result["values"]["after_cancel"] == "Notes CLI"
    assert result["values"]["hidden"] is True
    assert result["focused"]["id"] == "menu-toggle-2"


def test_save_updates_the_card_in_place_and_sends_only_the_title(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openTitleEditor(2);"
                    "  document.getElementById('title-input-2').value = '  Better Notes  ';"
                    "  return saveProjectTitle({preventDefault: function() {}}, 2);"
                    "})()"
                ),
                "as": "saved",
            },
            {
                "evaluate": (
                    "document.querySelectorAll('.project-title')[1].textContent"
                ),
                "as": "heading",
            },
            {
                "evaluate": (
                    "document.getElementById('title-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "hidden",
            },
            {
                "evaluate": (
                    "document.getElementById('menu-toggle-2')"
                    ".getAttribute('aria-label')"
                ),
                "as": "menu_label",
            },
            {
                "evaluate": (
                    "document.getElementById('share-toggle-2')"
                    ".getAttribute('data-title')"
                ),
                "as": "share_title",
            },
        ],
        fetch={
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [WITHOUT_RESPONSES, WITH_RESPONSES],
            },
            "/api/projects/2": {
                "status": 200,
                "body": {"id": 2, "title": "Better Notes"},
            },
        },
    )

    assert result["values"]["heading"] == "Better Notes"
    assert result["values"]["hidden"] is True
    assert result["values"]["menu_label"] == "More actions: Better Notes"
    assert result["values"]["share_title"] == "Better Notes"
    assert {"message": "Project title updated", "type": "success"} in result["toasts"]

    patch_requests = [r for r in result["requests"] if r["method"] == "PATCH"]
    assert len(patch_requests) == 1
    assert patch_requests[0]["url"] == "/api/projects/2"
    assert json.loads(patch_requests[0]["body"]) == {"title": "Better Notes"}


def test_duplicate_submit_is_prevented_while_the_request_is_in_flight(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openTitleEditor(2);"
                    "  document.getElementById('title-input-2').value = 'New title';"
                    "  void saveProjectTitle({preventDefault: function() {}}, 2);"
                    "  return document.getElementById('title-save-2').disabled;"
                    "})()"
                ),
                "as": "disabled",
            },
            {
                "evaluate": (
                    "void saveProjectTitle({preventDefault: function() {}}, 2)"
                )
            },
            {
                "evaluate": (
                    "document.getElementById('title-save-2').textContent"
                ),
                "as": "label",
            },
        ],
        fetch={
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [WITHOUT_RESPONSES, WITH_RESPONSES],
            },
            "/api/projects/2": {"pending": True},
        },
    )

    assert result["values"]["disabled"] is True
    assert result["values"]["label"] == "Saving…"
    patch_requests = [r for r in result["requests"] if r["method"] == "PATCH"]
    assert len(patch_requests) == 1


@pytest.mark.parametrize(
    "value, message",
    [
        ("   ", "Enter a project title."),
        ("x" * 201, "Title must be 200 characters or fewer."),
    ],
)
def test_client_validation_blocks_the_request(tmp_path, value, message):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openTitleEditor(2);"
                    "  document.getElementById('title-input-2').value = "
                    + json.dumps(value)
                    + ";"
                    "  return saveProjectTitle({preventDefault: function() {}}, 2);"
                    "})()"
                )
            },
            {
                "evaluate": (
                    "document.getElementById('title-error-2').textContent"
                ),
                "as": "error",
            },
            {
                "evaluate": (
                    "document.getElementById('title-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "hidden",
            },
        ],
    )

    assert result["values"]["error"] == message
    assert result["values"]["hidden"] is False
    assert [r for r in result["requests"] if r["method"] == "PATCH"] == []


def test_server_error_keeps_the_saved_title_and_shows_the_editor(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openTitleEditor(2);"
                    "  document.getElementById('title-input-2').value = 'Nope';"
                    "  return saveProjectTitle({preventDefault: function() {}}, 2);"
                    "})()"
                )
            },
            {
                "evaluate": (
                    "document.getElementById('title-editor-2')"
                    ".getAttribute('data-original-title')"
                ),
                "as": "original",
            },
            {
                "evaluate": (
                    "document.getElementById('title-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "hidden",
            },
            {
                "evaluate": (
                    "document.getElementById('title-error-2').textContent"
                ),
                "as": "error",
            },
        ],
        fetch={
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [WITHOUT_RESPONSES, WITH_RESPONSES],
            },
            "/api/projects/2": {"status": 500, "body": {"detail": "boom"}},
        },
    )

    assert result["values"]["original"] == "Notes CLI"
    assert result["values"]["hidden"] is False
    assert result["values"]["error"] == "Couldn't save the title. Try again."


def test_delete_from_the_menu_still_confirms_and_deletes(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "CritiqueUI.showConfirmModal = function(options) {"
                    "  options.onConfirm(function() {}, function() {});"
                    "};"
                    "deleteProject(2, {getAttribute: function() { return 'Notes CLI'; }});"
                    "new Promise(function(resolve) { setTimeout(resolve, 0); })"
                )
            },
        ],
        fetch={
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [WITHOUT_RESPONSES, WITH_RESPONSES],
            },
            "/api/projects/2": {"status": 204},
        },
    )

    deletes = [r for r in result["requests"] if r["method"] == "DELETE"]
    assert len(deletes) == 1
    assert deletes[0]["url"] == "/api/projects/2"
    assert {"message": "Project deleted", "type": "success"} in result["toasts"]


def test_menu_and_editor_have_focus_and_mobile_styles():
    source = (FRONTEND_DIR / "my_projects.html").read_text(encoding="utf-8")

    assert ".card-menu-toggle:focus-visible" in source
    assert ".card-menu-item:focus-visible" in source
    assert ".title-editor input:focus-visible" in source
    assert ".card-menu-list[hidden]" in source
    assert ".title-editor[hidden]" in source
    assert "@media (max-width: 480px)" in source
    # A real ellipsis icon, not a text replacement.
    assert 'viewBox="0 0 24 24" fill="currentColor"' in source
    assert 'aria-haspopup="menu"' in source
