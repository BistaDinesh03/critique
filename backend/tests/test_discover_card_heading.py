"""Discover project-card titles must use an h2 after the page h1 (Issue #871)."""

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


def test_project_card_title_is_h2_not_h3(tmp_path):
    """showProjects() renders card titles as h2, so the outline flows h1 -> h2."""
    scenario = {
        "page": (FRONTEND_DIR / "discover.html").as_posix(),
        "calls": [{
            "fn": "showProjects",
            "args": [[{
                "id": 7,
                "title": "Heading level project",
                "description": "A project used to check heading levels.",
                "question_text": "Is the outline correct?",
                "response_count": 1,
                "image_url": "",
            }]],
        }],
        "read": {"byId": "project-list"},
        "fetch": {},
        "location": "/discover",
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

    html = result.get("html", "") or " ".join(result.get("created", []))
    assert '<h2 class="project-title"><a href="/project/7">Heading level project</a></h2>' in html
    assert '<h3 class="project-title">' not in html
    # Visual styling is carried by the class, not the heading level.
    source = (FRONTEND_DIR / "discover.html").read_text(encoding="utf-8")
    assert ".project-title {\n            font-size: var(--text-xl);" in source
