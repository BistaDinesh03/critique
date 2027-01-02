"""Pin the contract of the badge SVG endpoint.

The badge is rendered inside other people's READMEs, so a regression in the
status code, the content type, the markup or the cache header would only show
up as a broken image on someone else's page. These tests follow the fixtures
and style of ``test_project_pages.py``.
"""
import uuid

from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import Project, Question, Response, User
from app.routes_badge import format_count


def _build_project(response_count=0, question_active=True):
    """Create a project with one question and ``response_count`` responses.

    Returns ``(project_id, question_id, user_id)`` so the caller can clean up
    exactly the rows this helper inserted.
    """
    unique = uuid.uuid4().hex[:12]
    with SessionLocal() as db:
        owner = User(github_id=int(uuid.uuid4().int % 100000000),
                     username=f"badge-owner-{unique}")
        db.add(owner)
        db.flush()

        project = Project(title=f"Badge project {unique}", owner_id=owner.id)
        db.add(project)
        db.flush()

        question = Question(text="Is this clear?",
                            project_id=project.id,
                            is_active=question_active)
        db.add(question)
        db.flush()

        db.bulk_save_objects([
            Response(clarity="very_clear",
                     would_use="yes",
                     question_id=question.id,
                     user_id=owner.id,
                     ip_hash=f"badge-{uuid.uuid4().hex}")
            for _ in range(response_count)
        ])
        db.commit()
        return project.id, question.id, owner.id


def _delete_project(project_id, question_id, user_id):
    with SessionLocal() as db:
        db.query(Response).filter(Response.question_id == question_id).delete()
        db.query(Question).filter(Question.id == question_id).delete()
        db.query(Project).filter(Project.id == project_id).delete()
        db.query(User).filter(User.id == user_id).delete()
        db.commit()


class _ProjectFixture:
    """Context manager wrapping ``_build_project`` / ``_delete_project``."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.project_id = None

    def __enter__(self):
        self.project_id, self.question_id, self.user_id = _build_project(**self.kwargs)
        return self.project_id

    def __exit__(self, *exc_info):
        _delete_project(self.project_id, self.question_id, self.user_id)
        return False


def badge_for_existing_project(**kwargs):
    return _ProjectFixture(**kwargs)


def get_badge(project_id, headers=None):
    return TestClient(app).get(f"/badge/{project_id}.svg", headers=headers)


def test_existing_project_returns_svg():
    """GET /badge/{id}.svg must be a 200 with an SVG content type."""
    with badge_for_existing_project() as project_id:
        response = get_badge(project_id)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in response.text
    assert response.text.rstrip().endswith("</svg>")


def test_badge_has_accessible_name():
    """The SVG has an accessible name based on the project title and count."""
    with badge_for_existing_project(response_count=1) as project_id:
        response = get_badge(project_id)

    assert response.status_code == 200
    assert '<svg' in response.text
    assert 'role="img"' in response.text
    assert "<title>" in response.text
    assert "</title>" in response.text
    assert "Badge project" in response.text
    assert ": 1 review</title>" in response.text


def test_missing_project_returns_404():
    response = get_badge(999999999)

    assert response.status_code == 404


def test_badge_sends_etag_and_public_cache_header():
    """The SVG is publicly cacheable for a short, bounded freshness window."""
    with badge_for_existing_project() as project_id:
        response = get_badge(project_id)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=30"
    assert response.headers["etag"].startswith('"')
    assert response.headers["etag"].endswith('"')


def test_if_none_match_returns_304_without_a_body():
    with badge_for_existing_project() as project_id:
        original = get_badge(project_id)
        response = get_badge(project_id, headers={"If-None-Match": original.headers["etag"]})

    assert response.status_code == 304
    assert response.content == b""
    assert response.headers["etag"] == original.headers["etag"]
    assert response.headers["cache-control"] == "public, max-age=30"


def test_if_none_match_supports_weak_validators_and_lists():
    with badge_for_existing_project() as project_id:
        original = get_badge(project_id)
        response = get_badge(
            project_id,
            headers={"If-None-Match": f'"older", W/{original.headers["etag"]}'},
        )

    assert response.status_code == 304
    assert response.content == b""


def test_if_none_match_wildcard_returns_304():
    with badge_for_existing_project() as project_id:
        response = get_badge(project_id, headers={"If-None-Match": "*"})

    assert response.status_code == 304
    assert response.content == b""


def test_non_matching_if_none_match_returns_the_svg():
    with badge_for_existing_project() as project_id:
        response = get_badge(project_id, headers={"If-None-Match": '"stale"'})

    assert response.status_code == 200
    assert "<svg" in response.text
    assert response.headers["etag"] != '"stale"'


def test_badge_etag_changes_when_response_count_changes():
    with badge_for_existing_project() as project_id:
        original = get_badge(project_id)

        with SessionLocal() as db:
            project = db.query(Project).filter(Project.id == project_id).first()
            question = db.query(Question).filter(Question.project_id == project_id).first()
            db.add(Response(
                clarity="very_clear",
                would_use="yes",
                question_id=question.id,
                user_id=project.owner_id,
                ip_hash=f"badge-{uuid.uuid4().hex}",
            ))
            db.commit()

        updated = get_badge(project_id)

    assert original.status_code == 200
    assert updated.status_code == 200
    assert original.headers["etag"] != updated.headers["etag"]
    assert ">0</text>" in original.text
    assert ">1</text>" in updated.text


def test_badge_counts_responses_of_the_active_question():
    with badge_for_existing_project(response_count=3) as project_id:
        response = get_badge(project_id)

    assert response.status_code == 200
    assert ">3</text>" in response.text
    assert "reviews</text>" in response.text


def test_single_response_uses_the_singular_label():
    with badge_for_existing_project(response_count=1) as project_id:
        response = get_badge(project_id)

    assert response.status_code == 200
    assert ">1</text>" in response.text
    assert "review</text>" in response.text
    assert "reviews</text>" not in response.text


def test_inactive_question_reports_zero():
    """Only the newest *active* question is counted."""
    with badge_for_existing_project(response_count=2, question_active=False) as project_id:
        response = get_badge(project_id)

    assert response.status_code == 200
    assert ">0</text>" in response.text
    assert "reviews</text>" in response.text


def test_project_without_a_question_reports_zero():
    """A project with no question at all still renders a badge."""
    unique = uuid.uuid4().hex[:12]
    with SessionLocal() as db:
        owner = User(github_id=int(uuid.uuid4().int % 100000000),
                     username=f"badge-noq-{unique}")
        db.add(owner)
        db.flush()
        project = Project(title=f"No question {unique}", owner_id=owner.id)
        db.add(project)
        db.commit()
        project_id, user_id = project.id, owner.id

    try:
        response = get_badge(project_id)
    finally:
        with SessionLocal() as db:
            db.query(Project).filter(Project.id == project_id).delete()
            db.query(User).filter(User.id == user_id).delete()
            db.commit()

    assert response.status_code == 200
    assert ">0</text>" in response.text


def test_format_count_renders_exact_numbers_below_a_thousand():
    assert format_count(0) == "0"
    assert format_count(1) == "1"
    assert format_count(999) == "999"


def test_format_count_shows_one_decimal_in_k_up_to_ten_thousand():
    assert format_count(1000) == "1k"
    assert format_count(1050) == "1.1k"
    assert format_count(1950) == "1.9k"
    assert format_count(5000) == "5k"
    assert format_count(9999) == "10k"


def test_format_count_shows_whole_thousands_up_to_a_million():
    assert format_count(10_000) == "10k"
    assert format_count(12_345) == "12k"
    assert format_count(99_999) == "99k"
    assert format_count(999_999) == "999k"


def test_format_count_shows_millions():
    assert format_count(1_000_000) == "1m"
    assert format_count(1_250_000) == "1.2m"


def test_badge_formats_thousands_in_the_svg():
    with badge_for_existing_project(response_count=1000) as project_id:
        response = get_badge(project_id)

    assert response.status_code == 200
    assert ">1k</text>" in response.text
    assert ">1k+</text>" not in response.text
