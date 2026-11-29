"""Regression tests for the broken-screenshot fallback.

When a project image URL is valid but the image itself fails to load, the page
must not leave a dead "View full image" link behind. Both the project detail
page and the submission preview hide the image and the link and show a plain
"No screenshot available" message instead.

The tests run the real page scripts inside ``frontend_render_harness.js`` and
assert on the DOM those scripts produce, the same boundary as the rest of the
frontend suite.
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

DETAIL_PROJECT = {
    "project": {
        "id": 7,
        "title": "Invoice Radar",
        "description": "Tracks overdue invoices.",
        "image_url": "https://example.com/shot.png",
        "url": "https://example.com/invoice-radar",
        "response_count": 0,
    },
    "question": {
        "id": 1,
        "text": "Is the pricing clear?",
        "is_active": True,
        "project_id": 7,
    },
}

FILLED = {
    "title": "Akiya Scout",
    "description": "Scans listings for abandoned houses",
    "url": "https://akiya-scout.example",
    "image_url": "https://akiya-scout.example/shot.png",
    "question": "Is the price shown up front?",
}

OK_HOME = {"status": 200, "body": {"total": 0, "items": []}}

DETAIL_STATE = (
    "(function() {"
    "  var img = document.querySelector('#project-screenshot');"
    "  var link = document.querySelector('#project-screenshot-link');"
    "  var fallback = document.querySelector('.project-screenshot-fallback');"
    "  return {"
    "    imgPresent: !!img,"
    "    imgHidden: img ? !!img.hidden : null,"
    "    imgDisplay: img ? (img.style.display || '') : null,"
    "    linkPresent: !!link,"
    "    linkHidden: link ? !!link.hidden : null,"
    "    linkHref: link ? link.getAttribute('href') : null,"
    "    fallbackText: fallback ? fallback.textContent : null,"
    "    fallbackRole: fallback ? fallback.getAttribute('role') : null"
    "  };"
    "})()"
)

SMALL_STATE = (
    "(function() {"
    "  var img = document.getElementById('preview-image');"
    "  var fallback = document.getElementById('preview-image-fallback');"
    "  return {"
    "    imgHidden: !!img.hidden,"
    "    imgDisplay: img.style.display || '',"
    "    imgSrc: img.src || null,"
    "    fallbackHidden: fallback ? !!fallback.hidden : null"
    "  };"
    "})()"
)

FULL_STATE = (
    "(function() {"
    "  var content = document.getElementById('full-preview-content');"
    "  var img = content.querySelector('#preview-full-image');"
    "  var link = content.querySelector('#preview-full-image-link');"
    "  var fallback = content.querySelector('.project-screenshot-fallback');"
    "  return {"
    "    imgPresent: !!img,"
    "    imgHidden: img ? !!img.hidden : null,"
    "    imgDisplay: img ? (img.style.display || '') : null,"
    "    linkPresent: !!link,"
    "    linkHidden: link ? !!link.hidden : null,"
    "    linkHref: link ? link.getAttribute('href') : null,"
    "    fallbackText: fallback ? fallback.textContent : null,"
    "    fallbackRole: fallback ? fallback.getAttribute('role') : null"
    "  };"
    "})()"
)


def _harness(tmp_path, page, calls, fetch=None, location="/"):
    scenario = {
        "page": page.as_posix(),
        "calls": calls,
        "read": {"byId": "content" if page.name == "project_detail.html" else "created"},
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


def run_detail(tmp_path, calls):
    return _harness(
        tmp_path,
        FRONTEND_DIR / "project_detail.html",
        calls,
        location="/project/7",
    )


def set_fields(**values):
    assignments = [
        "document.getElementById(%s).value = %s;"
        % (json.dumps(field), json.dumps(value))
        for field, value in values.items()
    ]
    assignments.append("'filled'")
    return "".join(assignments)


def input_event():
    return {"dispatchEventId": "project-form", "eventType": "input"}


def run_preview(tmp_path, calls):
    return _harness(
        tmp_path,
        FRONTEND_DIR / "index.html",
        calls,
        fetch={"/api/projects/?": OK_HOME},
    )


def open_full(tmp_path, values):
    return run_preview(tmp_path, [
        {"evaluate": set_fields(**values), "as": "filled"},
        {"clickId": "preview-btn"},
        {"clickId": "preview"},
    ])


# ---------------------------------------------------------------------------
# Project detail page
# ---------------------------------------------------------------------------


def test_detail_valid_screenshot_keeps_image_and_full_image_link(tmp_path):
    result = run_detail(tmp_path, [
        {"fn": "renderProject", "args": [DETAIL_PROJECT, []]},
        {"evaluate": DETAIL_STATE, "as": "state"},
    ])
    state = result["values"]["state"]

    assert state["imgPresent"] is True
    assert state["imgHidden"] is False
    assert state["imgDisplay"] == ''
    assert state["linkPresent"] is True
    assert state["linkHidden"] is False
    assert state["linkHref"] == DETAIL_PROJECT["project"]["image_url"]
    assert state["fallbackText"] is None


def test_detail_broken_screenshot_hides_image_and_link_and_shows_fallback(tmp_path):
    result = run_detail(tmp_path, [
        {"fn": "renderProject", "args": [DETAIL_PROJECT, []]},
        {"dispatchEventId": "project-screenshot", "eventType": "error"},
        {"evaluate": DETAIL_STATE, "as": "state"},
    ])
    state = result["values"]["state"]

    assert state["imgPresent"] is True
    assert state["imgHidden"] is True
    assert state["imgDisplay"] == "none"
    assert state["linkPresent"] is True
    assert state["linkHidden"] is True
    assert state["fallbackText"] == "No screenshot available"
    assert state["fallbackRole"] == "status"


def test_detail_without_an_image_shows_the_same_fallback(tmp_path):
    project = json.loads(json.dumps(DETAIL_PROJECT))
    project["project"]["image_url"] = None
    result = run_detail(tmp_path, [
        {"fn": "renderProject", "args": [project, []]},
        {"evaluate": DETAIL_STATE, "as": "state"},
    ])
    state = result["values"]["state"]

    assert state["imgPresent"] is False
    assert state["linkPresent"] is False
    assert "No screenshot available" in result["html"]


# ---------------------------------------------------------------------------
# Submission preview: small card
# ---------------------------------------------------------------------------


def test_preview_small_card_valid_screenshot_is_visible(tmp_path):
    result = run_preview(tmp_path, [
        {"clickId": "preview-btn"},
        {"evaluate": set_fields(image_url=FILLED["image_url"]), "as": "filled"},
        input_event(),
        {"evaluate": SMALL_STATE, "as": "state"},
    ])
    state = result["values"]["state"]

    assert state["imgHidden"] is False
    assert state["imgDisplay"] == ''
    assert state["imgSrc"] == FILLED["image_url"]
    assert state["fallbackHidden"] is True


def test_preview_small_card_broken_screenshot_shows_fallback(tmp_path):
    result = run_preview(tmp_path, [
        {"clickId": "preview-btn"},
        {"evaluate": set_fields(image_url="https://example.com/broken.png"), "as": "filled"},
        input_event(),
        {"dispatchEventId": "preview-image", "eventType": "error"},
        {"evaluate": SMALL_STATE, "as": "state"},
    ])
    state = result["values"]["state"]

    assert state["imgHidden"] is True
    assert state["imgDisplay"] == 'none'
    assert state["fallbackHidden"] is False
    assert state["imgSrc"] == "https://example.com/broken.png"


def test_preview_small_card_fallback_markup_is_accessible():
    source = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")

    assert 'id="preview-image-fallback"' in source
    assert 'role="status"' in source
    assert "No screenshot available" in source


def test_preview_small_card_recovers_after_broken_url_is_replaced(tmp_path):
    result = run_preview(tmp_path, [
        {"clickId": "preview-btn"},
        {"evaluate": set_fields(image_url="https://example.com/broken.png"), "as": "broken"},
        input_event(),
        {"dispatchEventId": "preview-image", "eventType": "error"},
        {"evaluate": SMALL_STATE, "as": "after_error"},
        {"evaluate": set_fields(image_url=FILLED["image_url"]), "as": "fixed"},
        input_event(),
        {"evaluate": SMALL_STATE, "as": "recovered"},
    ])
    values = result["values"]

    assert values["after_error"]["fallbackHidden"] is False
    assert values["recovered"]["imgHidden"] is False
    assert values["recovered"]["imgDisplay"] == ''
    assert values["recovered"]["imgSrc"] == FILLED["image_url"]
    assert values["recovered"]["fallbackHidden"] is True


def test_preview_small_card_shows_fallback_when_a_valid_url_breaks(tmp_path):
    result = run_preview(tmp_path, [
        {"clickId": "preview-btn"},
        {"evaluate": set_fields(image_url=FILLED["image_url"]), "as": "valid"},
        input_event(),
        {"evaluate": SMALL_STATE, "as": "valid_state"},
        {"evaluate": set_fields(image_url="https://example.com/broken.png"), "as": "broken"},
        input_event(),
        {"dispatchEventId": "preview-image", "eventType": "error"},
        {"evaluate": SMALL_STATE, "as": "broken_state"},
    ])
    values = result["values"]

    assert values["valid_state"]["imgHidden"] is False
    assert values["valid_state"]["imgDisplay"] == ''
    assert values["valid_state"]["fallbackHidden"] is True
    assert values["broken_state"]["imgHidden"] is True
    assert values["broken_state"]["imgDisplay"] == 'none'
    assert values["broken_state"]["fallbackHidden"] is False


# ---------------------------------------------------------------------------
# Submission preview: expanded card
# ---------------------------------------------------------------------------


def test_preview_expanded_valid_screenshot_keeps_image_and_link(tmp_path):
    result = run_preview(tmp_path, [
        {"evaluate": set_fields(**FILLED), "as": "filled"},
        {"clickId": "preview-btn"},
        {"clickId": "preview"},
        {"evaluate": FULL_STATE, "as": "state"},
    ])
    state = result["values"]["state"]

    assert state["imgPresent"] is True
    assert state["imgHidden"] is False
    assert state["imgDisplay"] == ''
    assert state["linkPresent"] is True
    assert state["linkHidden"] is False
    assert state["linkHref"] == FILLED["image_url"]
    assert state["fallbackText"] is None


def test_preview_expanded_broken_screenshot_hides_image_and_link(tmp_path):
    result = run_preview(tmp_path, [
        {"evaluate": set_fields(**FILLED), "as": "filled"},
        {"clickId": "preview-btn"},
        {"clickId": "preview"},
        {"dispatchEventId": "preview-full-image", "eventType": "error"},
        {"evaluate": FULL_STATE, "as": "state"},
    ])
    state = result["values"]["state"]

    assert state["imgPresent"] is True
    assert state["imgHidden"] is True
    assert state["imgDisplay"] == "none"
    assert state["linkPresent"] is True
    assert state["linkHidden"] is True
    assert state["fallbackText"] == "No screenshot available"
    assert state["fallbackRole"] == "status"


@pytest.mark.parametrize("bad_url", [
    "javascript:alert(1)",
    "data:image/png;base64,AAAA",
    "http://example.com/insecure.png",
])
def test_preview_never_renders_unsafe_screenshot_links(tmp_path, bad_url):
    result = open_full(tmp_path, {**FILLED, "image_url": bad_url})
    html = result["ids"]["full-preview-content"]

    assert "preview-full-image" not in html
    assert "preview-full-image-link" not in html
    assert bad_url not in html


def test_fallback_styles_do_not_introduce_fixed_widths():
    source = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")

    assert "#full-preview-content .project-screenshot-link" in source
    assert "#project-preview .project-screenshot-fallback" in source
    for selector in (
        "#full-preview-content .project-screenshot-link",
        "#full-preview-content .project-screenshot-fallback",
        "#project-preview .project-screenshot-fallback",
    ):
        rule = source.split(selector, 1)[1].split("}", 1)[0]
        assert "width:" not in rule
        assert "min-width" not in rule
