import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.database import SessionLocal
from app.main import app
from app.models import AnalyticsEvent, Project, User
from app import routes_analytics_dashboard as dash

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
HARNESS = Path(__file__).resolve().parent / "frontend_render_harness.js"

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(shutil.which("node") is None, reason="node is required to run the frontend rendering harness"),
]


def run_harness(tmp_path, page, calls, read=None, fetch=None, location="/", extra=None):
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


def analytics_requests(result, name):
    marker = "event_name=" + name
    out = []
    for req in result.get("requests", []):
        url = req.get("url", "")
        i = url.find(marker)
        if i != -1 and (i + len(marker) == len(url) or url[i + len(marker)] == "&"):
            out.append(req)
    return out


def owner_results_data():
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


def public_results_data():
    d = owner_results_data()
    d["is_owner"] = False
    d["responses"] = []
    return d


def test_owner_results_page_view_emitted_independent_of_mark_read(tmp_path):
    # unread_count is 0 so mark-read is not triggered; view event should still fire.
    data = owner_results_data()
    result = run_harness(
        tmp_path,
        "project_results.html",
        [{"fn": "countResponses", "args": [data]}, {"fn": "renderPage", "args": [data]}, {"fn": "trackOwnerResultsPageView", "args": [data]}],
        read={"byId": "content"},
        location="/project/42/results",
    )
    events = analytics_requests(result, "maker_results_page_viewed")
    assert len(events) == 1
    assert "project_id=42" in events[0]["url"]
    # no mark-read call was made
    assert not any("/feedback/mark-read" in r.get("url", "") for r in result.get("requests", []))


def test_public_results_page_does_not_emit_owner_results_view(tmp_path):
    data = public_results_data()
    result = run_harness(
        tmp_path,
        "project_results.html",
        [{"fn": "countResponses", "args": [data]}, {"fn": "renderPage", "args": [data]}, {"fn": "trackOwnerResultsPageView", "args": [data]}],
        read={"byId": "content"},
        location="/project/42/results",
    )
    assert analytics_requests(result, "maker_results_page_viewed") == []


def test_repeated_owner_results_views_counted_consistently(tmp_path):
    data = owner_results_data()
    result = run_harness(
        tmp_path,
        "project_results.html",
        [
            {"fn": "countResponses", "args": [data]}, {"fn": "renderPage", "args": [data]}, {"fn": "trackOwnerResultsPageView", "args": [data]},
            {"fn": "trackOwnerResultsPageView", "args": [data]},
        ],
        read={"byId": "content"},
        location="/project/42/results",
    )
    assert len(analytics_requests(result, "maker_results_page_viewed")) == 2


def test_owner_results_loadResults_flow_emits_single_view_event_without_mark_read(tmp_path):
    # Integration-level: exercise the real loadResults() flow (fetch -> render -> track -> mark-read guard).
    fetch = {"/api/projects/42/results": {"status": 200, "body": owner_results_data()}}
    result = run_harness(
        tmp_path,
        "project_results.html",
        [{"fn": "loadResults", "args": []}],
        read={"byId": "content"},
        fetch=fetch,
        location="/project/42/results",
    )
    events = analytics_requests(result, "maker_results_page_viewed")
    assert len(events) == 1
    assert "project_id=42" in events[0]["url"]
    assert not any("/feedback/mark-read" in r.get("url", "") for r in result.get("requests", []))


def test_owner_my_projects_view_emitted_on_successful_load(tmp_path):
    fetch = {
        "/api/projects/my/list": {
            "status": 200,
            "body": [{"id": 1, "title": "P1", "description": "d", "image_url": None, "response_count": 0, "unread_count": 0}],
        }
    }
    result = run_harness(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}],
        read={"byId": "content"},
        fetch=fetch,
        location="/my-projects",
    )
    assert len(analytics_requests(result, "maker_my_projects_viewed")) == 1


def test_unauth_my_projects_does_not_emit_owner_view(tmp_path):
    fetch = {"/api/projects/my/list": {"status": 401, "body": {"detail": "Not authenticated"}}}
    result = run_harness(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}],
        read={"byId": "content"},
        fetch=fetch,
        location="/my-projects",
    )
    assert analytics_requests(result, "maker_my_projects_viewed") == []


def test_repeated_my_projects_loads_counted_consistently(tmp_path):
    fetch = {
        "/api/projects/my/list": {
            "status": 200,
            "body": [{"id": 1, "title": "P1", "description": "d", "image_url": None, "response_count": 0, "unread_count": 0}],
        }
    }
    result = run_harness(
        tmp_path,
        "my_projects.html",
        [{"fn": "loadProjects", "args": []}, {"fn": "loadProjects", "args": []}],
        read={"byId": "content"},
        fetch=fetch,
        location="/my-projects",
    )
    assert len(analytics_requests(result, "maker_my_projects_viewed")) == 2


def test_dashboard_includes_new_activation_fields_and_keeps_existing():
    app.dependency_overrides.clear()
    with TestClient(app) as client:
        db = SessionLocal()
        try:
            owner = User(username="s2c_owner_dash", email="s2c_owner_dash@example.com")
            db.add(owner)
            db.commit()
            db.refresh(owner)
            owner_id = owner.id
        finally:
            db.close()

        original = dash.OWNER_USERNAMES
        dash.OWNER_USERNAMES = ["s2c_owner_dash"]
        app.dependency_overrides[get_current_user] = lambda: SessionLocal().query(User).filter(User.id == owner_id).first()
        try:
            r = client.get("/api/analytics/dashboard")
            assert r.status_code == 200
            data = r.json()
            totals = data["totals"]
            ratios = data["event_ratios"]
            labels = data["labels"]
            # existing keys still present
            for k in ["project_published", "project_create_attempts", "first_feedback_received", "maker_feedback_viewed", "maker_returned_to_feedback", "share_copy_link"]:
                assert k in totals
            for k in ["project_published_per_project_create_attempt", "first_feedback_received_per_project_published", "maker_feedback_viewed_per_first_feedback_received"]:
                assert k in ratios
            # new keys
            for k in ["maker_results_page_viewed", "maker_my_projects_viewed", "published_projects", "published_projects_with_any_share", "published_projects_with_first_feedback", "avg_seconds_to_first_feedback", "median_seconds_to_first_feedback"]:
                assert k in totals
            for k in ["published_projects_with_any_share_per_project_published", "published_projects_with_first_feedback_per_project_published"]:
                assert k in ratios
            assert "maker_results_page_viewed_per_project_published" not in ratios
            assert "maker_my_projects_viewed_per_project_published" not in ratios
            assert "independent of mark-read" in labels["maker_results_page_viewed"].lower()
            assert "my projects" in labels["maker_my_projects_viewed"].lower()
        finally:
            dash.OWNER_USERNAMES = original
            app.dependency_overrides.clear()
            db = SessionLocal()
            try:
                db.query(AnalyticsEvent).filter(AnalyticsEvent.user_id == owner_id).delete(synchronize_session=False)
                db.query(Project).filter(Project.owner_id == owner_id).delete(synchronize_session=False)
                db.query(User).filter(User.id == owner_id).delete(synchronize_session=False)
                db.commit()
            finally:
                db.close()


def test_dashboard_funnel_and_time_to_first_feedback():
    app.dependency_overrides.clear()
    with TestClient(app) as client:
        db = SessionLocal()
        try:
            owner = User(username="s2c_owner_funnel", email="s2c_owner_funnel@example.com")
            db.add(owner); db.commit(); db.refresh(owner)
            owner_id = owner.id
            p1 = Project(title="P1", description="d", owner_id=owner_id)
            p2 = Project(title="P2", description="d", owner_id=owner_id)
            db.add_all([p1, p2]); db.commit(); db.refresh(p1); db.refresh(p2)
            base = datetime(2026, 1, 1, 12, 0, 0)
            # published project 1 with share and first feedback 2 hours later
            db.add(AnalyticsEvent(event_name="project_published", visitor_id="a"*32, user_id=owner_id, project_id=p1.id, created_at=base))
            db.add(AnalyticsEvent(event_name="share_copy_link", visitor_id="a"*32, user_id=owner_id, project_id=p1.id, created_at=base))
            db.add(AnalyticsEvent(event_name="first_feedback_received", visitor_id="b"*32, user_id=owner_id, project_id=p1.id, created_at=base.replace(hour=14)))
            # published project 2 no share no feedback
            db.add(AnalyticsEvent(event_name="project_published", visitor_id="c"*32, user_id=owner_id, project_id=p2.id, created_at=base))
            db.commit()
            p1_id, p2_id = p1.id, p2.id
        finally:
            db.close()

        original = dash.OWNER_USERNAMES
        dash.OWNER_USERNAMES = ["s2c_owner_funnel"]
        app.dependency_overrides[get_current_user] = lambda: SessionLocal().query(User).filter(User.id == owner_id).first()
        try:
            r = client.get("/api/analytics/dashboard?start=2026-01-01T00:00:00Z&end=2026-01-02T00:00:00Z")
            assert r.status_code == 200
            data = r.json()
            totals = data["totals"]
            ratios = data["event_ratios"]
            assert totals["published_projects"] == 2
            assert totals["published_projects_with_any_share"] == 1
            assert totals["published_projects_with_first_feedback"] == 1
            assert totals["avg_seconds_to_first_feedback"] == 7200.0
            assert totals["median_seconds_to_first_feedback"] == 7200.0
            assert ratios["published_projects_with_any_share_per_project_published"] == "50.0%"
            assert ratios["published_projects_with_first_feedback_per_project_published"] == "50.0%"
        finally:
            dash.OWNER_USERNAMES = original
            app.dependency_overrides.clear()
            db = SessionLocal()
            try:
                db.query(AnalyticsEvent).filter(AnalyticsEvent.user_id == owner_id).delete(synchronize_session=False)
                db.query(Project).filter(Project.owner_id == owner_id).delete(synchronize_session=False)
                db.query(User).filter(User.id == owner_id).delete(synchronize_session=False)
                db.commit()
            finally:
                db.close()
