"""Behavioral tests for Sprint 2B copy-link clipboard reliability (PR #972 follow-up)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
HARNESS = Path(__file__).resolve().parent / "frontend_render_harness.js"
TEST_ORIGIN = "http://testserver"
PROJECT_URL = TEST_ORIGIN + "/project/42"

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(shutil.which("node") is None, reason="node is required to run the frontend rendering harness"),
]


def run(tmp_path, page, calls, read=None, fetch=None, location="/", extra=None):
    scenario = {
        "page": (FRONTEND_DIR / page).as_posix(),
        "calls": calls,
        "read": read or {"byId": "content"},
        "fetch": fetch or {},
        "location": location,
    }
    if extra:
        scenario.update(extra)
    scenario_file = tmp_path / "scenario.json"
    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
    proc = subprocess.run(["node", str(HARNESS), str(scenario_file)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, f"harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["errors"] == [], f"page script errors: {result['errors']}"
    return result


def texts(result):
    vals = []
    for meta in result.get("createdMeta", []):
        t = (meta.get("text") or "").strip()
        if t:
            vals.append(t)
    for v in (result.get("ids") or {}).values():
        if isinstance(v, str) and v.strip():
            vals.append(v.strip())
    return vals


def analytics_events(result, name):
    marker = "event_name=" + name
    out = []
    for req in result.get("requests", []):
        url = req.get("url", "")
        i = url.find(marker)
        if i != -1 and (i + len(marker) == len(url) or url[i + len(marker)] == "&"):
            out.append(req)
    return out


def project_detail_data():
    return {
        "project": {
            "id": 42, "title": "Akiya Scout", "description": "Scans listings", "url": "https://example.com",
            "image_url": None, "owner_id": 1, "response_count": 0, "created_at": "2026-01-01T00:00:00Z",
        },
        "question": {"id": 7, "project_id": 42, "text": "Is it clear?", "is_active": True},
        "is_owner": True,
        "has_responded": False,
    }


def results_data():
    return {
        "project_id": 42,
        "project_title": "Akiya Scout",
        "question_text": "Is it clear?",
        "stats": {"clarity": {"very_clear": 0, "mostly_clear": 0, "confusing": 0}, "would_use": {"yes": 0, "maybe": 0, "no": 0}, "total": 0},
        "responses": [],
        "is_owner": True,
        "discover_impressions": 0,
        "views_count": 0,
        "unread_count": 0,
    }


def render_detail(tmp_path, extra_calls=None, extra=None):
    calls = [{"fn": "renderProject", "args": [project_detail_data(), []]}]
    if extra_calls:
        calls.extend(extra_calls)
    return run(tmp_path, "project_detail.html", calls, location="/project/42", extra=extra)


def render_results_page(tmp_path, extra_calls=None, extra=None):
    data = results_data()
    calls = [{"fn": "countResponses", "args": [data]}, {"fn": "renderPage", "args": [data]}]
    if extra_calls:
        calls.extend(extra_calls)
    return run(tmp_path, "project_results.html", calls, read={"byId": "content"}, location="/project/42/results", extra=extra)


WAIT = {"evaluate": "new Promise(function(r){ setTimeout(r, 0); })", "as": "wait"}


def test_project_detail_copy_succeeds_via_clipboard_api(tmp_path):
    result = render_detail(tmp_path, extra_calls=[{"clickId": "owner-copy-link"}, WAIT])
    assert result["clipboard"] == [PROJECT_URL]
    assert {"message": "Link copied", "type": "success"} in result["toasts"]
    assert not any("Could not copy" in (t.get("message") or "") for t in result["toasts"])
    events = analytics_events(result, "share_copy_link")
    assert len(events) == 1
    assert "project_id=42" in events[0]["url"]


def test_results_copy_succeeds_via_clipboard_api(tmp_path):
    result = render_results_page(tmp_path, extra_calls=[{"clickId": "owner-results-copy-link"}, WAIT])
    assert result["clipboard"] == [PROJECT_URL]
    assert {"message": "Link copied", "type": "success"} in result["toasts"]
    assert not any("Could not copy" in (t.get("message") or "") for t in result["toasts"])
    events = analytics_events(result, "share_copy_link")
    assert len(events) == 1
    assert "project_id=42" in events[0]["url"]


def test_project_detail_clipboard_unavailable_fallback_succeeds(tmp_path):
    actions = [
        {"evaluate": "document.execCommand = function(cmd){ if(cmd==='copy'){ window.__copied=true; return true; } return false; }; window.getSelection = function(){ return {rangeCount:0, removeAllRanges:function(){}, addRange:function(){}}; }; 'ok'", "as": "stub"},
        {"clickId": "owner-copy-link"},
        WAIT,
        {"evaluate": "window.__copied === true", "as": "copied"},
    ]
    result = render_detail(tmp_path, extra_calls=actions, extra={"clipboard": False})
    assert result["values"].get("copied") is True
    assert {"message": "Link copied", "type": "success"} in result["toasts"]
    assert not any("Could not copy" in (t.get("message") or "") for t in result["toasts"])
    assert len(analytics_events(result, "share_copy_link")) == 1


def test_results_clipboard_unavailable_fallback_succeeds(tmp_path):
    actions = [
        {"evaluate": "document.execCommand = function(cmd){ if(cmd==='copy'){ window.__copied=true; return true; } return false; }; window.getSelection = function(){ return {rangeCount:0, removeAllRanges:function(){}, addRange:function(){}}; }; 'ok'", "as": "stub"},
        {"clickId": "owner-results-copy-link"},
        WAIT,
        {"evaluate": "window.__copied === true", "as": "copied"},
    ]
    result = render_results_page(tmp_path, extra_calls=actions, extra={"clipboard": False})
    assert result["values"].get("copied") is True
    assert {"message": "Link copied", "type": "success"} in result["toasts"]
    assert not any("Could not copy" in (t.get("message") or "") for t in result["toasts"])
    assert len(analytics_events(result, "share_copy_link")) == 1


def test_project_detail_clipboard_and_fallback_both_fail(tmp_path):
    actions = [
        {"evaluate": "document.execCommand = function(){ return false; }; window.getSelection = function(){ return {rangeCount:0, removeAllRanges:function(){}, addRange:function(){}}; }; 'ok'", "as": "stub"},
        {"clickId": "owner-copy-link"},
        WAIT,
    ]
    result = render_detail(tmp_path, extra_calls=actions, extra={"clipboard": False})
    assert not any("Link copied" in (t.get("message") or "") for t in result["toasts"])
    assert {"message": "Could not copy. Try again.", "type": "error"} in result["toasts"]
    assert len(analytics_events(result, "share_copy_link")) == 0


def test_results_clipboard_and_fallback_both_fail(tmp_path):
    actions = [
        {"evaluate": "document.execCommand = function(){ return false; }; window.getSelection = function(){ return {rangeCount:0, removeAllRanges:function(){}, addRange:function(){}}; }; 'ok'", "as": "stub"},
        {"clickId": "owner-results-copy-link"},
        WAIT,
    ]
    result = render_results_page(tmp_path, extra_calls=actions, extra={"clipboard": False})
    assert not any("Link copied" in (t.get("message") or "") for t in result["toasts"])
    assert {"message": "Could not copy. Try again.", "type": "error"} in result["toasts"]
    assert len(analytics_events(result, "share_copy_link")) == 0


def test_project_detail_clipboard_rejects_then_fallback_succeeds(tmp_path):
    actions = [
        {"evaluate": "document.execCommand = function(cmd){ if(cmd==='copy'){ window.__copied=true; return true; } return false; }; window.getSelection = function(){ return {rangeCount:0, removeAllRanges:function(){}, addRange:function(){}}; }; 'ok'", "as": "stub"},
        {"clickId": "owner-copy-link"},
        WAIT,
        {"evaluate": "window.__copied === true", "as": "copied"},
    ]
    result = render_detail(tmp_path, extra_calls=actions, extra={"clipboardReject": True})
    assert result["values"].get("copied") is True
    assert {"message": "Link copied", "type": "success"} in result["toasts"]
    assert not any("Could not copy" in (t.get("message") or "") for t in result["toasts"])
    assert len(analytics_events(result, "share_copy_link")) == 1


def test_results_clipboard_rejects_then_fallback_succeeds(tmp_path):
    actions = [
        {"evaluate": "document.execCommand = function(cmd){ if(cmd==='copy'){ window.__copied=true; return true; } return false; }; window.getSelection = function(){ return {rangeCount:0, removeAllRanges:function(){}, addRange:function(){}}; }; 'ok'", "as": "stub"},
        {"clickId": "owner-results-copy-link"},
        WAIT,
        {"evaluate": "window.__copied === true", "as": "copied"},
    ]
    result = render_results_page(tmp_path, extra_calls=actions, extra={"clipboardReject": True})
    assert result["values"].get("copied") is True
    assert {"message": "Link copied", "type": "success"} in result["toasts"]
    assert not any("Could not copy" in (t.get("message") or "") for t in result["toasts"])
    assert len(analytics_events(result, "share_copy_link")) == 1
