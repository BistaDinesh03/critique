import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.main import app
from app.database import SessionLocal
from app.models import Project, Question, Response, User
from app.auth import get_current_user
from app.config import settings
from app.rate_limit import reset_rate_limits
from starlette.requests import Request
import app.rate_limit as limiter


def _request_from(ip: str) -> Request:
    return Request({
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"cf-connecting-ip", ip.encode())],
        "client": ("127.0.0.1", 1234),
    })


def test_stale_buckets_are_swept(monkeypatch):
    reset_rate_limits()
    monkeypatch.setattr(limiter, "SWEEP_INTERVAL", 2)
    now = [1000.0]
    monkeypatch.setattr(limiter.time, "time", lambda: now[0])

    limiter.rate_limit("auth")(_request_from("203.0.113.1"))
    assert "auth:203.0.113.1" in limiter._requests

    now[0] += limiter.RATE_LIMITS["auth"]["window"]
    limiter.rate_limit("auth")(_request_from("203.0.113.2"))
    assert "auth:203.0.113.1" not in limiter._requests
    assert "auth:203.0.113.2" in limiter._requests


def test_address_rotation_cannot_grow_buckets_past_cap(monkeypatch):
    reset_rate_limits()
    monkeypatch.setattr(limiter, "MAX_TRACKED_KEYS", 2)
    monkeypatch.setattr(limiter, "SWEEP_INTERVAL", 100)

    for ip in ("203.0.113.1", "203.0.113.2", "203.0.113.3"):
        limiter.rate_limit("auth")(_request_from(ip))

    assert len(limiter._requests) == 2
    assert "auth:203.0.113.1" not in limiter._requests
    assert "auth:203.0.113.3" in limiter._requests


def test_retry_after_is_time_until_oldest_request_expires(monkeypatch):
    reset_rate_limits()
    now = [1000.0]
    monkeypatch.setattr(limiter.time, "time", lambda: now[0])
    config = limiter.RATE_LIMITS["auth"]

    for _ in range(config["max_requests"]):
        limiter.rate_limit("auth")(_request_from("203.0.113.1"))
    now[0] += 10.5

    with pytest.raises(HTTPException) as exc_info:
        limiter.rate_limit("auth")(_request_from("203.0.113.1"))

    assert exc_info.value.status_code == 429
    assert exc_info.value.headers == {"Retry-After": str(config["window"] - 10)}
    reset_rate_limits()


def test_rate_limit_resets_after_window_expires(monkeypatch):
    """Once the rate limit window has elapsed, the client's quota is fully restored."""
    reset_rate_limits()
    now = [1000.0]
    monkeypatch.setattr(limiter.time, "time", lambda: now[0])
    config = limiter.RATE_LIMITS["auth"]
    ip = "203.0.113.50"

    # Exhaust the quota
    for _ in range(config["max_requests"]):
        limiter.rate_limit("auth")(_request_from(ip))

    # Next request must be rate-limited
    with pytest.raises(HTTPException) as exc_info:
        limiter.rate_limit("auth")(_request_from(ip))
    assert exc_info.value.status_code == 429

    # Advance time strictly past the window
    now[0] += config["window"] + 0.1

    # Request is now permitted without error
    limiter.rate_limit("auth")(_request_from(ip))

    # The quota can be consumed again up to the limit
    for _ in range(config["max_requests"] - 1):
        limiter.rate_limit("auth")(_request_from(ip))

    # And triggers 429 once more when full
    with pytest.raises(HTTPException) as exc_info2:
        limiter.rate_limit("auth")(_request_from(ip))
    assert exc_info2.value.status_code == 429
    reset_rate_limits()


def test_rate_limit_sliding_window_partial_reset(monkeypatch):
    """In a sliding window, slots free up individually as each request ages past the window."""
    reset_rate_limits()
    now = [1000.0]
    monkeypatch.setattr(limiter.time, "time", lambda: now[0])
    config = limiter.RATE_LIMITS["project_create"]  # max_requests: 5, window: 300
    ip = "203.0.113.60"

    # Send 1st request at t=1000
    limiter.rate_limit("project_create")(_request_from(ip))

    # Advance 50 seconds and send 4 more requests (total 5 = limit)
    now[0] += 50.0
    for _ in range(config["max_requests"] - 1):
        limiter.rate_limit("project_create")(_request_from(ip))

    # Immediate 6th request at t=1050 gets 429
    with pytest.raises(HTTPException) as exc_info:
        limiter.rate_limit("project_create")(_request_from(ip))
    assert exc_info.value.status_code == 429

    # Advance time to t=1301 (past the 1st request's 300s window: 1000 + 300 = 1300),
    # but BEFORE the remaining 4 requests expire (1050 + 300 = 1350)
    now[0] = 1301.0

    # Exactly 1 request should now be accepted
    limiter.rate_limit("project_create")(_request_from(ip))

    # Another immediate request must be rejected because the other 4 requests haven't expired
    with pytest.raises(HTTPException) as exc_info2:
        limiter.rate_limit("project_create")(_request_from(ip))
    assert exc_info2.value.status_code == 429

    # Finally advance past t=1350 (all initial requests expired)
    now[0] = 1351.0
    # 4 more requests are now accepted
    for _ in range(config["max_requests"] - 1):
        limiter.rate_limit("project_create")(_request_from(ip))

    reset_rate_limits()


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


def create_authenticated_client():
    """Create a client with auth and CSRF."""
    db = SessionLocal()
    user = User(github_id=444444, username="ratelimit_test_user")
    db.add(user)
    db.commit()
    db.refresh(user)
    db.close()
    
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)
    client.cookies.set("critique_csrf", "rate_test_token")
    client.headers["X-CSRF-Token"] = "rate_test_token"
    return client


def project_payload(title="Rate Test"):
    return {
        "project_data": {
            "title": title,
            "description": None,
            "url": None,
            "image_url": None,
        },
        "question_data": {"text": "Test?"},
    }


def test_rate_limit_allows_under_limit():
    """Test that requests under the limit are allowed."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    
    try:
        # 5 requests = limit for project_create
        for i in range(5):
            response = client.post("/api/projects/", json=project_payload(f"Test {i}"))
            assert response.status_code == 201, f"Request {i+1} failed with {response.status_code}"
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_rate_limit_blocks_over_limit():
    """Test that requests over the limit return 429."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    
    try:
        # Send 5 requests (all should succeed)
        for i in range(5):
            response = client.post("/api/projects/", json=project_payload(f"Test {i}"))
            assert response.status_code == 201
        
        # 6th request should be blocked
        response = client.post("/api/projects/", json=project_payload("Blocked"))
        assert response.status_code == 429
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_rate_limit_429_includes_retry_after_header():
    """429 responses tell clients how long to wait, without changing the body."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()

    try:
        for i in range(5):
            client.post("/api/projects/", json=project_payload(f"Test {i}"))

        response = client.post("/api/projects/", json=project_payload("Blocked"))
        assert response.status_code == 429
        assert response.json() == {"detail": "Too many requests. Please slow down."}
        retry_after = response.headers.get("Retry-After")
        assert retry_after is not None and retry_after.isdigit()
        assert 1 <= int(retry_after) <= limiter.RATE_LIMITS["project_create"]["window"]
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_rate_limit_resets():
    """Test that rate limiter can be reset."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    
    try:
        # Exhaust the limit
        for i in range(5):
            client.post("/api/projects/", json=project_payload(f"Test {i}"))
        
        # Should be blocked
        response = client.post("/api/projects/", json=project_payload("Blocked"))
        assert response.status_code == 429
        
        # Reset and try again
        reset_rate_limits()
        response = client.post("/api/projects/", json=project_payload("After Reset"))
        assert response.status_code == 201
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()

def test_cf_connecting_ip_separates_buckets():
    """Two clients with different CF-Connecting-IP values get separate buckets."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    try:
        for i in range(5):
            r = client.post("/api/projects/", json=project_payload(f"A{i}"), headers={"CF-Connecting-IP": "203.0.113.10"})
            assert r.status_code == 201
        r6 = client.post("/api/projects/", json=project_payload("A-blocked"), headers={"CF-Connecting-IP": "203.0.113.10"})
        assert r6.status_code == 429
        rB = client.post("/api/projects/", json=project_payload("B-allowed"), headers={"CF-Connecting-IP": "203.0.113.11"})
        assert rB.status_code == 201
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_cf_connecting_ip_still_enforces_limit():
    """A single CF-Connecting-IP identity still hits the limit."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    try:
        for i in range(5):
            r = client.post("/api/projects/", json=project_payload(f"L{i}"), headers={"CF-Connecting-IP": "198.51.100.7"})
            assert r.status_code == 201
        r = client.post("/api/projects/", json=project_payload("L6"), headers={"CF-Connecting-IP": "198.51.100.7"})
        assert r.status_code == 429
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_x_forwarded_for_does_not_change_identity():
    """A spoofed X-Forwarded-For header must not create a new bucket."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    try:
        for i in range(5):
            r = client.post("/api/projects/", json=project_payload(f"X{i}"), headers={"X-Forwarded-For": f"10.0.0.{i}"})
            assert r.status_code == 201
        r = client.post("/api/projects/", json=project_payload("X6"), headers={"X-Forwarded-For": "10.0.0.99"})
        assert r.status_code == 429, "X-Forwarded-For must not bypass the limit"
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_missing_cf_header_falls_back_to_peer():
    """Without CF-Connecting-IP, the peer IP is used and limits still apply."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    try:
        for i in range(5):
            r = client.post("/api/projects/", json=project_payload(f"P{i}"))
            assert r.status_code == 201
        r = client.post("/api/projects/", json=project_payload("P6"))
        assert r.status_code == 429
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_invalid_cf_header_falls_back_to_peer():
    """A malformed CF-Connecting-IP is ignored and falls back to the peer IP."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    try:
        for i in range(5):
            r = client.post("/api/projects/", json=project_payload(f"I{i}"), headers={"CF-Connecting-IP": "not-an-ip"})
            assert r.status_code == 201
        r = client.post("/api/projects/", json=project_payload("I6"), headers={"CF-Connecting-IP": "also-not-an-ip"})
        assert r.status_code == 429
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_auth_bucket_rate_limit_over_http():
    """GET /auth/login is gated by the 'auth' bucket (max 10 requests)."""
    reset_rate_limits()
    client = TestClient(app)
    limit = limiter.RATE_LIMITS["auth"]["max_requests"]
    for _ in range(limit):
        res = client.get("/auth/login", follow_redirects=False)
        assert res.status_code == 307
    res = client.get("/auth/login", follow_redirects=False)
    assert res.status_code == 429
    assert res.json() == {"detail": "Too many requests. Please slow down."}
    assert res.headers.get("Retry-After") is not None
    assert res.headers["Retry-After"].isdigit()
    reset_rate_limits()


def test_email_login_start_bucket_rate_limit_over_http():
    """POST /auth/email/start is gated by 'email_login_start' bucket (max 3 requests)."""
    reset_rate_limits()
    client = TestClient(app)
    client.cookies.set("critique_csrf", "csrf_token_rate")
    client.headers["X-CSRF-Token"] = "csrf_token_rate"
    limit = limiter.RATE_LIMITS["email_login_start"]["max_requests"]
    for i in range(limit):
        res = client.post("/auth/email/start", json={"email": f"user{i}@example.com"})
        assert res.status_code == 200
    res = client.post("/auth/email/start", json={"email": "blocked@example.com"})
    assert res.status_code == 429
    assert res.json() == {"detail": "Too many requests. Please slow down."}
    assert res.headers.get("Retry-After") is not None
    assert res.headers["Retry-After"].isdigit()
    reset_rate_limits()


def test_email_login_verify_bucket_rate_limit_over_http():
    """GET /auth/email/verify is gated by 'email_login_verify' bucket (max 10 requests)."""
    reset_rate_limits()
    client = TestClient(app)
    limit = limiter.RATE_LIMITS["email_login_verify"]["max_requests"]
    for _ in range(limit):
        res = client.get("/auth/email/verify?token=test_token", follow_redirects=False)
        assert res.status_code == 307
    res = client.get("/auth/email/verify?token=test_token", follow_redirects=False)
    assert res.status_code == 429
    assert res.json() == {"detail": "Too many requests. Please slow down."}
    assert res.headers.get("Retry-After") is not None
    assert res.headers["Retry-After"].isdigit()
    reset_rate_limits()


def test_analytics_bucket_rate_limit_over_http():
    """POST /api/analytics/track is gated by 'analytics' bucket (max 60 requests)."""
    reset_rate_limits()
    cleanup_database()
    client = TestClient(app)
    limit = limiter.RATE_LIMITS["analytics"]["max_requests"]
    for _ in range(limit):
        res = client.post("/api/analytics/track?event_name=page_view")
        assert res.status_code == 200
    res = client.post("/api/analytics/track?event_name=page_view")
    assert res.status_code == 429
    assert res.json() == {"detail": "Too many requests. Please slow down."}
    assert res.headers.get("Retry-After") is not None
    assert res.headers["Retry-After"].isdigit()
    reset_rate_limits()
    cleanup_database()


def test_project_delete_bucket_rate_limit_over_http():
    """DELETE /api/projects/{id} is gated by 'project_delete' bucket (max 20 requests)."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    try:
        limit = limiter.RATE_LIMITS["project_delete"]["max_requests"]
        for i in range(limit):
            res = client.delete(f"/api/projects/{9000 + i}")
            assert res.status_code == 404
        res = client.delete("/api/projects/9999")
        assert res.status_code == 429
        assert res.json() == {"detail": "Too many requests. Please slow down."}
        assert res.headers.get("Retry-After") is not None
        assert res.headers["Retry-After"].isdigit()
    finally:
        app.dependency_overrides.clear()
        reset_rate_limits()
        cleanup_database()


def test_response_submit_bucket_rate_limit_over_http():
    """POST /api/projects/{id}/responses is gated by 'response_submit' bucket (max 10 requests)."""
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    payload = {"clarity": "very_clear", "would_use": "yes", "suggestion": "Great project"}
    try:
        limit = limiter.RATE_LIMITS["response_submit"]["max_requests"]
        for i in range(limit):
            res = client.post(f"/api/projects/{9000 + i}/responses", json=payload)
            assert res.status_code == 404
        res = client.post("/api/projects/9999/responses", json=payload)
        assert res.status_code == 429
        assert res.json() == {"detail": "Too many requests. Please slow down."}
        assert res.headers.get("Retry-After") is not None
        assert res.headers["Retry-After"].isdigit()
    finally:
        app.dependency_overrides.clear()
        reset_rate_limits()
        cleanup_database()


def _assert_rate_limit_headers(res, endpoint, remaining):
    assert res.headers["RateLimit-Limit"] == str(limiter.RATE_LIMITS[endpoint]["max_requests"])
    assert res.headers["RateLimit-Remaining"] == str(remaining)
    reset = int(res.headers["RateLimit-Reset"])
    assert 1 <= reset <= limiter.RATE_LIMITS[endpoint]["window"]


def test_rate_limit_headers_on_every_rate_limited_endpoint(monkeypatch):
    """A first request below the limit reports the limit, what is left and when a slot frees up."""
    monkeypatch.setattr(settings, "DIGEST_RUN_SECRET", "headers-secret")
    reset_rate_limits()
    cleanup_database()
    client = create_authenticated_client()
    try:
        requests = {
            "auth": lambda: client.get("/auth/login", follow_redirects=False),
            "logout": lambda: client.post("/auth/logout", follow_redirects=False),
            "logout_all": lambda: client.post("/auth/logout-all", follow_redirects=False),
            "email_login_start": lambda: client.post("/auth/email/start", json={"email": "headers@example.com"}),
            "email_login_verify": lambda: client.get("/auth/email/verify?token=x", follow_redirects=False),
            "project_create": lambda: client.post("/api/projects/", json=project_payload("Headers")),
            # The headers come from the rate-limit dependency, so a missing project is enough here.
            "project_delete": lambda: client.delete("/api/projects/999999"),
            "project_update": lambda: client.patch(
                "/api/projects/999999", json={"title": "Headers"}),
            "response_submit": lambda: client.post(
                "/api/projects/999999/responses", json={"clarity": "very_clear", "would_use": "yes"}),
            "analytics": lambda: client.post("/api/analytics/track?event_name=page_view"),
            "notification_preferences": lambda: client.put(
                "/api/notifications/preferences",
                json={"feedback_emails_enabled": True, "digest_enabled": True},
            ),
            "notification_token": lambda: client.get(
                "/api/notifications/preferences/token", params={"token": "invalid"}
            ),
            "feedback_mark_read": lambda: client.post(
                "/api/projects/999999/feedback/mark-read"
            ),
            # Invalid tokens hit the broad pre-auth bucket and are rejected
            # before consuming the authenticated digest_run bucket.
            "digest_auth": lambda: client.post(
                "/internal/digests/run",
                headers={"Authorization": "Bearer invalid"},
            ),
            "digest_run": lambda: client.post(
                "/internal/digests/run",
                headers={"Authorization": "Bearer headers-secret"},
            ),
        }
        assert set(requests) == set(limiter.RATE_LIMITS)
        for endpoint, send in requests.items():
            res = send()
            assert res.status_code != 429, endpoint
            _assert_rate_limit_headers(res, endpoint, limiter.RATE_LIMITS[endpoint]["max_requests"] - 1)
    finally:
        app.dependency_overrides.clear()
    reset_rate_limits()
    cleanup_database()


def test_rate_limit_remaining_decreases_until_429(monkeypatch):
    """Remaining drops by one per request; the 429 reports 0 and a Reset equal to Retry-After."""
    reset_rate_limits()
    now = [1000.0]
    monkeypatch.setattr(limiter.time, "time", lambda: now[0])
    client = TestClient(app)
    limit = limiter.RATE_LIMITS["auth"]["max_requests"]
    window = limiter.RATE_LIMITS["auth"]["window"]

    resets = []
    for sent in range(1, limit + 1):
        res = client.get("/auth/login", follow_redirects=False)
        assert res.status_code == 307
        _assert_rate_limit_headers(res, "auth", limit - sent)
        resets.append(int(res.headers["RateLimit-Reset"]))
        now[0] += 1.5
    # Reset counts down to the oldest request's expiry and never goes up within the window.
    assert resets == sorted(resets, reverse=True)
    assert resets[0] == window

    res = client.get("/auth/login", follow_redirects=False)
    assert res.status_code == 429
    assert res.headers["RateLimit-Remaining"] == "0"
    assert res.headers["RateLimit-Reset"] == res.headers["Retry-After"]
    reset_rate_limits()


def test_endpoints_without_a_rate_limit_send_no_rate_limit_headers():
    reset_rate_limits()
    client = TestClient(app)
    res = client.get("/api/projects/")
    assert res.status_code == 200
    assert not [name for name in res.headers if name.lower().startswith("ratelimit-")]
