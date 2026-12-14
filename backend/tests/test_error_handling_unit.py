"""Error handling regressions (no DOM / Node needed).

Covers backend surfaces that must never expose internal details or raw
exception text to production visitors.
"""

import asyncio
import json
import logging

import pytest


def test_project_detail_never_renders_raw_exception_text():
    """No DOM write may concatenate an error's message into the page."""
    page = (
        __import__("pathlib").Path(__file__).resolve().parent.parent.parent
        / "frontend"
        / "project_detail.html"
    )
    source = page.read_text(encoding="utf-8")
    assert "'Network error' + e.message" not in source
    assert "textContent = 'Network error: ' + e.message" not in source


def test_unhandled_exception_handler_returns_generic_500():
    """The catch-all handler must not leak exception details."""
    from starlette.requests import Request

    from app import main

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/boom",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 1234),
            "server": ("test", 80),
            "root_path": "",
        }
    )
    exc = RuntimeError("secret: database credentials hunter2")
    response = asyncio.run(main.unhandled_exception_handler(request, exc))

    assert response.status_code == 500
    body = response.body.decode("utf-8")
    assert "hunter2" not in body
    assert json.loads(body) == {"detail": "Internal server error"}


@pytest.mark.parametrize(
    ("incoming", "expected"),
    [
        ("review-req-123", "review-req-123"),
        (None, None),
        ("bad id; drop table", None),
    ],
)
def test_unhandled_feedback_submit_error_keeps_request_id_and_logs_500(
    incoming, expected, caplog
):
    """A 500 from an unhandled exception must stay correlatable.

    ``ServerErrorMiddleware`` catches unhandled exceptions outside the user
    middleware stack, so the normal request-id and feedback-outcome middleware
    epilogues never run. The catch-all handler must still return a valid
    ``X-Request-ID`` (echoing a valid inbound one) and write exactly one
    matching ``feedback_submit status=500`` line, without leaking the error.
    """
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import _REQUEST_ID_RE, app

    def failing_db():
        raise RuntimeError("simulated database outage: hunter2")

    app.dependency_overrides[get_db] = failing_db
    try:
        client = TestClient(app, raise_server_exceptions=False)
        caplog.set_level(logging.INFO, logger="app.feedback")
        headers = {} if incoming is None else {"X-Request-ID": incoming}
        response = client.post(
            "/api/projects/123/responses",
            json={"clarity": "very_clear", "would_use": "yes"},
            headers=headers,
        )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "hunter2" not in response.text

    request_id = response.headers.get("X-Request-ID")
    assert request_id
    assert _REQUEST_ID_RE.fullmatch(request_id)
    if expected is not None:
        assert request_id == expected

    messages = [r.getMessage() for r in caplog.records if r.name == "app.feedback"]
    matching = [
        m for m in messages
        if "feedback_submit status=500" in m and f"request_id={request_id}" in m
    ]
    assert matching, f"no matching feedback log line in {messages!r}"
    # The middleware epilogue is skipped for an unhandled exception, so the
    # handler must be the only writer of this line.
    assert sum("feedback_submit status=500" in m for m in messages) == 1
