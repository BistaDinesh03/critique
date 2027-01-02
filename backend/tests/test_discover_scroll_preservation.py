"""Tests for discover feed scroll preservation on navigation."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(
        shutil.which("node") is None,
        reason="node is required for rendering",
    ),
]


def test_discover_html_includes_scroll_preservation_logic():
    html_path = Path(__file__).resolve().parents[2] / 'frontend' / 'discover.html'
    html = html_path.read_text(encoding='utf-8')

    assert 'critique_discover_scroll' in html
    assert 'critique_discover_page' in html
    assert 'critique_discover_return' in html
    assert 'sessionStorage.getItem' in html
    assert 'sessionStorage.setItem' in html
    assert 'sessionStorage.removeItem' in html
    assert 'window.scrollTo' in html


def test_project_detail_breadcrumb_restores_discover_return(tmp_path):
    harness = Path(__file__).resolve().parent / "frontend_render_harness.js"
    detail_page = Path(__file__).resolve().parents[2] / "frontend" / "project_detail.html"
    assert '<a href="/discover" id="breadcrumb-discover">Discover</a>' in detail_page.read_text(encoding="utf-8")

    def run_detail(session=None):
        scenario = {
            "page": detail_page.as_posix(),
            "calls": [{"evaluate": "document.getElementById('breadcrumb-discover').getAttribute('href')", "as": "href"}],
            "sessionStorage": session or {},
            "fetch": {},
            "location": "/project/1",
        }
        f = tmp_path / "scenario.json"
        f.write_text(json.dumps(scenario), encoding="utf-8")
        proc = subprocess.run(["node", str(harness), str(f)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)["values"]["href"]

    assert run_detail() is None
    encoded_url = "/discover?search=landing%20page&page=2&hide_answered=1"
    assert run_detail({"critique_discover_return": encoded_url}) == encoded_url
    assert run_detail({"critique_discover_return": "//evil.example/discover"}) is None
    assert run_detail({"critique_discover_return": "/discover-evil"}) is None
