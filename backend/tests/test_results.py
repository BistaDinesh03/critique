from fastapi.testclient import TestClient
from app.main import app
from app.database import SessionLocal
from app.models import Project, Question, Response, User
from app.auth import get_current_user, get_current_user_optional


def cleanup_database():
    db = SessionLocal()
    try:
        # Delete in dependency order so foreign keys can be enforced.
        from app.models import AnalyticsEvent, ProjectView, Question, Response
        db.query(AnalyticsEvent).delete()
        db.query(ProjectView).delete()
        db.query(Response).delete()
        db.query(Question).delete()
        db.query(Project).delete()
        db.query(User).delete()
        db.commit()
    finally:
        db.close()


def create_project(client):
    payload = {
        "project_data": {
            "title": "Test Results",
            "description": "Testing results",
            "url": "https://example.com",
            "image_url": None,
        },
        "question_data": {
            "text": "Is this clear?",
        },
    }
    return client.post("/api/projects/", json=payload)


def submit_response(client, project_id, clarity, would_use, suggestion=None):
    payload = {
        "clarity": clarity,
        "would_use": would_use,
        "suggestion": suggestion,
    }
    return client.post(f"/api/projects/{project_id}/responses", json=payload)


def test_results_zero_responses(auth_client):
    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    response = auth_client.get(f"/api/projects/{project_id}/results")
    assert response.status_code == 200
    data = response.json()
    assert data["stats"]["total"] == 0
    cleanup_database()


def test_results_one_response(auth_client):
    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    # Seed directly in the DB: bypasses the API (and the owner-403 rule) — this test is about reading stats, not submitting
    db = SessionLocal()
    try:
        question = db.query(Question).filter(Question.project_id == project_id).first()
        db.add(Response(
            clarity="very_clear", 
            would_use="yes", 
            suggestion="Great!",
            question_id=question.id, 
            user_id=None, 
            ip_hash="hash1"
        ))
        db.commit()
    finally:
        db.close()

    response = auth_client.get(f"/api/projects/{project_id}/results")
    assert response.status_code == 200
    data = response.json()
    assert data["stats"]["total"] == 1
    assert data["stats"]["clarity"]["very_clear"] == 100.0
    assert data["stats"]["would_use"]["yes"] == 100.0
    cleanup_database()


def test_results_many_responses(auth_client):
    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    
    # Submit one response via API
    saved = {
        get_current_user: app.dependency_overrides.pop(get_current_user, None),
        get_current_user_optional: app.dependency_overrides.pop(get_current_user_optional, None),
    }

    # Reviewer (non-owner) submits via API; owner is blocked by the 403 rule
    db = SessionLocal()
    try:
        reviewer = User(github_id=222222, username="reviewer")
        db.add(reviewer)
        db.commit()
        db.refresh(reviewer)
    finally:
        db.close()

    token = "result_test_token"
    reviewer_client = TestClient(app)
    reviewer_client.cookies.set("critique_csrf", token)
    reviewer_client.headers["X-CSRF-Token"] = token
    app.dependency_overrides[get_current_user] = lambda: reviewer
    app.dependency_overrides[get_current_user_optional] = lambda: reviewer
    submit = submit_response(reviewer_client, project_id, "very_clear", "yes", "Nice!")
    assert submit.status_code == 201

    for dep, mock in saved.items():
        if mock is None:
            app.dependency_overrides.pop(dep, None)
        else:
            app.dependency_overrides[dep] = mock
    
    # Create a second user and insert two more responses directly
    db = SessionLocal()
    try:
        question = db.query(Question).filter(Question.project_id == project_id).first()
        
        # Create second user
        second_user = User(github_id=888888, username="second_test_user")
        db.add(second_user)
        db.commit()
        db.refresh(second_user)
        
        if question:
            # Second response from second user
            r2 = Response(
                clarity="mostly_clear",
                would_use="maybe",
                suggestion="Could be better",
                question_id=question.id,
                user_id=second_user.id,
                ip_hash="hash2",
            )
            db.add(r2)
            
            # Third response from first user (different IP - but same user would be caught by duplicate check)
            # So use second user with different IP
            r3 = Response(
                clarity="confusing",
                would_use="no",
                suggestion=None,
                question_id=question.id,
                user_id=second_user.id,
                ip_hash="hash3",
            )
            db.add(r3)
            db.commit()
    finally:
        db.close()

    response = auth_client.get(f"/api/projects/{project_id}/results")
    assert response.status_code == 200
    data = response.json()
    assert data["stats"]["total"] == 3
    assert data["is_owner"] is True
    assert len(data["responses"]) == 3
    cleanup_database()


def test_results_nonexistent_project(auth_client):
    response = auth_client.get("/api/projects/99999/results")
    assert response.status_code == 404


def test_results_owner_sees_is_owner_true_with_no_active_question(auth_client):
    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    # Delete the question to simulate project without an active question
    db = SessionLocal()
    try:
        db.query(Question).filter(Question.project_id == project_id).delete()
        db.commit()
    finally:
        db.close()

    response = auth_client.get(f"/api/projects/{project_id}/results")
    assert response.status_code == 200
    data = response.json()
    assert data["is_owner"] is True
    assert data["question_text"] is None
    assert data["stats"]["total"] == 0
    assert data["responses"] == []
    cleanup_database()


def test_results_non_owner_sees_is_owner_false_with_no_active_question():
    from fastapi.testclient import TestClient
    from app.main import app

    cleanup_database()
    db = SessionLocal()
    try:
        user = User(github_id=777777, username="owner_user")
        db.add(user)
        db.commit()
        db.refresh(user)
        project = Project(title="No Question Project", description="Test", owner_id=user.id)
        db.add(project)
        db.commit()
        db.refresh(project)
        project_id = project.id
    finally:
        db.close()

    client = TestClient(app)
    response = client.get(f"/api/projects/{project_id}/results")
    assert response.status_code == 200
    data = response.json()
    assert data["is_owner"] is False
    assert data["question_text"] is None
    assert data["stats"]["total"] == 0
    assert data["responses"] == []
    cleanup_database()


def test_export_csv_requires_owner_and_escapes_formulas(auth_client):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.auth import get_current_user

    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    # Seed directly in the DB: bypasses the API (and the owner-403 rule)
    # Submit response containing formula trigger characters (=, +, -, @)
    db = SessionLocal()
    try:
        question = db.query(Question).filter(Question.project_id == project_id).first()
        db.add(Response(
            clarity="very_clear", 
            would_use="yes",
            suggestion="=cmd|' /C calc'!A0",
            question_id=question.id, 
            user_id=None, 
            ip_hash="hash1",
        ))
        db.commit()
    finally:
        db.close()

    # Anonymous user gets 401 when get_current_user is not overridden
    mock_user = app.dependency_overrides.pop(get_current_user, None)
    try:
        anon_client = TestClient(app)
        anon_resp = anon_client.get(f"/api/projects/{project_id}/results.csv")
        assert anon_resp.status_code == 401
    finally:
        if mock_user:
            app.dependency_overrides[get_current_user] = mock_user

    # Nonexistent project gets 404
    assert auth_client.get("/api/projects/999999/results.csv").status_code == 404

    # Non-owner user gets 403
    db = SessionLocal()
    try:
        non_owner = User(github_id=555555, username="other_user")
        db.add(non_owner)
        db.commit()
        db.refresh(non_owner)
    finally:
        db.close()

    try:
        app.dependency_overrides[get_current_user] = lambda: non_owner
        assert anon_client.get(f"/api/projects/{project_id}/results.csv").status_code == 403
    finally:
        app.dependency_overrides[get_current_user] = mock_user

    # Owner gets 200 with text/csv, attachment header, and neutralized formulas
    resp = auth_client.get(f"/api/projects/{project_id}/results.csv")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert f'filename="project-{project_id}-feedback.csv"' in resp.headers["content-disposition"]
    lines = resp.text.strip().splitlines()
    assert lines[0] == "created_at,clarity,would_use,suggestion"
    assert len(lines) == 2
    # The formula =cmd... must be neutralized with a leading single quote
    assert "'=cmd|' /C calc'!A0" in lines[1]
    cleanup_database()


def test_results_owner_receives_reach_metrics_and_non_owner_does_not(auth_client):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.models import ProjectView

    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]

    db = SessionLocal()
    try:
        proj = db.query(Project).filter(Project.id == project_id).first()
        proj.discover_impressions = 42
        # Add 2 views
        v1 = ProjectView(project_id=project_id, user_id=proj.owner_id)
        v2 = ProjectView(project_id=project_id, user_id=proj.owner_id)
        db.add_all([v1, v2])
        db.commit()
    finally:
        db.close()

    # Owner response includes reach metrics
    owner_resp = auth_client.get(f"/api/projects/{project_id}/results")
    assert owner_resp.status_code == 200
    owner_data = owner_resp.json()
    assert owner_data["is_owner"] is True
    assert owner_data["discover_impressions"] == 42
    assert owner_data["views_count"] == 2

    # Anonymous / visitor response does not expose reach metrics (None)
    from app.auth import get_current_user_optional
    mock_opt = app.dependency_overrides.pop(get_current_user_optional, None)
    try:
        anon_client = TestClient(app)
        anon_resp = anon_client.get(f"/api/projects/{project_id}/results")
        assert anon_resp.status_code == 200
        anon_data = anon_resp.json()
        assert anon_data["is_owner"] is False
        assert anon_data["discover_impressions"] is None
        assert anon_data["views_count"] is None
    finally:
        if mock_opt:
            app.dependency_overrides[get_current_user_optional] = mock_opt
    cleanup_database()


def _seed_responses(project_id: int, count: int, with_suggestion_every: int = 2):
    """Seed `count` responses directly into the DB with distinct timestamps."""
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    clarity_cycle = ["very_clear", "mostly_clear", "confusing"]
    would_use_cycle = ["yes", "maybe", "no"]

    db = SessionLocal()
    try:
        question = db.query(Question).filter(Question.project_id == project_id).first()
        rows = []
        for i in range(count):
            suggestion = f"Suggestion #{i}" if (i % with_suggestion_every == 0) else None
            rows.append(
                Response(
                    clarity=clarity_cycle[i % len(clarity_cycle)],
                    would_use=would_use_cycle[i % len(would_use_cycle)],
                    suggestion=suggestion,
                    question_id=question.id,
                    user_id=None,
                    ip_hash=f"hash-{i}",
                    created_at=base + timedelta(seconds=i),
                )
            )
        db.add_all(rows)
        db.commit()
    finally:
        db.close()


def test_results_pagination_default_limit_pages_and_out_of_range(auth_client):
    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    _seed_responses(project_id, 55, with_suggestion_every=2)

    # Default limit=50 bounds owner responses even when 55 exist
    default_resp = auth_client.get(f"/api/projects/{project_id}/results")
    assert default_resp.status_code == 200
    data = default_resp.json()
    assert data["stats"]["total"] == 55
    assert data["responses_total"] == 55
    assert data["written_total"] == 28  # even indices 0, 2, ..., 54
    assert data["limit"] == 50
    assert data["offset"] == 0
    assert data["has_more"] is True
    assert len(data["responses"]) == 50

    # Walk all pages with limit=20 and confirm complete, non-overlapping coverage
    seen_ids = []
    p1 = auth_client.get(f"/api/projects/{project_id}/results?limit=20&offset=0").json()
    p2 = auth_client.get(f"/api/projects/{project_id}/results?limit=20&offset=20").json()
    p3 = auth_client.get(f"/api/projects/{project_id}/results?limit=20&offset=40").json()
    assert len(p1["responses"]) == 20 and p1["has_more"] is True
    assert len(p2["responses"]) == 20 and p2["has_more"] is True
    assert len(p3["responses"]) == 15 and p3["has_more"] is False
    seen_ids = [r["id"] for r in p1["responses"] + p2["responses"] + p3["responses"]]
    assert len(seen_ids) == len(set(seen_ids)) == 55

    # Out-of-range offset returns empty list while preserving aggregate totals
    oom = auth_client.get(f"/api/projects/{project_id}/results?limit=20&offset=100")
    assert oom.status_code == 200
    oom_data = oom.json()
    assert oom_data["responses"] == []
    assert oom_data["has_more"] is False
    assert oom_data["stats"]["total"] == 55
    assert oom_data["responses_total"] == 55
    assert oom_data["written_total"] == 28

    # Validation bounds
    assert auth_client.get(f"/api/projects/{project_id}/results?limit=101").status_code == 422
    assert auth_client.get(f"/api/projects/{project_id}/results?limit=0").status_code == 422
    assert auth_client.get(f"/api/projects/{project_id}/results?offset=-1").status_code == 422
    cleanup_database()


def test_results_sql_aggregation_matches_calculate_stats(auth_client):
    from app.stats import calculate_stats

    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    _seed_responses(project_id, 17, with_suggestion_every=3)

    # Include an unexpected value and a whitespace-only suggestion
    db = SessionLocal()
    try:
        question = db.query(Question).filter(Question.project_id == project_id).first()
        db.add(Response(
            clarity="unexpected",
            would_use="unknown",
            suggestion="   ",
            question_id=question.id,
            user_id=None,
            ip_hash="hash-unexpected",
        ))
        db.commit()
        all_rows = db.query(Response).filter(Response.question_id == question.id).all()
        expected_stats = calculate_stats(all_rows)
    finally:
        db.close()

    resp = auth_client.get(f"/api/projects/{project_id}/results")
    assert resp.status_code == 200
    data = resp.json()
    assert data["stats"] == expected_stats
    # 17 rows with i % 3 == 0 -> indices 0,3,6,9,12,15 (6 written); whitespace ignored
    assert data["written_total"] == 6
    cleanup_database()


def test_results_anonymous_gets_identical_stats_without_responses(auth_client):
    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    _seed_responses(project_id, 10, with_suggestion_every=1)

    owner_data = auth_client.get(f"/api/projects/{project_id}/results").json()

    mock_opt = app.dependency_overrides.pop(get_current_user_optional, None)
    try:
        anon_client = TestClient(app)
        anon_data = anon_client.get(f"/api/projects/{project_id}/results").json()
    finally:
        if mock_opt:
            app.dependency_overrides[get_current_user_optional] = mock_opt

    assert anon_data["is_owner"] is False
    assert anon_data["stats"] == owner_data["stats"]
    assert anon_data["responses"] == []
    assert anon_data["responses_total"] == 0
    assert anon_data["written_total"] == 0
    assert anon_data["has_more"] is False
    cleanup_database()


def test_results_csv_export_still_contains_every_response_past_page_limit(auth_client):
    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    _seed_responses(project_id, 55, with_suggestion_every=1)

    csv_resp = auth_client.get(f"/api/projects/{project_id}/results.csv")
    assert csv_resp.status_code == 200
    lines = csv_resp.text.strip().splitlines()
    assert lines[0] == "created_at,clarity,would_use,suggestion"
    assert len(lines) == 56  # header + all 55 responses
    cleanup_database()


def test_results_stats_do_not_load_all_response_rows(auth_client):
    from sqlalchemy import event
    from app.database import engine

    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    _seed_responses(project_id, 55, with_suggestion_every=1)

    executed = []

    def listener(conn, cursor, statement, parameters, context, executemany):
        executed.append(statement)

    # Anonymous request: only aggregate query touches `responses`, zero row-level SELECT
    mock_opt = app.dependency_overrides.pop(get_current_user_optional, None)
    event.listen(engine, "before_cursor_execute", listener)
    try:
        anon_client = TestClient(app)
        resp = anon_client.get(f"/api/projects/{project_id}/results")
        assert resp.status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", listener)
        if mock_opt:
            app.dependency_overrides[get_current_user_optional] = mock_opt

    response_queries = [s for s in executed if "FROM responses" in s]
    assert len(response_queries) == 1
    assert "count(" in response_queries[0].lower()

    # Owner request: aggregate query + bounded LIMIT query on `responses`
    executed.clear()
    event.listen(engine, "before_cursor_execute", listener)
    try:
        resp = auth_client.get(f"/api/projects/{project_id}/results?limit=10&offset=0")
        assert resp.status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", listener)

    owner_response_queries = [s for s in executed if "FROM responses" in s]
    assert len(owner_response_queries) == 2
    assert any("count(" in s.lower() for s in owner_response_queries)
    assert any("limit" in s.lower() for s in owner_response_queries)
    cleanup_database()


def test_results_zero_responses_pagination_metadata(auth_client):
    create_resp = create_project(auth_client)
    project_id = create_resp.json()["project"]["id"]
    data = auth_client.get(f"/api/projects/{project_id}/results").json()
    assert data["stats"]["total"] == 0
    assert data["responses"] == []
    assert data["responses_total"] == 0
    assert data["written_total"] == 0
    assert data["limit"] == 50
    assert data["offset"] == 0
    assert data["has_more"] is False
    cleanup_database()




