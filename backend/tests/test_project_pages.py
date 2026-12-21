"""Known HTML routes must distinguish absent projects from valid page shells."""
import uuid
from pathlib import Path

import pytest
from app.database import SessionLocal
from app.main import app
from app.models import Project, User
from fastapi.testclient import TestClient


@pytest.mark.parametrize('suffix', ['', '/results'])
@pytest.mark.parametrize('project_id', ['999999999', 'abc', str(2**100), str(-(2**100))])
def test_missing_or_invalid_project_page_returns_404(suffix, project_id):
    response = TestClient(app).get(f'/project/{project_id}{suffix}')
    assert response.status_code == 404


@pytest.mark.parametrize('path', [
    '/api/projects/{}', '/badge/{}.svg',
    '/api/projects/{}/responses', '/api/projects/{}/results',
])
@pytest.mark.parametrize('project_id', [
    '999999999', str(2**63 - 1), str(-(2**63)),
    str(2**63), str(2**100), str(-(2**63) - 1), str(-(2**100)),
])
def test_missing_or_out_of_range_project_api_and_badge_return_404(path, project_id):
    response = TestClient(app, raise_server_exceptions=False).get(path.format(project_id))
    assert response.status_code == 404
    assert response.json() == {'detail': 'Project not found'}


@pytest.mark.parametrize('suffix,filename', [('', 'project_detail.html'), ('/results', 'project_results.html')])
def test_existing_project_page_preserves_shell_and_cache_headers(suffix, filename):
    with SessionLocal() as db:
        owner = User(username=f'synthetic-page-{uuid.uuid4().hex[:12]}')
        db.add(owner)
        db.flush()
        project = Project(title='Synthetic project', owner_id=owner.id)
        db.add(project)
        db.commit()
        project_id = project.id
    response = TestClient(app).get(f'/project/{project_id}{suffix}')
    assert response.status_code == 200
    assert 'Synthetic project — Critique' in response.text
    assert f'<link rel="canonical" href="http://127.0.0.1:8000/project/{project_id}{suffix}">' in response.text
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.headers['vary'] == 'Cookie'
    assert response.headers['content-type'].startswith('text/html')


def test_project_detail_has_breadcrumb_navigation():
    source = (Path(__file__).resolve().parents[2] / 'frontend' / 'project_detail.html').read_text(encoding='utf-8')
    assert '<nav aria-label="Breadcrumb" class="breadcrumb-nav">' in source
    assert '<ol class="breadcrumbs">' in source
    assert '<a href="/">Home</a>' in source
    assert '<a href="/discover">Discover</a>' in source
    assert 'aria-current="page"' in source
    assert 'id="breadcrumb-current"' in source


def test_two_different_projects_render_distinct_titles_and_descriptions():
    """Different projects have different server-rendered titles containing project names (fixes #312)."""
    with SessionLocal() as db:
        owner = User(username=f'page-title-{uuid.uuid4().hex[:12]}')
        db.add(owner)
        db.flush()
        p1 = Project(title='Alpha Scanner', description='Fast security audits', owner_id=owner.id)
        p2 = Project(title='Beta Monitor', description='Uptime tracking tool', owner_id=owner.id)
        db.add_all([p1, p2])
        db.commit()
        id1, id2 = p1.id, p2.id

    client = TestClient(app)
    r1 = client.get(f'/project/{id1}')
    r2 = client.get(f'/project/{id2}')
    assert '<title>Alpha Scanner — Critique</title>' in r1.text
    assert '<title>Beta Monitor — Critique</title>' in r2.text
    assert 'Fast security audits' in r1.text
    assert 'Uptime tracking tool' in r2.text


def test_my_projects_status_region_is_polite_and_not_hidden():
    """My Projects announces async updates through a visible-to-AT live region."""
    source = (Path(__file__).resolve().parents[2] / 'frontend' / 'my_projects.html').read_text(encoding='utf-8')
    assert '<div id="content" aria-busy="true">' in source
    assert 'id="my-projects-status" class="sr-only" role="status" aria-live="polite"' in source
    assert 'aria-hidden="true"' not in source.split('id="my-projects-status"', 1)[1][:80]
    assert 'Loading projects...' in source
    assert 'Could not load projects.' in source
    assert 'Connection problem.' in source


def test_discover_and_my_projects_have_meta_descriptions():
    """Discover has a public meta description; My Projects and Results declare noindex (fixes #312)."""
    client = TestClient(app)
    discover_resp = client.get('/discover')
    assert '<meta name="description"' in discover_resp.text
    assert 'Discover projects from builders and makers' in discover_resp.text

    my_projects_resp = client.get('/my-projects')
    assert '<meta name="description"' in my_projects_resp.text
    assert '<meta name="robots" content="noindex, nofollow">' in my_projects_resp.text


def test_project_page_escapes_html_and_truncates_length():
    """Project titles and descriptions with HTML characters are escaped and truncated (fixes #312)."""
    with SessionLocal() as db:
        owner = User(username=f'escape-{uuid.uuid4().hex[:12]}')
        db.add(owner)
        db.flush()
        long_title = '<script>alert("xss")</script> ' + 'A' * 100
        long_desc = '<b>bold & dangerous</b> ' + 'D' * 200
        p = Project(title=long_title, description=long_desc, owner_id=owner.id)
        db.add(p)
        db.commit()
        pid = p.id

    client = TestClient(app)
    resp = client.get(f'/project/{pid}')
    assert '<script>alert' not in resp.text
    assert '&lt;script&gt;alert' in resp.text
    assert '<b>bold' not in resp.text
    assert '&lt;b&gt;bold &amp; dangerous&lt;/b&gt;' in resp.text


# --- project detail: parallel loading and inline responses retry -----------

import json
import shutil
import subprocess

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(shutil.which("node") is None, reason="node is required"),
]
_FRONTEND = Path(__file__).resolve().parent.parent.parent / "frontend"
_HARNESS = Path(__file__).resolve().parent / "frontend_render_harness.js"
_DETAIL = {
    "project": {"id": 7, "title": "Ship the thing", "description": "Short", "image_url": None,
                "url": None, "response_count": 1},
    "question": {"id": 1, "text": "Is the pricing clear?", "is_active": True},
    "is_owner": False,
}
_LISTED = [{"clarity": "very_clear", "would_use": "yes", "suggestion": "Looks great"}]


def _run_detail(tmp_path, calls, fetch):
    scenario = {"page": (_FRONTEND / "project_detail.html").as_posix(), "calls": calls,
                "read": {"byId": "content"}, "fetch": fetch, "location": "/project/7"}
    f = tmp_path / "scenario.json"
    f.write_text(json.dumps(scenario), encoding="utf-8")
    proc = subprocess.run(["node", str(_HARNESS), str(f)], capture_output=True, text=True,
                          encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["errors"] == [], result["errors"]
    return result


def _urls(result):
    return [r["url"] for r in result["requests"] if r["method"] == "GET"]


def test_project_detail_renders_form_while_responses_are_pending(tmp_path):
    result = _run_detail(
        tmp_path,
        [{"fn": "loadProject", "args": []}],
        {"/responses": {"pending": True}, "/api/projects/7": {"status": 200, "body": _DETAIL}},
    )
    assert _urls(result) == ["/api/projects/7", "/api/projects/7/responses"]
    html = result["html"]
    assert "Ship the thing" in html and "Is the pricing clear?" in html
    assert 'id="response-form"' in html
    assert "Loading written feedback" in html
    assert "0 responses" not in html


def test_project_detail_failed_responses_show_retry_not_empty(tmp_path):
    for failure in ({"status": 500, "body": {}}, {"networkError": True}):
        result = _run_detail(
            tmp_path,
            [{"fn": "loadProject", "args": []}],
            {"/responses": failure, "/api/projects/7": {"status": 200, "body": _DETAIL}},
        )
        assert 'id="response-form"' in result["html"] and "Ship the thing" in result["html"]
        section = result["ids"]["responses-section"]
        assert "Couldn't load written feedback." in section
        assert '<button type="button" class="btn btn-secondary" id="responses-retry">Retry</button>' in section
        assert "0 responses" not in result["html"] and "response-item" not in section


def test_project_detail_retry_refetches_only_responses_and_keeps_form_input(tmp_path):
    result = _run_detail(
        tmp_path,
        [
            {"fn": "loadProject", "args": []},
            {"checkInput": {"name": "clarity", "value": "confusing"}},
            {"clickId": "responses-retry"},
        ],
        {
            "/responses": [{"status": 500, "body": {}}, {"status": 200, "body": _LISTED}],
            "/api/projects/7": {"status": 200, "body": _DETAIL},
        },
    )
    urls = _urls(result)
    assert urls.count("/api/projects/7") == 1
    assert urls.count("/api/projects/7/responses") == 2
    assert "Looks great" in result["ids"]["responses-section"]
    assert "Couldn't load written feedback." not in result["ids"]["responses-section"]
    assert 'id="response-form"' in result["html"]


def test_project_detail_project_failure_keeps_full_page_retry(tmp_path):
    for project in ({"status": 404, "body": {}}, {"networkError": True}):
        result = _run_detail(
            tmp_path,
            [{"fn": "loadProject", "args": []}],
            {"/responses": {"networkError": True}, "/api/projects/7": project},
        )
        classes = [m["className"] for m in result["createdMeta"]]
        assert "error-state" in classes
        assert any(m["text"] == "Try again" for m in result["createdMeta"])
        assert "responses-retry" not in result["ids"]


def test_project_detail_page_emits_valid_jsonld(monkeypatch):
    import re
    from app.config import settings
    from app.database import SessionLocal
    from app.models import Project, User
    from app.main import app
    from fastapi.testclient import TestClient

    monkeypatch.setattr(settings, "APP_URL", "https://example.test")
    db = SessionLocal()
    try:
        user = User(github_id=777001, username="jsonld_maker")
        db.add(user)
        db.flush()
        project = Project(
            title='Quote " & </script><script>alert(1)</script>\nLine2',
            description="Desc with <tag> & 'quotes'",
            owner_id=user.id,
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        project_id = project.id
    finally:
        db.close()

    client = TestClient(app)
    res = client.get(f"/project/{project_id}")
    assert res.status_code == 200
    scripts = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>',
        res.text,
        flags=re.DOTALL,
    )
    assert len(scripts) == 1
    assert "</script>" not in scripts[0]
    data = json.loads(scripts[0])
    assert data["@context"] == "https://schema.org"
    assert data["@type"] == "CreativeWork"
    assert data["name"] == 'Quote " & </script><script>alert(1)</script>\nLine2'
    assert data["description"] == "Desc with <tag> & 'quotes'"
    assert data["url"] == f"https://example.test/project/{project_id}"
    assert data["isPartOf"]["url"] == "https://example.test/"
    assert "dateCreated" in data
    assert "aggregateRating" not in data

    results_res = client.get(f"/project/{project_id}/results")
    assert results_res.status_code == 200
    assert "application/ld+json" not in results_res.text

    not_found_res = client.get("/project/999999999")
    assert not_found_res.status_code == 404
    assert "application/ld+json" not in not_found_res.text
