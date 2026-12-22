"""Frontend render tests for client-side form submission validation feedback (#859).

Exercises the real inline JavaScript of ``project_detail.html`` and
``my_projects.html`` through the shared Node render harness.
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

PROJECT_DETAIL_DATA = {
    "project": {
        "id": 10,
        "title": "Demo Project",
        "description": "Short demo description.",
        "url": "https://example.com",
        "image_url": None,
        "owner_id": 1,
        "response_count": 0,
    },
    "question": {
        "id": 99,
        "text": "What would make this clearer?",
        "is_active": True,
    },
    "is_owner": False,
    "has_responded": False,
}

MY_PROJECTS_DATA = [
    {
        "id": 2,
        "title": "Notes CLI",
        "description": "Plain-text notes",
        "response_count": 3,
        "unread_count": 2,
        "image_url": None,
    }
]


def _run_harness(tmp_path, page_name, calls, fetch=None, location="/"):
    scenario = {
        "page": (FRONTEND_DIR / page_name).as_posix(),
        "calls": calls,
        "read": {"byId": "content"},
        "fetch": fetch or {},
        "location": location,
    }
    scenario_file = tmp_path / f"scenario_{page_name}.json"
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


def test_project_detail_required_and_error_elements(tmp_path):
    result = _run_harness(
        tmp_path,
        "project_detail.html",
        [
            {"fn": "renderProject", "args": [PROJECT_DETAIL_DATA, []]},
            {
                "evaluate": (
                    "(function() {"
                    "  var form = document.getElementById('response-form');"
                    "  var c1 = document.getElementById('c1');"
                    "  var u1 = document.getElementById('u1');"
                    "  var s = document.getElementById('suggestion');"
                    "  var ce = document.getElementById('clarity-error');"
                    "  var ue = document.getElementById('would-use-error');"
                    "  var se = document.getElementById('suggestion-error');"
                    "  return {"
                    "    formNoValidate: form.hasAttribute('novalidate'),"
                    "    c1Required: c1.hasAttribute('required'),"
                    "    u1Required: u1.hasAttribute('required'),"
                    "    suggestionDescribedBy: s.getAttribute('aria-describedby'),"
                    "    suggestionInvalid: s.getAttribute('aria-invalid'),"
                    "    clarityErrRole: ce.getAttribute('role'),"
                    "    clarityErrLive: ce.getAttribute('aria-live'),"
                    "    clarityErrHidden: ce.hasAttribute('hidden'),"
                    "    wouldUseErrRole: ue.getAttribute('role'),"
                    "    wouldUseErrLive: ue.getAttribute('aria-live'),"
                    "    wouldUseErrHidden: ue.hasAttribute('hidden'),"
                    "    suggestionErrRole: se.getAttribute('role'),"
                    "    suggestionErrLive: se.getAttribute('aria-live'),"
                    "    suggestionErrHidden: se.hasAttribute('hidden')"
                    "  };"
                    "})()"
                ),
                "as": "state",
            },
        ],
        location="/project/10",
    )
    st = result["values"]["state"]
    assert st["formNoValidate"] is True
    assert st["c1Required"] is True
    assert st["u1Required"] is True
    assert st["suggestionDescribedBy"] == "suggestion-privacy-note suggestion-followup-hint"
    assert st["suggestionInvalid"] is None
    assert st["clarityErrRole"] == "alert"
    assert st["clarityErrLive"] == "polite"
    assert st["clarityErrHidden"] is True
    assert st["wouldUseErrRole"] == "alert"
    assert st["wouldUseErrLive"] == "polite"
    assert st["wouldUseErrHidden"] is True
    assert st["suggestionErrRole"] == "alert"
    assert st["suggestionErrLive"] == "polite"
    assert st["suggestionErrHidden"] is True


def test_project_detail_submit_and_change_updates_inline_errors(tmp_path):
    result = _run_harness(
        tmp_path,
        "project_detail.html",
        [
            {"fn": "renderProject", "args": [PROJECT_DETAIL_DATA, []]},
            {"submitId": "response-form"},
            {
                "evaluate": (
                    "(function() {"
                    "  var ce = document.getElementById('clarity-error');"
                    "  var ue = document.getElementById('would-use-error');"
                    "  var cf = document.getElementById('clarity-fieldset');"
                    "  var uf = document.getElementById('would-use-fieldset');"
                    "  var c1 = document.getElementById('c1');"
                    "  var u1 = document.getElementById('u1');"
                    "  return {"
                    "    clarityMsg: ce.textContent,"
                    "    clarityHidden: ce.hasAttribute('hidden'),"
                    "    clarityFsInvalid: cf.getAttribute('aria-invalid'),"
                    "    clarityFsDesc: cf.getAttribute('aria-describedby'),"
                    "    c1Invalid: c1.getAttribute('aria-invalid'),"
                    "    c1Desc: c1.getAttribute('aria-describedby'),"
                    "    wouldUseMsg: ue.textContent,"
                    "    wouldUseHidden: ue.hasAttribute('hidden'),"
                    "    wouldUseFsInvalid: uf.getAttribute('aria-invalid'),"
                    "    wouldUseFsDesc: uf.getAttribute('aria-describedby'),"
                    "    u1Invalid: u1.getAttribute('aria-invalid'),"
                    "    u1Desc: u1.getAttribute('aria-describedby'),"
                    "    summaryMsg: document.getElementById('message').textContent"
                    "  };"
                    "})()"
                ),
                "as": "afterSubmit",
            },
            {"checkInput": {"name": "clarity", "value": "very_clear"}},
            {"fn": "validateClarityField", "args": []},
            {
                "evaluate": (
                    "(function() {"
                    "  return {"
                    "    clarityHidden: document.getElementById('clarity-error').hasAttribute('hidden'),"
                    "    clarityFsInvalid: document.getElementById('clarity-fieldset').getAttribute('aria-invalid'),"
                    "    clarityFsDesc: document.getElementById('clarity-fieldset').getAttribute('aria-describedby'),"
                    "    c1Invalid: document.getElementById('c1').getAttribute('aria-invalid'),"
                    "    wouldUseHidden: document.getElementById('would-use-error').hasAttribute('hidden')"
                    "  };"
                    "})()"
                ),
                "as": "afterClarity",
            },
            {"checkInput": {"name": "would_use", "value": "maybe"}},
            {"fn": "validateWouldUseField", "args": []},
            {
                "evaluate": (
                    "(function() {"
                    "  return {"
                    "    wouldUseHidden: document.getElementById('would-use-error').hasAttribute('hidden'),"
                    "    wouldUseFsInvalid: document.getElementById('would-use-fieldset').getAttribute('aria-invalid'),"
                    "    wouldUseFsDesc: document.getElementById('would-use-fieldset').getAttribute('aria-describedby'),"
                    "    u1Invalid: document.getElementById('u1').getAttribute('aria-invalid')"
                    "  };"
                    "})()"
                ),
                "as": "afterWouldUse",
            },
        ],
        location="/project/10",
    )
    assert not any("/responses" in r["url"] for r in result["requests"])
    sub = result["values"]["afterSubmit"]
    assert sub["clarityHidden"] is False
    assert "clear" in sub["clarityMsg"].lower()
    assert sub["clarityFsInvalid"] == "true"
    assert sub["clarityFsDesc"] == "clarity-error"
    assert sub["c1Invalid"] == "true"
    assert sub["c1Desc"] == "clarity-error"
    assert sub["wouldUseHidden"] is False
    assert "use" in sub["wouldUseMsg"].lower()
    assert sub["wouldUseFsInvalid"] == "true"
    assert sub["wouldUseFsDesc"] == "would-use-error"
    assert sub["u1Invalid"] == "true"
    assert sub["u1Desc"] == "would-use-error"
    assert sub["summaryMsg"] == "Please answer both required questions before submitting."

    ac = result["values"]["afterClarity"]
    assert ac["clarityHidden"] is True
    assert ac["clarityFsInvalid"] is None
    assert ac["clarityFsDesc"] is None
    assert ac["c1Invalid"] is None
    assert ac["wouldUseHidden"] is False

    aw = result["values"]["afterWouldUse"]
    assert aw["wouldUseHidden"] is True
    assert aw["wouldUseFsInvalid"] is None
    assert aw["wouldUseFsDesc"] is None
    assert aw["u1Invalid"] is None


def test_project_detail_blur_and_suggestion_length_validation(tmp_path):
    result = _run_harness(
        tmp_path,
        "project_detail.html",
        [
            {"fn": "renderProject", "args": [PROJECT_DETAIL_DATA, []]},
            {"dispatchEventId": "c1", "eventType": "blur"},
            {
                "evaluate": (
                    "(function() {"
                    "  return {"
                    "    clarityHidden: document.getElementById('clarity-error').hasAttribute('hidden'),"
                    "    c1Invalid: document.getElementById('c1').getAttribute('aria-invalid')"
                    "  };"
                    "})()"
                ),
                "as": "afterBlur",
            },
            {
                "evaluate": "document.getElementById('suggestion').value = 'x'.repeat(2001);",
            },
            {"dispatchEventId": "suggestion", "eventType": "input"},
            {
                "evaluate": (
                    "(function() {"
                    "  var s = document.getElementById('suggestion');"
                    "  return {"
                    "    errHidden: document.getElementById('suggestion-error').hasAttribute('hidden'),"
                    "    errText: document.getElementById('suggestion-error').textContent,"
                    "    invalid: s.getAttribute('aria-invalid'),"
                    "    describedBy: s.getAttribute('aria-describedby')"
                    "  };"
                    "})()"
                ),
                "as": "tooLong",
            },
            {
                "evaluate": "document.getElementById('suggestion').value = 'Looks good overall!';",
            },
            {"dispatchEventId": "suggestion", "eventType": "input"},
            {
                "evaluate": (
                    "(function() {"
                    "  var s = document.getElementById('suggestion');"
                    "  return {"
                    "    errHidden: document.getElementById('suggestion-error').hasAttribute('hidden'),"
                    "    invalid: s.getAttribute('aria-invalid'),"
                    "    describedBy: s.getAttribute('aria-describedby')"
                    "  };"
                    "})()"
                ),
                "as": "fixed",
            },
        ],
        location="/project/10",
    )
    assert result["values"]["afterBlur"] == {"clarityHidden": False, "c1Invalid": "true"}

    too_long = result["values"]["tooLong"]
    assert too_long["errHidden"] is False
    assert "2000" in too_long["errText"]
    assert too_long["invalid"] == "true"
    assert too_long["describedBy"] == "suggestion-privacy-note suggestion-followup-hint suggestion-error"

    fixed = result["values"]["fixed"]
    assert fixed["errHidden"] is True
    assert fixed["invalid"] is None
    assert fixed["describedBy"] == "suggestion-privacy-note suggestion-followup-hint"


def test_my_projects_editors_validate_on_blur_input_and_aria(tmp_path):
    result = _run_harness(
        tmp_path,
        "my_projects.html",
        [
            {"fn": "loadProjects", "args": []},
            {"fn": "openTitleEditor", "args": [2]},
            {
                "evaluate": (
                    "(function() {"
                    "  var input = document.getElementById('title-input-2');"
                    "  var err = document.getElementById('title-error-2');"
                    "  return {"
                    "    required: input.hasAttribute('required'),"
                    "    errRole: err.getAttribute('role'),"
                    "    errLive: err.getAttribute('aria-live'),"
                    "    errHidden: err.hasAttribute('hidden'),"
                    "    invalid: input.getAttribute('aria-invalid')"
                    "  };"
                    "})()"
                ),
                "as": "initialTitle",
            },
            {"evaluate": "document.getElementById('title-input-2').value = '   ';"},
            {"dispatchEventId": "title-input-2", "eventType": "blur"},
            {
                "evaluate": (
                    "(function() {"
                    "  var input = document.getElementById('title-input-2');"
                    "  var err = document.getElementById('title-error-2');"
                    "  return {"
                    "    errHidden: err.hasAttribute('hidden'),"
                    "    errText: err.textContent,"
                    "    invalid: input.getAttribute('aria-invalid'),"
                    "    describedBy: input.getAttribute('aria-describedby')"
                    "  };"
                    "})()"
                ),
                "as": "blankTitleBlur",
            },
            {"evaluate": "document.getElementById('title-input-2').value = 'Notes Pro';"},
            {"dispatchEventId": "title-input-2", "eventType": "input"},
            {
                "evaluate": (
                    "(function() {"
                    "  var input = document.getElementById('title-input-2');"
                    "  var err = document.getElementById('title-error-2');"
                    "  return {"
                    "    errHidden: err.hasAttribute('hidden'),"
                    "    invalid: input.getAttribute('aria-invalid'),"
                    "    describedBy: input.getAttribute('aria-describedby')"
                    "  };"
                    "})()"
                ),
                "as": "fixedTitleInput",
            },
            {"evaluate": "document.getElementById('title-input-2').value = 'a'.repeat(201);"},
            {"dispatchEventId": "title-input-2", "eventType": "input"},
            {
                "evaluate": (
                    "(function() {"
                    "  var input = document.getElementById('title-input-2');"
                    "  var err = document.getElementById('title-error-2');"
                    "  return {"
                    "    errHidden: err.hasAttribute('hidden'),"
                    "    errText: err.textContent,"
                    "    invalid: input.getAttribute('aria-invalid'),"
                    "    describedBy: input.getAttribute('aria-describedby')"
                    "  };"
                    "})()"
                ),
                "as": "longTitleInput",
            },
            {"fn": "openDescriptionEditor", "args": [2]},
            {"evaluate": "document.getElementById('description-input-2').value = 'd'.repeat(5001);"},
            {"dispatchEventId": "description-input-2", "eventType": "input"},
            {
                "evaluate": (
                    "(function() {"
                    "  var input = document.getElementById('description-input-2');"
                    "  var err = document.getElementById('description-error-2');"
                    "  return {"
                    "    errHidden: err.hasAttribute('hidden'),"
                    "    errText: err.textContent,"
                    "    invalid: input.getAttribute('aria-invalid'),"
                    "    describedBy: input.getAttribute('aria-describedby')"
                    "  };"
                    "})()"
                ),
                "as": "descInvalid",
            },
            {"evaluate": "document.getElementById('description-input-2').value = 'Updated description';"},
            {"dispatchEventId": "description-input-2", "eventType": "input"},
            {
                "evaluate": (
                    "(function() {"
                    "  var input = document.getElementById('description-input-2');"
                    "  var err = document.getElementById('description-error-2');"
                    "  return {"
                    "    errHidden: err.hasAttribute('hidden'),"
                    "    invalid: input.getAttribute('aria-invalid'),"
                    "    describedBy: input.getAttribute('aria-describedby')"
                    "  };"
                    "})()"
                ),
                "as": "descValid",
            },
        ],
        fetch={
            "/api/projects/my/list": {
                "status": 200,
                "body": MY_PROJECTS_DATA,
            }
        },
        location="/my-projects",
    )

    assert result["values"]["initialTitle"] == {
        "required": True,
        "errRole": "alert",
        "errLive": "polite",
        "errHidden": True,
        "invalid": None,
    }
    assert result["values"]["blankTitleBlur"] == {
        "errHidden": False,
        "errText": "Enter a project title.",
        "invalid": "true",
        "describedBy": "title-error-2",
    }
    assert result["values"]["fixedTitleInput"] == {
        "errHidden": True,
        "invalid": None,
        "describedBy": None,
    }
    assert result["values"]["longTitleInput"] == {
        "errHidden": False,
        "errText": "Title must be 200 characters or fewer.",
        "invalid": "true",
        "describedBy": "title-error-2",
    }
    assert result["values"]["descInvalid"] == {
        "errHidden": False,
        "errText": "Description must be 5000 characters or fewer.",
        "invalid": "true",
        "describedBy": "description-error-2",
    }
    assert result["values"]["descValid"] == {
        "errHidden": True,
        "invalid": None,
        "describedBy": None,
    }


def test_my_projects_server_422_sets_aria_invalid(tmp_path):
    result = _run_harness(
        tmp_path,
        "my_projects.html",
        [
            {"fn": "loadProjects", "args": []},
            {"fn": "openTitleEditor", "args": [2]},
            {
                "evaluate": (
                    "(function() {"
                    "  var input = document.getElementById('title-input-2');"
                    "  input.value = 'Valid Looking Title';"
                    "  return saveProjectTitle(null, 2);"
                    "})()"
                ),
                "as": "saveResult",
            },
            {
                "evaluate": (
                    "(function() {"
                    "  var input = document.getElementById('title-input-2');"
                    "  var err = document.getElementById('title-error-2');"
                    "  return {"
                    "    errHidden: err.hasAttribute('hidden'),"
                    "    errText: err.textContent,"
                    "    invalid: input.getAttribute('aria-invalid'),"
                    "    describedBy: input.getAttribute('aria-describedby')"
                    "  };"
                    "})()"
                ),
                "as": "afterServerError",
            },
        ],
        fetch={
            "/api/projects/my/list": {"status": 200, "body": MY_PROJECTS_DATA},
            "/api/projects/2": {"status": 422, "body": {"detail": "Invalid title"}},
        },
        location="/my-projects",
    )
    assert result["values"]["afterServerError"] == {
        "errHidden": False,
        "errText": "Enter a title between 1 and 200 characters.",
        "invalid": "true",
        "describedBy": "title-error-2",
    }


def _find_free_port():
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_local_server(port):
    import os
    import sys
    import time
    import urllib.request

    base_url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR),
        env={**os.environ, "GITHUB_CLIENT_ID": os.environ.get("GITHUB_CLIENT_ID", "ci-test-client-id")},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(30):
        try:
            urllib.request.urlopen(base_url + "/health", timeout=2)
            return proc, base_url
        except Exception:
            time.sleep(0.5)
    proc.terminate()
    proc.wait(timeout=5)
    raise RuntimeError("Local uvicorn server failed to become ready")


def test_project_detail_browser_submit_shows_inline_validation_errors():
    """Real-browser test verifying novalidate lets custom validation run on Submit."""
    try:
        from playwright.sync_api import expect, sync_playwright
    except Exception:
        pytest.skip("playwright not installed")

    import re

    port = _find_free_port()
    proc, base_url = _start_local_server(port)
    submitted_posts = []
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception:
                pytest.skip("chromium not available")
            try:
                ctx = browser.new_context()
                page = ctx.new_page()

                def _json(route, body, status=200):
                    route.fulfill(
                        status=status,
                        content_type="application/json",
                        body=json.dumps(body),
                    )

                page.route(
                    re.compile(r".*/project/10(?:\?.*)?$"),
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body=(FRONTEND_DIR / "project_detail.html").read_text(encoding="utf-8"),
                    ),
                )
                page.route(
                    re.compile(r".*/auth/check(?:\?.*)?$"),
                    lambda route: _json(route, {"authenticated": False}),
                )
                page.route(
                    re.compile(r".*/api/projects/10(?:\?.*)?$"),
                    lambda route: _json(route, PROJECT_DETAIL_DATA),
                )

                def _handle_responses(route):
                    if route.request.method == "POST":
                        submitted_posts.append(route.request.url)
                        _json(route, {"detail": "should not submit"}, status=400)
                        return
                    _json(route, [])

                page.route(
                    re.compile(r".*/api/projects/10/responses(?:\?.*)?$"),
                    _handle_responses,
                )

                page.goto(f"{base_url}/project/10")
                form = page.locator("#response-form")
                expect(form).to_be_visible()
                expect(form).to_have_attribute("novalidate", "")
                expect(page.locator("#c1")).to_have_attribute("required", "")
                expect(page.locator("#u1")).to_have_attribute("required", "")

                # Submit with both required radio groups empty.
                page.locator("#submit-btn").click()

                clarity_error = page.locator("#clarity-error")
                would_use_error = page.locator("#would-use-error")
                message = page.locator("#message")

                expect(clarity_error).to_be_visible()
                expect(clarity_error).to_contain_text("clear")
                expect(page.locator("#clarity-fieldset")).to_have_attribute("aria-invalid", "true")
                expect(page.locator("#clarity-fieldset")).to_have_attribute("aria-describedby", "clarity-error")
                expect(page.locator("#c1")).to_have_attribute("aria-invalid", "true")
                expect(page.locator("#c1")).to_have_attribute("aria-describedby", "clarity-error")

                expect(would_use_error).to_be_visible()
                expect(would_use_error).to_contain_text("use")
                expect(page.locator("#would-use-fieldset")).to_have_attribute("aria-invalid", "true")
                expect(page.locator("#would-use-fieldset")).to_have_attribute("aria-describedby", "would-use-error")
                expect(page.locator("#u1")).to_have_attribute("aria-invalid", "true")
                expect(page.locator("#u1")).to_have_attribute("aria-describedby", "would-use-error")

                expect(message).to_be_visible()
                expect(message).to_have_text("Please answer both required questions before submitting.")
                assert submitted_posts == []

                # Select only clarity (partially filled) and click Submit again.
                page.locator("label.radio-card", has=page.locator("#c1")).click()
                page.locator("#submit-btn").click()

                expect(clarity_error).to_be_hidden()
                expect(page.locator("#clarity-fieldset")).not_to_have_attribute("aria-invalid", "true")
                expect(page.locator("#clarity-fieldset")).not_to_have_attribute("aria-describedby", "clarity-error")
                expect(page.locator("#c1")).not_to_have_attribute("aria-invalid", "true")

                expect(would_use_error).to_be_visible()
                expect(page.locator("#would-use-fieldset")).to_have_attribute("aria-invalid", "true")
                expect(page.locator("#would-use-fieldset")).to_have_attribute("aria-describedby", "would-use-error")
                expect(page.locator("#u1")).to_have_attribute("aria-invalid", "true")
                expect(page.locator("#u1")).to_have_attribute("aria-describedby", "would-use-error")

                expect(message).to_be_visible()
                expect(message).to_have_text("Please answer both required questions before submitting.")
                assert submitted_posts == []

                ctx.close()
            finally:
                browser.close()
    finally:
        proc.terminate()
        proc.wait(timeout=5)
