"""Analytics request-id correlation (Phase 0.3).

The client can echo the ``X-Request-ID`` of the request it is reporting on, so
the ``feedback_submit_error`` event and the server's feedback log line can be
joined. The id is logged only, never stored, and only when it matches the
server's accepted shape -- caller-controlled text must never reach the log.
"""

import logging

from fastapi.testclient import TestClient

from app.main import app


def _track(client, event_name, **params):
    return client.post("/api/analytics/track", params={"event_name": event_name, **params})


def test_valid_request_id_is_logged_for_correlation(caplog):
    caplog.set_level(logging.INFO, logger="app.routes_analytics")
    client = TestClient(app)

    response = _track(client, "feedback_submit_error", request_id="req-abc-123")

    assert response.status_code == 200
    assert response.json()["ok"] is True
    messages = [r.getMessage() for r in caplog.records if r.name == "app.routes_analytics"]
    assert any(
        "analytics_event" in m and "name=feedback_submit_error" in m and "request_id=req-abc-123" in m
        for m in messages
    )


def test_invalid_request_id_is_dropped_but_the_event_is_still_stored(caplog):
    caplog.set_level(logging.INFO, logger="app.routes_analytics")
    client = TestClient(app)

    response = _track(client, "feedback_submit_error", request_id="bad id; rm -rf /")

    assert response.status_code == 200
    assert response.json()["ok"] is True
    messages = [r.getMessage() for r in caplog.records if r.name == "app.routes_analytics"]
    assert not any("request_id=" in m for m in messages)
    assert not any("rm -rf" in m for m in messages)


def test_no_request_id_logs_nothing_extra(caplog):
    caplog.set_level(logging.INFO, logger="app.routes_analytics")
    client = TestClient(app)

    response = _track(client, "page_view")

    assert response.status_code == 200
    messages = [r.getMessage() for r in caplog.records if r.name == "app.routes_analytics"]
    assert not any("analytics_event" in m for m in messages)


def test_an_oversized_request_id_is_dropped(caplog):
    caplog.set_level(logging.INFO, logger="app.routes_analytics")
    client = TestClient(app)

    response = _track(client, "feedback_submit_error", request_id="a" * 65)

    assert response.status_code == 200
    messages = [r.getMessage() for r in caplog.records if r.name == "app.routes_analytics"]
    assert not any("request_id=" in m for m in messages)
