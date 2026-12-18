"""Frontend render tests for the My Projects action hierarchy and title editor.

These exercise the real inline JavaScript of ``my_projects.html`` through the
shared Node render harness, so they cover the markup the page actually builds,
the menu's state changes, and the request the editor sends.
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

    # With responses: Share is now also visible, View feedback primary,
    # View project secondary, and Share lives alongside them.
    assert (
        '<a href="/project/2/results" class="btn btn-primary view-feedback" '
        'aria-label="View feedback: Notes CLI">View feedback</a>'
    ) in html
    assert (
        '<a href="/project/2" class="btn btn-ghost view-project" '
        'aria-label="View project: Notes CLI">View project</a>'
    ) in html
    assert 'aria-label="Share: Notes CLI"' in html
    assert 'share-toggle-2' in html

    # Edit title and Edit description are reachable from every menu; each menu
    # holds exactly the three remaining actions, with no empty separator where
    # Share used to be.
    assert 'onclick="openTitleEditor(1)"' in html
    assert 'onclick="openTitleEditor(2)"' in html
    assert 'onclick="openDescriptionEditor(1)"' in html
    assert 'onclick="openDescriptionEditor(2)"' in html
    assert html.count('aria-haspopup="menu"') == 2
    assert html.count('role="menu"') == 2
    assert html.count('role="menuitem"') == 6
    assert html.count('class="card-menu"') == 2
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

    # Edit title is first, Edit description second, Delete third.
    assert result["focused"]["id"] == "menu-edit-description-2"


def test_one_click_opens_the_menu_even_when_the_icon_is_the_target(tmp_path):
    """The ellipsis SVG is the click target; that click must not close the menu.

    Regression: the outside-click handler compared ``event.target`` to the
    button itself. A click on the SVG glyph did not match, so the same click
    opened and immediately closed the menu until the user happened to hit the
    button's padding.
    """
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  var toggle = document.getElementById('menu-toggle-2');"
                    "  var icon = toggle.querySelector('svg');"
                    "  toggleCardMenu(toggle);"
                    "  handleCardMenuDocumentClick({ target: icon });"
                    "  return document.getElementById('card-menu-2')"
                    "    .hasAttribute('hidden');"
                    "})()"
                ),
                "as": "hidden",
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
                    "closestClass(document.getElementById('menu-toggle-2'), "
                    "'project-card').classList.contains('menu-open')"
                ),
                "as": "card_open",
            },
        ],
    )

    assert result["values"]["hidden"] is False
    assert result["values"]["expanded"] == "true"
    assert result["values"]["card_open"] is True


def test_second_click_on_the_ellipsis_closes_the_menu(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  var toggle = document.getElementById('menu-toggle-2');"
                    "  var icon = toggle.querySelector('svg');"
                    "  toggleCardMenu(toggle);"
                    "  handleCardMenuDocumentClick({ target: icon });"
                    "  toggleCardMenu(toggle);"
                    "  handleCardMenuDocumentClick({ target: icon });"
                    "  return document.getElementById('card-menu-2')"
                    "    .hasAttribute('hidden');"
                    "})()"
                ),
                "as": "hidden",
            },
            {
                "evaluate": (
                    "document.getElementById('menu-toggle-2')"
                    ".getAttribute('aria-expanded')"
                ),
                "as": "expanded",
            },
        ],
    )

    assert result["values"]["hidden"] is True
    assert result["values"]["expanded"] == "false"
    assert result["focused"]["id"] == "menu-toggle-2"


def test_clicks_inside_the_menu_stay_open_and_outside_clicks_close_it(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  toggleCardMenu(document.getElementById('menu-toggle-2'));"
                    "  handleCardMenuDocumentClick({"
                    "    target: document.getElementById('menu-edit-2')"
                    "  });"
                    "  return document.getElementById('card-menu-2')"
                    "    .hasAttribute('hidden');"
                    "})()"
                ),
                "as": "inside_hidden",
            },
            {
                "evaluate": (
                    "(function() {"
                    "  handleCardMenuDocumentClick({"
                    "    target: document.getElementById('content')"
                    "  });"
                    "  return document.getElementById('card-menu-2')"
                    "    .hasAttribute('hidden');"
                    "})()"
                ),
                "as": "outside_hidden",
            },
        ],
    )

    assert result["values"]["inside_hidden"] is False
    assert result["values"]["outside_hidden"] is True


def test_menu_actions_do_not_navigate_the_card(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  toggleCardMenu(document.getElementById('menu-toggle-2'));"
                    "  handleCardMenuDocumentClick({"
                    "    target: document.getElementById('menu-edit-2')"
                    "  });"
                    "  openTitleEditor(2);"
                    "  return window.location.pathname;"
                    "})()"
                ),
                "as": "path",
            },
        ],
    )

    assert result["values"]["path"] == "/my-projects"

    html = result["html"]
    start = html.index('id="card-menu-2"')
    end = html.index('id="title-editor-2"')
    menu = html[start:end]
    # The menu is built from buttons only: no link can navigate to the card.
    assert "<a " not in menu
    assert menu.count('type="button"') == 3


def test_delete_menu_item_still_opens_the_confirmation_modal(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  var seen = null;"
                    "  CritiqueUI.showConfirmModal = function(options) {"
                    "    seen = options;"
                    "  };"
                    "  deleteProject(2, {getAttribute: function() {"
                    "    return 'Notes CLI';"
                    "  }});"
                    "  return JSON.stringify({"
                    "    title: seen.title,"
                    "    message: seen.message,"
                    "    confirmText: seen.confirmText,"
                    "    destructive: seen.destructive"
                    "  });"
                    "})()"
                ),
                "as": "modal",
            },
        ],
    )

    assert json.loads(result["values"]["modal"]) == {
        "title": "Delete project?",
        "message": (
            'This will permanently delete "Notes CLI" and its feedback.'
        ),
        "confirmText": "Delete",
        "destructive": True,
    }


def test_opening_one_menu_closes_the_other(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  var first = document.getElementById('menu-toggle-1');"
                    "  var second = document.getElementById('menu-toggle-2');"
                    "  toggleCardMenu(first);"
                    "  handleCardMenuDocumentClick({"
                    "    target: first.querySelector('svg')"
                    "  });"
                    "  toggleCardMenu(second);"
                    "  handleCardMenuDocumentClick({"
                    "    target: second.querySelector('svg')"
                    "  });"
                    "  return JSON.stringify({"
                    "    firstHidden: document.getElementById('card-menu-1')"
                    "      .hasAttribute('hidden'),"
                    "    secondHidden: document.getElementById('card-menu-2')"
                    "      .hasAttribute('hidden'),"
                    "    firstExpanded: first.getAttribute('aria-expanded'),"
                    "    secondExpanded: second.getAttribute('aria-expanded')"
                    "  });"
                    "})()"
                ),
                "as": "state",
            },
        ],
    )

    state = json.loads(result["values"]["state"])
    assert state == {
        "firstHidden": True,
        "secondHidden": False,
        "firstExpanded": "false",
        "secondExpanded": "true",
    }


def test_menu_contains_edit_title_edit_description_and_delete(tmp_path):
    html = load_cards(tmp_path)["html"]
    start = html.index('id="card-menu-2"')
    end = html.index('id="title-editor-2"')
    menu = html[start:end]

    assert menu.count('role="menuitem"') == 3
    assert '>Edit title</button>' in menu
    assert '>Edit description</button>' in menu
    assert '>Delete</button>' in menu
    # Share is now shown on cards with responses in card-actions, not in the menu.
    assert 'share-toggle-2' not in menu
    # Delete is the only separated, danger-coloured action.
    assert menu.count("card-menu-item-danger") == 1
    assert 'id="menu-delete-2"' in menu


def test_floating_menu_layout_never_changes_card_height(tmp_path):
    source = (FRONTEND_DIR / "my_projects.html").read_text(encoding="utf-8")

    # The trigger and menu share a positioned wrapper, and the menu is taken
    # out of flow so it cannot grow the card or reflow the grid.
    assert ".card-menu {" in source
    assert "position: relative;" in source
    assert ".card-menu-list {" in source
    assert "position: absolute;" in source
    assert "top: calc(100% + var(--space-2));" in source
    assert "bottom: calc(100% + var(--space-2));" in source
    assert "max-width: calc(100vw - 2rem);" in source
    assert "z-index: 40;" in source

    # The card may show the floating menu without clipping it, and is raised
    # above its neighbours while open.
    card_menu = re.search(r"\.card-menu\s*\{([^}]*)\}", source)
    assert card_menu is not None
    assert re.search(r"margin-left:\s*auto\s*;", card_menu.group(1))
    assert ".project-card.menu-open {" in source
    assert "z-index: 10;" in source
    assert "overflow: visible;" in source
    assert "border-radius: 9px 9px 0 0;" in source
    assert "setCardMenuOpen(toggle, true);" in source
    assert "placeCardMenu(toggle, list);" in source
    assert "card-menu-list-up" in source

    # Wired exactly once, with containment rather than identity for the icon.
    assert (
        "document.addEventListener('click', handleCardMenuDocumentClick);"
        in source
    )
    assert source.count(
        "document.addEventListener('click', handleCardMenuDocumentClick);"
    ) == 1
    assert "toggle.contains && toggle.contains(target)" in source
    assert "target === activeCardMenu.toggle" not in source


def test_menu_styles_remain_touch_friendly_at_mobile_widths():
    source = (FRONTEND_DIR / "my_projects.html").read_text(encoding="utf-8")

    assert "@media (max-width: 480px)" in source
    assert "min-height: 44px;" in source
    assert "min-width: 176px;" in source

    toggle = re.search(r"\.card-menu-toggle\s*\{([^}]*)\}", source)
    assert toggle is not None
    assert re.search(r"width:\s*44px\s*;", toggle.group(1))
    assert re.search(r"height:\s*44px\s*;", toggle.group(1))
    assert not re.search(
        r"\.card-menu-toggle\s*\{[^}]*width:\s*38px", source, re.S
    )
    assert not re.search(
        r"\.card-menu-toggle\s*\{[^}]*height:\s*38px", source, re.S
    )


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
                    "document.getElementById('menu-edit-2')"
                    ".getAttribute('aria-label')"
                ),
                "as": "edit_label",
            },
            {
                "evaluate": (
                    "document.getElementById('menu-edit-description-2')"
                    ".getAttribute('aria-label')"
                ),
                "as": "edit_desc_label",
            },
            {
                "evaluate": (
                    "document.getElementById('menu-delete-2')"
                    ".getAttribute('data-title')"
                ),
                "as": "delete_title",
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
    assert result["values"]["edit_label"] == "Edit title: Better Notes"
    assert result["values"]["edit_desc_label"] == "Edit description: Better Notes"
    assert result["values"]["delete_title"] == "Better Notes"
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


# ---------------------------------------------------------------
# Description editor
# ---------------------------------------------------------------

def test_description_editor_prefills_the_current_description_and_cancel_restores_it(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "openDescriptionEditor(2);"
                    "document.getElementById('description-input-2').value"
                ),
                "as": "prefill",
            },
            {
                "evaluate": (
                    "document.getElementById('description-input-2').value = 'Draft';"
                    "cancelDescriptionEdit(2);"
                    "document.getElementById('description-input-2').value"
                ),
                "as": "after_cancel",
            },
            {
                "evaluate": (
                    "document.getElementById('description-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "hidden",
            },
        ],
    )

    assert result["values"]["prefill"] == "Plain-text notes"
    assert result["values"]["after_cancel"] == "Plain-text notes"
    assert result["values"]["hidden"] is True
    assert result["focused"]["id"] == "menu-toggle-2"


def test_save_updates_the_card_description_and_sends_only_the_description(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openDescriptionEditor(2);"
                    "  document.getElementById('description-input-2').value ="
                    " '  Better description  ';"
                    "  return saveProjectDescription({preventDefault: function() {}}, 2);"
                    "})()"
                ),
                "as": "saved",
            },
            {
                "evaluate": (
                    "document.querySelectorAll('.project-desc')[1].textContent"
                ),
                "as": "card_desc",
            },
            {
                "evaluate": (
                    "document.getElementById('description-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "hidden",
            },
            {
                "evaluate": (
                    "document.getElementById('description-editor-2')"
                    ".getAttribute('data-original-description')"
                ),
                "as": "original",
            },
        ],
        fetch={
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [WITHOUT_RESPONSES, WITH_RESPONSES],
            },
            "/api/projects/2": {
                "status": 200,
                "body": {
                    "id": 2,
                    "title": "Notes CLI",
                    "description": "Better description",
                },
            },
        },
    )

    assert result["values"]["card_desc"] == "Better description"
    assert result["values"]["hidden"] is True
    assert result["values"]["original"] == "Better description"
    assert {"message": "Project description updated", "type": "success"} in result["toasts"]

    patch_requests = [r for r in result["requests"] if r["method"] == "PATCH"]
    assert len(patch_requests) == 1
    assert patch_requests[0]["url"] == "/api/projects/2"
    assert json.loads(patch_requests[0]["body"]) == {
        "description": "Better description"
    }


def test_clearing_the_description_removes_it_from_the_card(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openDescriptionEditor(2);"
                    "  document.getElementById('description-input-2').value = '   ';"
                    "  return saveProjectDescription({preventDefault: function() {}}, 2);"
                    "})()"
                )
            },
            {
                "evaluate": "document.querySelectorAll('.project-desc').length",
                "as": "count",
            },
            {
                "evaluate": (
                    "document.getElementById('description-input-2').value"
                ),
                "as": "input",
            },
            {
                "evaluate": (
                    "document.getElementById('description-editor-2')"
                    ".getAttribute('data-original-description')"
                ),
                "as": "original",
            },
        ],
        fetch={
            MY_PROJECTS_ENDPOINT: {
                "status": 200,
                "body": [WITHOUT_RESPONSES, WITH_RESPONSES],
            },
            "/api/projects/2": {
                "status": 200,
                "body": {"id": 2, "title": "Notes CLI", "description": None},
            },
        },
    )

    # Only the second card's description is gone; the first card keeps its own.
    assert result["values"]["count"] == 1
    assert result["values"]["input"] == ""
    assert result["values"]["original"] == ""

    patch_requests = [r for r in result["requests"] if r["method"] == "PATCH"]
    assert len(patch_requests) == 1
    assert json.loads(patch_requests[0]["body"]) == {"description": ""}


def test_description_over_the_server_limit_is_blocked_client_side(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openDescriptionEditor(2);"
                    "  document.getElementById('description-input-2').value ="
                    " 'x'.repeat(5001);"
                    "  return saveProjectDescription({preventDefault: function() {}}, 2);"
                    "})()"
                )
            },
            {
                "evaluate": (
                    "document.getElementById('description-error-2').textContent"
                ),
                "as": "error",
            },
            {
                "evaluate": (
                    "document.getElementById('description-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "hidden",
            },
        ],
    )

    assert result["values"]["error"] == "Description must be 5000 characters or fewer."
    assert result["values"]["hidden"] is False
    assert [r for r in result["requests"] if r["method"] == "PATCH"] == []


def test_description_server_error_keeps_the_saved_value_and_shows_the_editor(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openDescriptionEditor(2);"
                    "  document.getElementById('description-input-2').value = 'Nope';"
                    "  return saveProjectDescription({preventDefault: function() {}}, 2);"
                    "})()"
                )
            },
            {
                "evaluate": (
                    "document.getElementById('description-editor-2')"
                    ".getAttribute('data-original-description')"
                ),
                "as": "original",
            },
            {
                "evaluate": (
                    "document.getElementById('description-editor-2')"
                    ".hasAttribute('hidden')"
                ),
                "as": "hidden",
            },
            {
                "evaluate": (
                    "document.getElementById('description-error-2').textContent"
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

    assert result["values"]["original"] == "Plain-text notes"
    assert result["values"]["hidden"] is False
    assert result["values"]["error"] == "Couldn't save the description. Try again."


def test_opening_one_inline_editor_closes_the_other(tmp_path):
    result = load_cards(
        tmp_path,
        [
            {
                "evaluate": (
                    "(function() {"
                    "  openTitleEditor(2);"
                    "  openDescriptionEditor(2);"
                    "  return document.getElementById('title-editor-2')"
                    "    .hasAttribute('hidden');"
                    "})()"
                ),
                "as": "title_hidden",
            },
            {
                "evaluate": (
                    "(function() {"
                    "  openTitleEditor(2);"
                    "  return document.getElementById('description-editor-2')"
                    "    .hasAttribute('hidden');"
                    "})()"
                ),
                "as": "description_hidden",
            },
        ],
    )

    assert result["values"]["title_hidden"] is True
    assert result["values"]["description_hidden"] is True
