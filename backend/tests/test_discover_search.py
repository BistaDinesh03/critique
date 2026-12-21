"""Backend tests for Discover keyword search (#277, #1054)."""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth import get_current_user, get_current_user_optional
from app.database import SessionLocal, init_db
from app.main import app
from app.models import Project, ProjectView, Question, Response, User
from app.ranking import calculate_project_score
from app.routes_projects import _MAX_SEARCH_TOKENS, _search_tokens

client = TestClient(app)


def _cleanup(db, user_ids, project_ids, question_ids):
    if question_ids:
        db.query(Question).filter(Question.id.in_(question_ids)).delete(synchronize_session=False)
    if project_ids:
        db.query(Project).filter(Project.id.in_(project_ids)).delete(synchronize_session=False)
    if user_ids:
        db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    db.commit()


@pytest.fixture
def search_seed():
    init_db()
    db = SessionLocal()
    user_ids = []
    project_ids = []
    question_ids = []

    def make_user():
        u = User(username=f"searcher_{uuid.uuid4().hex[:8]}")
        db.add(u)
        db.commit()
        user_ids.append(u.id)
        return u

    def make_project(owner, title, description, question_text):
        p = Project(title=title, description=description, url="https://example.com", owner_id=owner.id)
        db.add(p)
        db.commit()
        project_ids.append(p.id)
        q = Question(text=question_text, project_id=p.id, is_active=True)
        db.add(q)
        db.commit()
        question_ids.append(q.id)
        return p

    owner = make_user()
    make_project(owner, "Weather Forecast App", "A tiny forecast tool", "Is the forecast clear?")
    make_project(owner, "Notes CLI", "Plain-text note manager", "Does the CLI feel intuitive?")
    make_project(owner, "Budget Tracker", "Track monthly expenses", "Is the chart readable?")
    make_project(owner, "Underscore_Project", "Has an underscore", "Question with underscore")
    make_project(owner, "Backslash\\Project", "Has a backslash", "Question with backslash")

    try:
        yield db
    finally:
        _cleanup(db, user_ids, project_ids, question_ids)
        db.close()


def _titles(resp):
    return [item["title"] for item in resp.json()["items"]]


def test_search_matches_title(search_seed):
    r = client.get("/api/projects/?search=weather")
    assert r.status_code == 200
    assert "Weather Forecast App" in _titles(r)
    assert "Notes CLI" not in _titles(r)


def test_search_matches_description(search_seed):
    r = client.get("/api/projects/?search=expenses")
    assert r.status_code == 200
    assert "Budget Tracker" in _titles(r)


def test_search_matches_question(search_seed):
    r = client.get("/api/projects/?search=intuitive")
    assert r.status_code == 200
    assert "Notes CLI" in _titles(r)


def test_search_is_case_insensitive(search_seed):
    r = client.get("/api/projects/?search=WEATHER")
    assert r.status_code == 200
    assert "Weather Forecast App" in _titles(r)


def test_search_no_results(search_seed):
    r = client.get("/api/projects/?search=zzzznotfound")
    assert r.status_code == 200
    assert r.json()["items"] == []
    assert r.json()["total"] == 0


def test_search_empty_query_behaves_like_unfiltered(search_seed):
    r = client.get("/api/projects/?search=")
    assert r.status_code == 200
    assert r.json()["total"] == 5


def test_search_whitespace_only_behaves_like_unfiltered(search_seed):
    r = client.get("/api/projects/?search=%20%20")
    assert r.status_code == 200
    assert r.json()["total"] == 5


def test_search_pagination(search_seed):
    r = client.get("/api/projects/?search=Project&page_size=1&page=1")
    assert r.status_code == 200
    assert r.json()["page_size"] == 1
    # Two titles contain "Project"; pagination should split them.
    assert len(r.json()["items"]) == 1
    r2 = client.get("/api/projects/?search=Project&page_size=1&page=2")
    assert r2.status_code == 200
    assert len(r2.json()["items"]) == 1


def test_search_wildcard_is_literal(search_seed):
    # A search for "%" should not match everything.
    r = client.get("/api/projects/?search=%25")
    assert r.status_code == 200
    assert r.json()["total"] == 0


def test_search_underscore_is_literal(search_seed):
    # "_" must not act as a single-character wildcard.
    r = client.get("/api/projects/?search=_")
    assert r.status_code == 200
    assert "Underscore_Project" in _titles(r)
    # A title without an underscore must not be matched by the wildcard.
    assert "Weather Forecast App" not in _titles(r)


def test_search_backslash_is_literal(search_seed):
    # A backslash must be matched literally, not as an escape that breaks parsing.
    r = client.get("/api/projects/?search=%5C")
    assert r.status_code == 200
    assert "Backslash\\Project" in _titles(r)


def test_search_max_length_rejected():
    long_q = "a" * 101
    r = client.get(f"/api/projects/?search={long_q}")
    assert r.status_code == 422


@pytest.fixture
def search_workspace():
    """Isolated users/projects/questions/views/responses for #1054 tests."""
    init_db()
    db = SessionLocal()
    suffix = uuid.uuid4().hex[:8]
    user_ids = []
    project_ids = []
    question_ids = []
    response_ids = []
    view_ids = []

    def make_user(prefix="ws"):
        user = User(username=f"{prefix}_{suffix}_{len(user_ids)}")
        db.add(user)
        db.commit()
        db.refresh(user)
        user_ids.append(user.id)
        return user

    def make_project(owner, title, description="Workspace project", question_text="Is this clear?",
                     created_at=None, question_created_at=None):
        project_kwargs = dict(
            title=title,
            description=description,
            url="https://example.com",
            owner_id=owner.id,
            feedback_count=0,
            discover_impressions=0,
        )
        if created_at is not None:
            project_kwargs["created_at"] = created_at
        project = Project(**project_kwargs)
        db.add(project)
        db.commit()
        db.refresh(project)
        project_ids.append(project.id)
        question = add_question(
            project, question_text, is_active=True, created_at=question_created_at
        )
        return project, question

    def add_question(project, text, is_active=True, created_at=None):
        question_kwargs = dict(text=text, project_id=project.id, is_active=is_active)
        if created_at is not None:
            question_kwargs["created_at"] = created_at
        question = Question(**question_kwargs)
        db.add(question)
        db.commit()
        db.refresh(question)
        question_ids.append(question.id)
        return question

    def add_view(user, project):
        view = ProjectView(user_id=user.id, project_id=project.id)
        db.add(view)
        db.commit()
        db.refresh(view)
        view_ids.append(view.id)
        return view

    def add_response(question, user=None):
        response = Response(
            clarity="very_clear",
            would_use="yes",
            suggestion=None,
            question_id=question.id,
            user_id=user.id if user else None,
            ip_hash=uuid.uuid4().hex.ljust(64, "0")[:64],
        )
        db.add(response)
        db.commit()
        db.refresh(response)
        response_ids.append(response.id)
        return response

    try:
        yield {
            "db": db,
            "make_user": make_user,
            "make_project": make_project,
            "add_question": add_question,
            "add_view": add_view,
            "add_response": add_response,
        }
    finally:
        if response_ids:
            db.query(Response).filter(Response.id.in_(response_ids)).delete(synchronize_session=False)
        if view_ids:
            db.query(ProjectView).filter(ProjectView.id.in_(view_ids)).delete(synchronize_session=False)
        if question_ids:
            db.query(Question).filter(Question.id.in_(question_ids)).delete(synchronize_session=False)
        if project_ids:
            db.query(ProjectView).filter(ProjectView.project_id.in_(project_ids)).delete(
                synchronize_session=False
            )
            db.query(Project).filter(Project.id.in_(project_ids)).delete(synchronize_session=False)
        if user_ids:
            db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        db.commit()
        db.close()


def _get_as(user, path, params=None):
    app.dependency_overrides[get_current_user_optional] = lambda: user
    try:
        return client.get(path, params=params)
    finally:
        app.dependency_overrides.pop(get_current_user_optional, None)


def _tokens():
    unique = uuid.uuid4().hex[:8]
    return f"orbit{unique}", f"canvas{unique}"


def test_multi_word_search_matches_across_fields_in_any_order(search_workspace):
    first, second = _tokens()
    owner = search_workspace["make_user"]()
    target, _ = search_workspace["make_project"](
        owner,
        f"{first} Forecast",
        f"A mobile {second} for builders",
        "Would you use this?",
    )
    only_first, _ = search_workspace["make_project"](
        owner, f"{first} Only", "No second keyword here", "Is it clear?"
    )
    only_second, _ = search_workspace["make_project"](
        owner, f"{second} Only", "No first keyword here", "Is it clear?"
    )

    for query in (
        f"{first} {second}",
        f"{second} {first}",
        f"  {first.upper()}\t\n {second.lower()}   ",
    ):
        response = client.get("/api/projects/", params={"search": query, "page_size": 50})
        assert response.status_code == 200
        ids = {item["id"] for item in response.json()["items"]}
        assert target.id in ids
        assert only_first.id not in ids
        assert only_second.id not in ids
        assert response.json()["total"] == 1


def test_multi_word_search_requires_every_token(search_workspace):
    first, second = _tokens()
    owner = search_workspace["make_user"]()
    target, _ = search_workspace["make_project"](
        owner, f"{first} Planner", f"Uses {second} daily", "Is this useful?"
    )

    partial = client.get("/api/projects/", params={"search": first, "page_size": 50})
    assert partial.status_code == 200
    assert target.id in {item["id"] for item in partial.json()["items"]}

    missing = client.get(
        "/api/projects/",
        params={"search": f"{first} definitelymissingtoken", "page_size": 50},
    )
    assert missing.status_code == 200
    assert missing.json()["items"] == []
    assert missing.json()["total"] == 0


def test_search_matches_tokens_spread_across_multiple_fields(search_workspace):
    first, second = _tokens()
    owner = search_workspace["make_user"]()
    target, _ = search_workspace["make_project"](
        owner,
        f"{first} workspace",
        f"Description mentions {second}",
        f"Should {first} and {second} work together?",
    )
    split_across_title_and_question, _ = search_workspace["make_project"](
        owner,
        f"{first} only in title",
        "Nothing matching in the description",
        f"Do you understand {second}?",
    )

    response = client.get(
        "/api/projects/", params={"search": f"{first} {second}", "page_size": 50}
    )
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()["items"]}
    assert target.id in ids
    assert split_across_title_and_question.id in ids
    assert response.json()["total"] == 2


def test_search_relevance_orders_phrase_title_question_description(search_workspace):
    first, second = _tokens()
    old = datetime.now(timezone.utc) - timedelta(days=30)
    phrase_title, _ = search_workspace["make_project"](
        search_workspace["make_user"]("phrase_title"),
        f"{first} {second} Planner",
        "Minimal listing",
        "Would this help you decide?",
        created_at=old,
    )
    phrase_description, phrase_q = search_workspace["make_project"](
        search_workspace["make_user"]("phrase_description"),
        "Unrelated project name",
        f"Exact {first} {second} phrase appears here",
        "Is this clear enough to use?",
        created_at=old,
    )
    for _ in range(4):
        search_workspace["add_response"](phrase_q)
    title_match, _ = search_workspace["make_project"](
        search_workspace["make_user"]("title"),
        f"{first} Planner",
        f"Uses {second} in the background",
        "Is it clear?",
    )
    question_match, _ = search_workspace["make_project"](
        search_workspace["make_user"]("question"),
        "Neutral workspace",
        f"Uses {first} quietly",
        f"Would {second} help you decide?",
    )
    description_only, _ = search_workspace["make_project"](
        search_workspace["make_user"]("description"),
        "Unrelated tool",
        f"{first} and {second} both appear here",
        "Does this make sense?",
    )

    response = client.get(
        "/api/projects/", params={"search": f"{first} {second}", "page_size": 50}
    )
    assert response.status_code == 200
    ids = [item["id"] for item in response.json()["items"]]
    assert set(ids[:2]) == {phrase_title.id, phrase_description.id}
    assert ids[2:] == [title_match.id, question_match.id, description_only.id]


def test_search_phrase_in_question_ranks_with_phrase_matches(search_workspace):
    first, second = _tokens()
    phrase_question, _ = search_workspace["make_project"](
        search_workspace["make_user"]("phrase_question"),
        "Neutral title",
        f"Uses {second} and {first} separately",
        f"Does {first} {second} make sense here?",
    )
    title_match, _ = search_workspace["make_project"](
        search_workspace["make_user"]("title_only"),
        f"{first} planner",
        f"Mentions {second} later",
        "Is the workflow clear?",
    )

    response = client.get(
        "/api/projects/", params={"search": f"{first} {second}", "page_size": 50}
    )
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [
        phrase_question.id,
        title_match.id,
    ]


def test_search_ranking_is_deterministic_with_score_and_id_tiebreakers(search_workspace):
    first, second = _tokens()
    created = datetime.now(timezone.utc) - timedelta(days=30)
    question_text = "Is the workflow clear and useful to you?"
    seeded = []
    for index in range(12):
        owner = search_workspace["make_user"](f"stable{index}")
        project, _ = search_workspace["make_project"](
            owner,
            f"{first} {second} project {index}",
            "Stable ranking description",
            question_text,
            created_at=created,
        )
        seeded.append(project)

    expected = sorted(
        (
            (-calculate_project_score(project, question_text, None, set()), project.id)
            for project in seeded
        ),
    )
    expected_ids = [project_id for _, project_id in expected]
    # The seeded set is large enough to guarantee at least one equal-score tie.
    assert len({score for score, _ in expected}) < len(expected)

    first_response = client.get(
        "/api/projects/", params={"search": f"{first} {second}", "page_size": 50}
    )
    second_response = client.get(
        "/api/projects/", params={"search": f"{first} {second}", "page_size": 50}
    )
    assert first_response.status_code == 200
    assert second_response.status_code == 200
    assert [item["id"] for item in first_response.json()["items"]] == expected_ids
    assert [item["id"] for item in second_response.json()["items"]] == expected_ids


def test_search_pagination_and_owner_diversity_are_consistent(search_workspace):
    first, second = _tokens()
    repeat_owner = search_workspace["make_user"]("repeat")
    repeated = []
    for index in range(3):
        project, _ = search_workspace["make_project"](
            repeat_owner, f"{first} {second} repeated {index}", "Repeated owner project", "Is it clear?"
        )
        repeated.append(project)
    for index in range(6):
        owner = search_workspace["make_user"](f"unique{index}")
        search_workspace["make_project"](
            owner, f"{first} {second} unique {index}", "Unique owner project", "Is it clear?"
        )

    full = client.get(
        "/api/projects/", params={"search": f"{first} {second}", "page_size": 50}
    )
    assert full.status_code == 200
    full_body = full.json()
    full_ids = [item["id"] for item in full_body["items"]]
    assert full_body["total"] == 9
    assert len(full_ids) == 9
    first_six_owners = [item["owner_id"] for item in full_body["items"][:6]]
    assert len(first_six_owners) == len(set(first_six_owners)) == 6
    repeated_positions = [index for index, item in enumerate(full_body["items"]) if item["id"] in {p.id for p in repeated}]
    assert len(repeated_positions) == 3
    assert sum(position < 6 for position in repeated_positions) == 1

    collected = []
    page = 1
    while True:
        response = client.get(
            "/api/projects/",
            params={"search": f"{first} {second}", "page": page, "page_size": 4},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 9
        assert body["total_pages"] == 3
        assert body["page"] == page
        collected.extend(item["id"] for item in body["items"])
        if page >= body["total_pages"]:
            break
        page += 1
    assert collected == full_ids
    assert len(set(collected)) == 9


def test_search_relevance_applies_before_owner_diversity(search_workspace):
    first, second = _tokens()
    repeat_owner = search_workspace["make_user"]("mixed_repeat")
    # Relevance tiers are deliberately mixed across owners so the first-six
    # diversity pass must operate on relevance-sorted candidates, not raw ids.
    phrase_match, _ = search_workspace["make_project"](
        repeat_owner,
        f"{first} {second} flagship",
        "Neutral description",
        "Is the workflow clear?",
    )
    description_only_same_owner, _ = search_workspace["make_project"](
        repeat_owner,
        "Neutral title",
        f"Only this description contains {first} and {second}",
        "Is the workflow clear?",
    )
    title_match, _ = search_workspace["make_project"](
        search_workspace["make_user"]("mixed_title"),
        f"{first} planner",
        f"Background mentions {second}",
        "Is the workflow clear?",
    )
    question_matches = []
    for index in range(4):
        question_project, _ = search_workspace["make_project"](
            search_workspace["make_user"](f"mixed_question{index}"),
            f"Neutral title {index}",
            f"Background mentions {second}",
            f"Would {first} help you decide?",
        )
        question_matches.append(question_project)

    response = client.get(
        "/api/projects/", params={"search": f"{first} {second}", "page_size": 50}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 7
    items = body["items"]
    # Tier 0 phrase match leads, then tier 1 title match, then tier 2 question
    # matches fill the rest of the six owner-diverse slots.
    assert items[0]["id"] == phrase_match.id
    assert items[1]["id"] == title_match.id
    assert {item["id"] for item in items[2:6]} == {p.id for p in question_matches}
    first_six_owners = [item["owner_id"] for item in items[:6]]
    assert len(first_six_owners) == len(set(first_six_owners)) == 6
    # The repeated owner's low-relevance description match is pushed after the
    # first six (relevance supplies the pre-diversity ordering).
    assert items[6]["id"] == description_only_same_owner.id


def test_search_respects_eligibility_and_hide_answered(search_workspace):
    first, second = _tokens()
    viewer = search_workspace["make_user"]("viewer")
    owner = search_workspace["make_user"]("owner")
    own, _ = search_workspace["make_project"](
        viewer, f"{first} {second} own", "Viewer owned project", "Is it clear?"
    )
    recent, _ = search_workspace["make_project"](
        owner, f"{first} {second} recent", "Recently viewed project", "Is it clear?"
    )
    search_workspace["add_view"](viewer, recent)
    answered, answered_q = search_workspace["make_project"](
        owner, f"{first} {second} answered", "Answered project", "Is it clear?"
    )
    search_workspace["add_response"](answered_q, viewer)
    eligible, _ = search_workspace["make_project"](
        owner, f"{first} {second} eligible", "Eligible project", "Is it clear?"
    )

    default_response = _get_as(
        viewer, "/api/projects/", {"search": f"{first} {second}", "page_size": 50}
    )
    assert default_response.status_code == 200
    default_items = {item["id"]: item for item in default_response.json()["items"]}
    assert own.id not in default_items
    assert recent.id not in default_items
    assert set(default_items) == {answered.id, eligible.id}
    assert default_items[answered.id]["has_responded"] is True
    assert default_items[eligible.id]["has_responded"] is False
    assert default_response.json()["total"] == 2

    filtered_response = _get_as(
        viewer,
        "/api/projects/",
        {
            "search": f"{first} {second}",
            "hide_answered": "true",
            "page_size": 50,
        },
    )
    assert filtered_response.status_code == 200
    filtered_items = {item["id"]: item for item in filtered_response.json()["items"]}
    assert set(filtered_items) == {eligible.id}
    assert filtered_items[eligible.id]["has_responded"] is False
    assert filtered_response.json()["total"] == 1


def test_search_uses_only_latest_active_question(search_workspace):
    suffix = uuid.uuid4().hex[:6]
    retired = f"retired{suffix}"
    old_active = f"oldactive{suffix}"
    new_active = f"newactive{suffix}"

    # Inactive questions never participate in search, even when newer.
    inactive_project, _ = search_workspace["make_project"](
        search_workspace["make_user"]("inactive_owner"),
        "Neutral current project",
        "Neutral description",
        "Is the current flow clear?",
        question_created_at=datetime(2020, 1, 1),
    )
    search_workspace["add_question"](
        inactive_project,
        f"Retired {retired} question?",
        is_active=False,
        created_at=datetime(2022, 1, 1),
    )
    retired_response = client.get(
        "/api/projects/", params={"search": retired, "page_size": 50}
    )
    assert retired_response.status_code == 200
    assert retired_response.json()["items"] == []
    assert retired_response.json()["total"] == 0

    # Only the newest active question is searchable; superseded active
    # questions remain part of history and must not match or rank.
    superseded_project, _ = search_workspace["make_project"](
        search_workspace["make_user"]("superseded_owner"),
        "Neutral updated project",
        "Neutral description",
        f"Does {old_active} still make sense?",
        question_created_at=datetime(2020, 1, 1),
    )
    newest_text = f"Does {new_active} make sense now?"
    search_workspace["add_question"](
        superseded_project,
        newest_text,
        is_active=True,
        created_at=datetime(2021, 1, 1),
    )

    old_response = client.get(
        "/api/projects/", params={"search": old_active, "page_size": 50}
    )
    assert old_response.status_code == 200
    assert old_response.json()["items"] == []
    assert old_response.json()["total"] == 0

    new_response = client.get(
        "/api/projects/", params={"search": new_active, "page_size": 50}
    )
    assert new_response.status_code == 200
    assert new_response.json()["total"] == 1
    assert new_response.json()["items"][0]["id"] == superseded_project.id
    assert new_response.json()["items"][0]["question_text"] == newest_text


def test_search_escapes_wildcards_per_token_and_handles_malformed_input(search_workspace):
    first, second = _tokens()
    owner = search_workspace["make_user"]()
    literal, _ = search_workspace["make_project"](
        owner,
        f"{first} alpha_beta 100%",
        f"Contains a backslash \\ and {second}",
        "Is this clear?",
    )
    plain, _ = search_workspace["make_project"](
        owner,
        f"{first} alphaXbeta 100 percent",
        f"Contains a forward slash / and {second}",
        "Is this clear?",
    )

    for query in (
        f"{first} alpha_beta",
        f"{first} %",
        f"{first} \\",
    ):
        response = client.get("/api/projects/", params={"search": query, "page_size": 50})
        assert response.status_code == 200
        ids = {item["id"] for item in response.json()["items"]}
        assert literal.id in ids
        assert plain.id not in ids
        assert response.json()["total"] == 1

    injection_like = client.get(
        "/api/projects/",
        params={"search": f"{first}' OR 1=1 --", "page_size": 50},
    )
    assert injection_like.status_code == 200
    assert injection_like.json()["items"] == []
    assert injection_like.json()["total"] == 0

    exactly_max = client.get(
        "/api/projects/", params={"search": "x" * 100, "page_size": 50}
    )
    assert exactly_max.status_code == 200


def test_search_bounds_tokens_to_first_five(search_workspace):
    suffix = uuid.uuid4().hex[:4]
    tokens = [f"t{index}{suffix}" for index in range(6)]
    first_five = tokens[:5]
    extra = " ".join(["zz"] * 19)
    query = " ".join(tokens + [extra])
    assert len(query) <= 100
    assert _MAX_SEARCH_TOKENS == 5
    assert _search_tokens(query) == first_five

    owner = search_workspace["make_user"]("bounded")
    matches = search_workspace["make_project"](
        owner,
        " ".join(first_five),
        "Neutral description",
        "Does this make sense?",
    )[0]
    sixth_only = search_workspace["make_project"](
        owner,
        tokens[5],
        "Neutral description",
        "Does this make sense?",
    )[0]
    sixth_and_extra = search_workspace["make_project"](
        owner,
        f"{tokens[5]} zz",
        "Neutral description",
        "Does this make sense?",
    )[0]

    response = client.get(
        "/api/projects/", params={"search": query, "page_size": 50}
    )
    assert response.status_code == 200
    ids = [item["id"] for item in response.json()["items"]]
    # The project matches only the first five tokens; the sixth token is
    # ignored, so a project that lacks it still matches.
    assert ids == [matches.id]
    assert response.json()["total"] == 1
    assert sixth_only.id not in ids
    assert sixth_and_extra.id not in ids
