"""Frontend render tests for sharing on Discover project cards.

Discover cards reuse the existing optional ``CritiqueShare`` module. These
tests execute the real page JavaScript inside the Node render harness and
cover the card control, lazy share panel, per-card cleanup, analytics contract,
responsive styling, and graceful fallback when the share module is unavailable.
"""

import json
import re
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

TEST_ORIGIN = "http://testserver"
DISCOVER_URL = "/api/projects/?page=1&page_size=9"

# Reads the live state of Discover's card share controls and panels out of the
# page's DOM, so assertions observe rendered behavior rather than source text.
STATE_JS = """
(function() {
    var triggers = document.querySelectorAll('.share-trigger');
    var expanded = {};
    var triggerIds = [];
    for (var i = 0; i < triggers.length; i++) {
        triggerIds.push(triggers[i].id);
        expanded[triggers[i].id] = triggers[i].getAttribute('aria-expanded');
    }
    var cards = document.querySelectorAll('.project-card');
    var cardPanels = [];
    for (var j = 0; j < cards.length; j++) {
        cardPanels.push(cards[j].querySelectorAll('.share-panel-actions').length);
    }
    return {
        panels: document.querySelectorAll('.share-panel-actions').length,
        hosts: document.querySelectorAll('.card-share-host').length,
        native: document.querySelectorAll('.share-native').length,
        triggerIds: triggerIds,
        triggerCount: triggers.length,
        expanded: expanded,
        active: activeCardShare ? activeCardShare.btn.id : null,
        cardPanels: cardPanels
    };
})()
"""

# Reads only actions in panels still attached to the live document, avoiding
# the harness's historical `created` list after a panel has been closed.
LIVE_ACTIONS_JS = """
(function() {
    var rows = document.querySelectorAll('.share-panel-actions');
    var actions = [];
    for (var i = 0; i < rows.length; i++) {
        var nodes = rows[i].querySelectorAll('.share-action');
        for (var j = 0; j < nodes.length; j++) {
            actions.push({text: nodes[j].textContent, href: nodes[j].href || null});
        }
    }
    return actions;
})()
"""


def make_project(
    project_id=41,
    title="Akiya Scout",
    question="Is the price shown up front?",
    **extra,
):
    project = {
        "id": project_id,
        "title": title,
        "description": "Scans listings for abandoned houses.",
        "question_text": question,
        "response_count": 2,
        "image_url": None,
    }
    project.update(extra)
    return project


def expected_post(project):
    return (
        f"I just shared my project, {project['title']}, on Critique and would love some "
        "honest feedback.\n\n"
        f"My question: {project['question_text']}\n\n"
        f"{TEST_ORIGIN}/project/{project['id']}"
    )


def run(tmp_path, calls, fetch=None, location="/discover", read=None):
    """Execute Discover's scripts inside the Node render harness."""
    scenario = {
        "page": (FRONTEND_DIR / "discover.html").as_posix(),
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
    """Analytics requests that tracked exactly `name`."""
    marker = "event_name=" + name
    return [
        request
        for request in result["requests"]
        if (index := request["url"].find(marker)) != -1
        and (
            index + len(marker) == len(request["url"])
            or request["url"][index + len(marker)] == "&"
        )
    ]


def share_actions(result):
    return [
        meta
        for meta in result["createdMeta"]
        if (meta.get("className") or "").split(" ")[0] == "share-action"
    ]


def native_controls(result):
    return [
        meta
        for meta in result["createdMeta"]
        if "share-native" in (meta.get("className") or "")
    ]


def anchors(result):
    return [
        meta for meta in result["createdMeta"] if (meta.get("tag") or "").lower() == "a"
    ]


def test_discover_loads_share_script_before_its_main_script():
    source = (FRONTEND_DIR / "discover.html").read_text(encoding="utf-8")
    ui_tag = '<script src="/static/ui.js"></script>'
    share_tag = '<script src="/static/share.js"></script>'
    assert ui_tag in source
    assert share_tag in source

    ui_index = source.index(ui_tag)
    share_index = source.index(share_tag)
    assert share_index > ui_index
    between = source[ui_index + len(ui_tag) : share_index]
    assert "<script" not in between
    assert share_index < source.index("function showProjects")


def test_discover_cards_render_accessible_share_controls_beside_give_feedback(tmp_path):
    first = make_project()
    second = make_project(42, "Log Lens", "Does the alert noise help?")

    result = run(tmp_path, [{"fn": "showProjects", "args": [[first, second]]}])

    card_html = "\n".join(result["created"])
    assert card_html.count('class="btn btn-secondary share-trigger"') == 2
    assert card_html.count('id="share-toggle-41"') == 1
    assert card_html.count('id="share-toggle-42"') == 1

    assert (
        '<button type="button" id="share-toggle-41" data-project="41" '
        'data-title="Akiya Scout" '
        'data-question="Is the price shown up front?" '
        'aria-expanded="false" aria-controls="share-row-41" '
        'class="btn btn-secondary share-trigger" '
        'aria-label="Share: Akiya Scout">Share</button>'
    ) in card_html
    assert 'aria-label="Share: Log Lens"' in card_html
    assert 'aria-controls="share-row-42"' in card_html
    assert 'aria-expanded="false"' in card_html

    # The Share action sits in the card footer next to the unchanged Give
    # feedback link, and is never nested inside an anchor.
    assert (
        card_html.index('<div class="card-footer-actions">')
        < card_html.index('id="share-toggle-41"')
        < card_html.index('aria-label="Give feedback on Akiya Scout"')
    )
    for anchor in re.findall(r"<a\b[^>]*>.*?</a>", card_html, re.S):
        assert "share-toggle" not in anchor
        assert "share-trigger" not in anchor
    assert (
        '<a href="/project/41" class="btn btn-primary" '
        'aria-label="Give feedback on Akiya Scout">Give feedback &rarr;</a>'
    ) in card_html

    # Lazily rendered: the trigger exists, but no share panel has been built.
    flags = result["flags"]
    assert flags["share-toggle-41"]["ariaExpanded"] == "false"
    assert flags["share-toggle-41"]["ariaLabel"] == "Share: Akiya Scout"
    assert "share-trigger" in flags["share-toggle-41"]["className"]
    assert "share-row-41" not in flags
    assert events(result, "share_ui_shown") == []


def test_clicking_share_lazily_renders_the_standard_card_actions(tmp_path):
    project = make_project()

    result = run(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[project]]},
            {"clickId": "share-toggle-41"},
            {"evaluate": STATE_JS, "as": "state"},
        ],
    )

    state = result["values"]["state"]
    assert state["panels"] == 1
    assert state["hosts"] == 1
    assert state["native"] == 0
    assert state["cardPanels"] == [1]
    assert state["expanded"]["share-toggle-41"] == "true"
    assert state["active"] == "share-toggle-41"

    row_flags = result["flags"]["share-row-41"]
    assert row_flags["role"] == "group"
    assert row_flags["ariaLabel"] == "Share Akiya Scout"

    actions = share_actions(result)
    assert [action["text"] for action in actions] == [
        "X",
        "Reddit",
        "Copy link",
        "Copy post",
    ]
    assert all("share-primary" not in (a.get("className") or "") for a in actions)
    assert any(meta.get("className") == "share-grid card-share" for meta in result["createdMeta"])
    assert len([m for m in result["createdMeta"] if m.get("className") == "share-icon"]) == 4

    shown = events(result, "share_ui_shown")
    assert len(shown) == 1
    assert "project_id=41" in shown[0]["url"]
    assert events(result, "share_option_clicked") == []
    assert events(result, "share_copy_link") == []
    assert events(result, "share_copy_post") == []


def test_opened_share_panel_uses_the_cards_title_question_and_canonical_url(tmp_path):
    project = make_project()

    result = run(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[project]]},
            {"clickId": "share-toggle-41"},
            {"clickCreatedContaining": "Copy link"},
            {"clickCreatedContaining": "Copy post"},
        ],
        location="/discover?search=lens&utm_source=test",
    )

    post = expected_post(project)
    canonical = TEST_ORIGIN + "/project/41"

    x_link = next(link for link in anchors(result) if link["text"] == "X")
    assert x_link["href"].startswith("https://twitter.com/intent/tweet?text=")
    assert unquote(x_link["href"].split("text=", 1)[1]) == post

    reddit_link = next(link for link in anchors(result) if link["text"] == "Reddit")
    assert reddit_link["href"].startswith("https://www.reddit.com/submit?url=")
    params = reddit_link["href"].split("?", 1)[1].split("&")
    assert unquote(params[0].split("=", 1)[1]) == canonical
    assert unquote(params[1].split("title=", 1)[1]) == "Akiya Scout"

    # Both copy actions use the canonical URL and the live suggested post.
    assert result["clipboard"] == [canonical, post]
    copy_link_events = events(result, "share_copy_link")
    copy_post_events = events(result, "share_copy_post")
    assert len(copy_link_events) == 1
    assert len(copy_post_events) == 1
    assert "project_id=41" in copy_link_events[0]["url"]
    assert "project_id=41" in copy_post_events[0]["url"]
    assert len(events(result, "share_ui_shown")) == 1
    assert events(result, "share_option_clicked") == []


def test_only_one_card_panel_opens_at_a_time_and_toggling_closes_it(tmp_path):
    first = make_project()
    second = make_project(42, "Log Lens", "Does the alert noise help?")

    result = run(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[first, second]]},
            {"clickId": "share-toggle-41"},
            {"evaluate": STATE_JS, "as": "firstOpen"},
            {"clickId": "share-toggle-42"},
            {"evaluate": STATE_JS, "as": "secondOpen"},
            {"evaluate": LIVE_ACTIONS_JS, "as": "secondActions"},
            {"clickId": "share-toggle-42"},
            {"evaluate": STATE_JS, "as": "closed"},
            {"evaluate": LIVE_ACTIONS_JS, "as": "closedActions"},
        ],
    )

    first_open = result["values"]["firstOpen"]
    assert first_open["panels"] == 1
    assert first_open["cardPanels"] == [1, 0]
    assert first_open["expanded"] == {
        "share-toggle-41": "true",
        "share-toggle-42": "false",
    }
    assert first_open["active"] == "share-toggle-41"

    second_open = result["values"]["secondOpen"]
    assert second_open["panels"] == 1
    assert second_open["hosts"] == 1
    assert second_open["cardPanels"] == [0, 1]
    assert second_open["expanded"] == {
        "share-toggle-41": "false",
        "share-toggle-42": "true",
    }
    assert second_open["active"] == "share-toggle-42"

    # The sole rendered panel now belongs to the second project.
    second_actions = result["values"]["secondActions"]
    assert [action["text"] for action in second_actions] == [
        "X",
        "Reddit",
        "Copy link",
        "Copy post",
    ]
    x_link = next(link for link in second_actions if link["text"] == "X")
    assert "Log Lens" in unquote(x_link["href"].split("text=", 1)[1])
    assert unquote(x_link["href"].split("text=", 1)[1]).endswith(
        TEST_ORIGIN + "/project/42"
    )

    closed = result["values"]["closed"]
    assert closed["panels"] == 0
    assert closed["hosts"] == 0
    assert closed["cardPanels"] == [0, 0]
    assert closed["expanded"] == {
        "share-toggle-41": "false",
        "share-toggle-42": "false",
    }
    assert closed["active"] is None
    assert result["values"]["closedActions"] == []

    # Each lazy open is reported once for its own project.
    shown = events(result, "share_ui_shown")
    assert len(shown) == 2
    assert "project_id=41" in shown[0]["url"]
    assert "project_id=42" in shown[1]["url"]


def test_native_device_share_is_optional_and_uses_the_projects_data(tmp_path):
    project = make_project()
    post = expected_post(project)

    result = run(
        tmp_path,
        [
            {
                "evaluate": (
                    "navigator.share = function(payload) { "
                    "window.__sharedPayload = payload; return Promise.resolve(); }; "
                    "navigator.canShare = function() { return true; }; 'installed'"
                ),
                "as": "installed",
            },
            {"fn": "showProjects", "args": [[project]]},
            {"clickId": "share-toggle-41"},
            {"clickCreatedContaining": "Share via device"},
            {"evaluate": "window.__sharedPayload", "as": "payload"},
        ],
    )

    native = native_controls(result)
    assert len(native) == 1
    assert native[0]["text"] == "Share via device"
    assert [action["text"] for action in share_actions(result)] == [
        "X",
        "Reddit",
        "Copy link",
        "Copy post",
    ]

    payload = result["values"]["payload"]
    assert payload["title"] == "Akiya Scout"
    assert payload["url"] == TEST_ORIGIN + "/project/41"
    assert payload["text"] == post

    option_events = events(result, "share_option_clicked")
    assert len(option_events) == 1
    assert "project_id=41" in option_events[0]["url"]
    assert len(events(result, "share_ui_shown")) == 1
    assert result["clipboard"] == []


def test_share_actions_report_existing_events_without_duplicate_tracking(tmp_path):
    project = make_project()
    post = expected_post(project)

    result = run(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[project]]},
            {"clickId": "share-toggle-41"},
            {"clickCreatedContaining": "X"},
            {"clickCreatedContaining": "Copy link"},
        ],
    )

    # X opens the fixed compose endpoint with the card's post and reports the
    # option click; Copy link copies the canonical project URL and reports its
    # own copy event. Opening the panel is reported exactly once.
    assert len(result["opened"]) == 1
    opened = result["opened"][0]
    assert opened["url"].startswith("https://twitter.com/intent/tweet?text=")
    assert unquote(opened["url"].split("text=", 1)[1]) == post
    assert "noopener" in (opened["features"] or "")

    assert result["clipboard"] == [TEST_ORIGIN + "/project/41"]
    assert len(events(result, "share_ui_shown")) == 1
    option_events = events(result, "share_option_clicked")
    assert len(option_events) == 1
    assert "project_id=41" in option_events[0]["url"]
    copy_events = events(result, "share_copy_link")
    assert len(copy_events) == 1
    assert "project_id=41" in copy_events[0]["url"]
    assert events(result, "share_copy_post") == []


def test_search_rerender_clears_the_open_panel_and_share_still_works(tmp_path):
    first = make_project()
    second = make_project(42, "Log Lens", "Does the alert noise help?")

    result = run(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[first, second]]},
            {"clickId": "share-toggle-42"},
            {"evaluate": STATE_JS, "as": "beforeSearch"},
            {"evaluate": "setSearch('lens')", "as": "searched"},
            {"evaluate": STATE_JS, "as": "afterSearch"},
            {"clickId": "share-toggle-42"},
            {"evaluate": STATE_JS, "as": "reopened"},
        ],
        fetch={
            "/api/projects/?page=1&page_size=9&search=lens": {
                "status": 200,
                "body": {"items": [second], "total_pages": 1, "total": 1},
            }
        },
    )

    assert result["values"]["beforeSearch"]["panels"] == 1
    after_search = result["values"]["afterSearch"]
    assert after_search["panels"] == 0
    assert after_search["hosts"] == 0
    assert after_search["active"] is None
    assert after_search["triggerCount"] == 1
    assert after_search["triggerIds"] == ["share-toggle-42"]
    assert after_search["expanded"] == {"share-toggle-42": "false"}
    assert after_search["cardPanels"] == [0]

    reopened = result["values"]["reopened"]
    assert reopened["panels"] == 1
    assert reopened["hosts"] == 1
    assert reopened["triggerCount"] == 1
    assert reopened["expanded"] == {"share-toggle-42": "true"}
    assert reopened["cardPanels"] == [1]
    assert reopened["active"] == "share-toggle-42"
    assert [action["text"] for action in share_actions(result)] == [
        "X",
        "Reddit",
        "Copy link",
        "Copy post",
    ]
    x_link = next(link for link in anchors(result) if link["text"] == "X")
    assert unquote(x_link["href"].split("text=", 1)[1]).endswith(
        TEST_ORIGIN + "/project/42"
    )


def test_pagination_rerender_clears_the_open_panel_and_share_still_works(tmp_path):
    first = make_project()
    second = make_project(42, "Log Lens", "Does the alert noise help?")
    third = make_project(43, "Page Three", "Is page two discoverable?")

    result = run(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[first, second]]},
            {"clickId": "share-toggle-41"},
            {"evaluate": "totalPages = 2; changePage(1)", "as": "changed"},
            {"evaluate": STATE_JS, "as": "afterPageChange"},
            {"clickId": "share-toggle-43"},
            {"evaluate": STATE_JS, "as": "reopened"},
        ],
        fetch={
            "/api/projects/?page=2&page_size=9": {
                "status": 200,
                "body": {"items": [third], "total_pages": 2, "total": 10},
            }
        },
    )

    after_change = result["values"]["afterPageChange"]
    assert after_change["panels"] == 0
    assert after_change["hosts"] == 0
    assert after_change["active"] is None
    assert after_change["triggerCount"] == 1
    assert after_change["triggerIds"] == ["share-toggle-43"]
    assert after_change["expanded"] == {"share-toggle-43": "false"}
    assert after_change["cardPanels"] == [0]

    reopened = result["values"]["reopened"]
    assert reopened["panels"] == 1
    assert reopened["hosts"] == 1
    assert reopened["triggerCount"] == 1
    assert reopened["expanded"] == {"share-toggle-43": "true"}
    assert reopened["cardPanels"] == [1]
    assert reopened["active"] == "share-toggle-43"

    x_link = next(link for link in anchors(result) if link["text"] == "X")
    assert "Page Three" in unquote(x_link["href"].split("text=", 1)[1])
    assert unquote(x_link["href"].split("text=", 1)[1]).endswith(
        TEST_ORIGIN + "/project/43"
    )


def test_filter_rerender_clears_the_open_panel_and_share_still_works(tmp_path):
    first = make_project()
    second = make_project(42, "Log Lens", "Does the alert noise help?")

    result = run(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[first, second]]},
            {"clickId": "share-toggle-42"},
            {
                "evaluate": (
                    "isAuthenticated = true; syncHideAnsweredControl(); "
                    "setHideAnswered(true)"
                ),
                "as": "filtered",
            },
            {"evaluate": STATE_JS, "as": "afterFilter"},
            {"clickId": "share-toggle-42"},
            {"evaluate": STATE_JS, "as": "reopened"},
        ],
        fetch={
            "/api/projects/?page=1&page_size=9&hide_answered=true": {
                "status": 200,
                "body": {"items": [second], "total_pages": 1, "total": 1},
            }
        },
    )

    after_filter = result["values"]["afterFilter"]
    assert after_filter["panels"] == 0
    assert after_filter["hosts"] == 0
    assert after_filter["active"] is None
    assert after_filter["triggerCount"] == 1
    assert after_filter["triggerIds"] == ["share-toggle-42"]
    assert after_filter["expanded"] == {"share-toggle-42": "false"}
    assert after_filter["cardPanels"] == [0]

    reopened = result["values"]["reopened"]
    assert reopened["panels"] == 1
    assert reopened["hosts"] == 1
    assert reopened["expanded"] == {"share-toggle-42": "true"}
    assert reopened["cardPanels"] == [1]
    assert reopened["active"] == "share-toggle-42"
    x_link = next(link for link in anchors(result) if link["text"] == "X")
    assert unquote(x_link["href"].split("text=", 1)[1]).endswith(
        TEST_ORIGIN + "/project/42"
    )


def test_empty_state_and_error_rerenders_also_close_any_open_share_panel(tmp_path):
    project = make_project()

    result = run(
        tmp_path,
        [
            {"fn": "showProjects", "args": [[project]]},
            {"clickId": "share-toggle-41"},
            {"fn": "showEmpty", "args": []},
            {"evaluate": STATE_JS, "as": "afterEmpty"},
            {"fn": "showProjects", "args": [[project]]},
            {"clickId": "share-toggle-41"},
            {"fn": "showError", "args": []},
            {"evaluate": STATE_JS, "as": "afterError"},
        ],
    )

    after_empty = result["values"]["afterEmpty"]
    assert after_empty["panels"] == 0
    assert after_empty["hosts"] == 0
    assert after_empty["active"] is None
    assert after_empty["triggerCount"] == 0

    after_error = result["values"]["afterError"]
    assert after_error["panels"] == 0
    assert after_error["hosts"] == 0
    assert after_error["active"] is None
    assert after_error["triggerCount"] == 0


def test_missing_share_module_renders_cards_without_a_dead_share_button(tmp_path):
    project = make_project()

    result = run(
        tmp_path,
        [
            {"evaluate": "delete window.CritiqueShare; 'deleted'", "as": "deleted"},
            {"fn": "showProjects", "args": [[project]]},
            {"evaluate": STATE_JS, "as": "state"},
        ],
    )

    card_html = "\n".join(result["created"])
    assert "share-toggle" not in card_html
    assert "share-trigger" not in card_html
    assert "Share: Akiya Scout" not in card_html
    # The Discover card and its existing feedback action remain fully usable.
    assert '<h2 class="project-title"><a href="/project/41">Akiya Scout</a></h2>' in card_html
    assert (
        '<a href="/project/41" class="btn btn-primary" '
        'aria-label="Give feedback on Akiya Scout">Give feedback &rarr;</a>'
    ) in card_html

    state = result["values"]["state"]
    assert state["triggerCount"] == 0
    assert state["panels"] == 0
    assert state["cardPanels"] == [0]
    assert events(result, "share_ui_shown") == []


@pytest.mark.parametrize(
    "module_js",
    [
        "window.CritiqueShare = {};",
        "window.CritiqueShare = { projectUrl: null, renderCardShareRow: 'broken' };",
        "window.CritiqueShare = { projectUrl: function(id) { return '/project/' + id; } };",
    ],
)
def test_incomplete_share_module_omits_the_share_button(tmp_path, module_js):
    project = make_project()

    result = run(
        tmp_path,
        [
            {"evaluate": module_js + " 'stubbed'", "as": "stubbed"},
            {"fn": "showProjects", "args": [[project]]},
            {"evaluate": STATE_JS, "as": "state"},
        ],
    )

    card_html = "\n".join(result["created"])
    assert "share-toggle" not in card_html
    assert "share-trigger" not in card_html
    assert 'aria-label="Give feedback on Akiya Scout"' in card_html
    assert result["values"]["state"]["triggerCount"] == 0


@pytest.mark.parametrize(
    "failure_js",
    [
        "window.CritiqueShare.renderCardShareRow = function() { throw new Error('share failed'); };",
        "window.CritiqueShare.renderCardShareRow = function() { return null; };",
        "window.CritiqueShare.renderCardShareRow = function() { return document.createElement('div'); };",
    ],
)
def test_share_render_failure_leaves_no_panel_and_keeps_the_card_usable(
    tmp_path, failure_js
):
    project = make_project()

    result = run(
        tmp_path,
        [
            {"evaluate": failure_js + " 'broken'", "as": "broken"},
            {"fn": "showProjects", "args": [[project]]},
            {"clickId": "share-toggle-41"},
            {"evaluate": STATE_JS, "as": "state"},
        ],
    )

    state = result["values"]["state"]
    assert state["panels"] == 0
    assert state["hosts"] == 0
    assert state["native"] == 0
    assert state["active"] is None
    assert state["cardPanels"] == [0]
    assert state["expanded"] == {"share-toggle-41": "false"}

    card_html = "\n".join(result["created"])
    assert 'aria-label="Give feedback on Akiya Scout"' in card_html
    assert events(result, "share_ui_shown") == []


def test_card_title_and_question_are_escaped_in_share_controls_and_markup(tmp_path):
    title = 'Acme <img src=x onerror="window.__xss=1"> & "Lab"'
    question = 'Does <script>window.__xss=2</script> "work"?'
    project = make_project(55, title=title, question=question)

    result = run(tmp_path, [{"fn": "showProjects", "args": [[project]]}])

    card_html = result["created"][0]
    assert "<img src=x" not in card_html
    assert "<script>window.__xss" not in card_html
    assert 'onerror="' not in card_html
    assert "&lt;img src=x onerror=&quot;window.__xss=1&quot;&gt;" in card_html
    assert "Does &lt;script&gt;window.__xss=2&lt;/script&gt; &quot;work&quot;?" in card_html
    assert (
        'aria-label="Share: Acme &lt;img src=x onerror=&quot;window.__xss=1&quot;&gt; '
        '&amp; &quot;Lab&quot;"'
    ) in card_html
    assert (
        'aria-label="Give feedback on Acme &lt;img src=x '
        'onerror=&quot;window.__xss=1&quot;&gt; &amp; &quot;Lab&quot;"'
    ) in card_html
    assert result["flags"]["share-toggle-55"]["ariaExpanded"] == "false"


def test_discover_footer_actions_have_44px_targets_and_stack_on_mobile():
    source = (FRONTEND_DIR / "discover.html").read_text(encoding="utf-8")

    actions = re.search(r"\.card-footer-actions\s*\{(.*?)\}", source, re.S)
    assert actions is not None
    assert "display: flex" in actions.group(1)
    assert "flex-wrap: wrap" in actions.group(1)
    assert "min-width: 0" in actions.group(1)

    action_button = re.search(r"\.card-footer-actions\s+\.btn\s*\{(.*?)\}", source, re.S)
    assert action_button is not None
    assert "min-height: 44px" in action_button.group(1)
    assert "white-space: nowrap" in action_button.group(1)

    host = re.search(r"\.card-share-host\s*\{(.*?)\}", source, re.S)
    assert host is not None
    assert "max-width: 100%" in host.group(1)
    assert "min-width: 0" in host.group(1)

    mobile_actions = re.search(
        r"@media \(max-width: 600px\)\s*\{[\s\S]*?\.card-footer-actions\s*\{(.*?)\}",
        source,
        re.S,
    )
    assert mobile_actions is not None
    assert "flex-direction: column" in mobile_actions.group(1)
    assert "width: 100%" in mobile_actions.group(1)
