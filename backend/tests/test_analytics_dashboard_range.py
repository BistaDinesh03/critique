from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.database import SessionLocal
from app.main import app
from app.models import AnalyticsEvent, User


def test_analytics_dashboard_date_range_filtering():
    """Verify start and end query parameters filter events properly with isolated cleanup."""
    db = SessionLocal()
    owner_created = False
    owner_id = None
    event_ids = []
    try:
        owner = db.query(User).filter(User.username == "BistaDinesh03").first()
        if not owner:
            owner = User(github_id=999999999, username="BistaDinesh03")
            db.add(owner)
            db.commit()
            db.refresh(owner)
            owner_created = True
        owner_id = owner.id

        # Use an isolated reference date that won't collide with normal test events
        now = datetime(2028, 6, 1, 12, 0, 0)
        t_before = now - timedelta(days=2)
        t_start = now - timedelta(days=1)
        t_mid = now
        t_end = now + timedelta(days=1)
        t_after = now + timedelta(days=2)

        # Seed events:
        # Before range: 1 page_view
        # Exactly at start: 1 page_view
        # Inside range: 1 page_view, 1 feedback_start, 1 feedback_already_responded
        # Exactly at end: 1 page_view (should be excluded as end is exclusive)
        # After range: 1 page_view
        e1 = AnalyticsEvent(event_name="page_view", visitor_id="v_iso_1", created_at=t_before)
        e2 = AnalyticsEvent(event_name="page_view", visitor_id="v_iso_2", created_at=t_start)
        e3 = AnalyticsEvent(event_name="page_view", visitor_id="v_iso_3", created_at=t_mid)
        e4 = AnalyticsEvent(event_name="feedback_start", visitor_id="v_iso_3", created_at=t_mid)
        e5 = AnalyticsEvent(event_name="feedback_already_responded", visitor_id="v_iso_3", created_at=t_mid)
        e6 = AnalyticsEvent(event_name="page_view", visitor_id="v_iso_4", created_at=t_end)
        e7 = AnalyticsEvent(event_name="page_view", visitor_id="v_iso_5", created_at=t_after)
        db.add_all([e1, e2, e3, e4, e5, e6, e7])
        db.commit()
        event_ids = [e1.id, e2.id, e3.id, e4.id, e5.id, e6.id, e7.id]
    finally:
        db.close()

    def mock_owner():
        s = SessionLocal()
        try:
            u = s.query(User).filter(User.id == owner_id).first()
            s.expunge(u)
            return u
        finally:
            s.close()

    app.dependency_overrides[get_current_user] = mock_owner
    try:
        client = TestClient(app)

        # 1. Unfiltered returns explicit All time metadata, never weekly/monthly.
        res_all = client.get("/api/analytics/dashboard")
        assert res_all.status_code == 200
        data_all = res_all.json()
        assert data_all["range"] == {
            "start": None,
            "end": None,
            "label": "All time",
            "is_all_time": True,
            "timezone": "UTC",
        }

        # 2. Filtered range: start to end [t_start, t_end)
        start_str = t_start.isoformat() + "Z"
        end_str = t_end.isoformat() + "Z"
        res_range = client.get(f"/api/analytics/dashboard?start={start_str}&end={end_str}")
        assert res_range.status_code == 200
        data_range = res_range.json()
        assert data_range["range"]["start"] is not None
        assert data_range["range"]["end"] is not None
        assert data_range["range"]["is_all_time"] is False
        assert "start inclusive, end exclusive" in data_range["range"]["label"]
        # Inclusive of t_start (e2), mid (e3), exclusive of t_end (e6) -> 2 page_views
        assert data_range["totals"]["page_views"] == 2
        assert data_range["totals"]["feedback_starts"] == 1
        assert data_range["totals"]["feedback_already_responded"] == 1
        assert data_range["totals"]["distinct_visitor_ids"] == 2  # v_iso_2, v_iso_3

        # 3. Start only: >= t_mid
        mid_str = t_mid.isoformat() + "Z"
        res_start = client.get(f"/api/analytics/dashboard?start={mid_str}")
        assert res_start.status_code == 200
        data_start = res_start.json()
        assert data_start["totals"]["feedback_already_responded"] == 1

        # 4. End only: < t_start
        res_end = client.get(f"/api/analytics/dashboard?end={start_str}")
        assert res_end.status_code == 200

        # 5. Invalid date string returns 400
        res_inv = client.get("/api/analytics/dashboard?start=not-a-date")
        assert res_inv.status_code == 400
        assert "Invalid start date format" in res_inv.json()["detail"]

        # 6. Reversed range (start >= end) returns 400
        res_rev = client.get(f"/api/analytics/dashboard?start={end_str}&end={start_str}")
        assert res_rev.status_code == 400
        assert "start must be earlier than end" in res_rev.json()["detail"]

        # 7. Naive datetime strings without 'Z' or offset are treated as UTC
        res_naive = client.get(f"/api/analytics/dashboard?start={t_start.isoformat()}&end={t_end.isoformat()}")
        assert res_naive.status_code == 200
        data_naive = res_naive.json()
        assert data_naive["totals"]["page_views"] == 2
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        cleanup_db = SessionLocal()
        try:
            if event_ids:
                cleanup_db.query(AnalyticsEvent).filter(AnalyticsEvent.id.in_(event_ids)).delete(synchronize_session=False)
            if owner_created and owner_id:
                cleanup_db.query(User).filter(User.id == owner_id).delete()
            cleanup_db.commit()
        finally:
            cleanup_db.close()


def test_discover_search_dashboard_range_filtering():
    """Discover search totals and zero-result ratio respect date-range filters."""
    db = SessionLocal()
    owner = db.query(User).filter(User.username == "BistaDinesh03").first()
    owner_created = False
    if not owner:
        owner = User(github_id=999999998, username="BistaDinesh03")
        db.add(owner)
        db.commit()
        db.refresh(owner)
        owner_created = True
    owner_id = owner.id

    now = datetime.utcnow()
    t_old = now - timedelta(days=10)
    t_in_1 = now - timedelta(days=3)
    t_in_2 = now - timedelta(days=2)
    t_end = now - timedelta(days=1)

    events = [
        AnalyticsEvent(event_name="discover_search_completed", visitor_id="vs1", created_at=t_old),
        AnalyticsEvent(event_name="discover_search_completed", visitor_id="vs2", created_at=t_in_1),
        AnalyticsEvent(event_name="discover_search_completed", visitor_id="vs3", created_at=t_in_2),
        AnalyticsEvent(event_name="discover_search_zero_results", visitor_id="vs3", created_at=t_in_2),
    ]
    db.add_all(events)
    db.commit()
    event_ids = [e.id for e in events]
    db.close()

    db2 = SessionLocal()
    owner_obj = db2.query(User).filter(User.id == owner_id).first()
    app.dependency_overrides[get_current_user] = lambda: owner_obj

    try:
        client = TestClient(app)
        start_str = (now - timedelta(days=4)).isoformat() + "Z"
        end_str = t_end.isoformat() + "Z"
        res = client.get(f"/api/analytics/dashboard?start={start_str}&end={end_str}")
        assert res.status_code == 200
        data = res.json()
        assert data["totals"]["discover_search_completed"] == 2
        assert data["totals"]["discover_search_zero_results"] == 1
        assert data["event_ratios"]["discover_search_zero_results_per_discover_search_completed"] == "50.0%"

        empty_end = (now - timedelta(days=11)).isoformat() + "Z"
        res_empty = client.get(f"/api/analytics/dashboard?end={empty_end}")
        assert res_empty.status_code == 200
        data_empty = res_empty.json()
        assert data_empty["totals"]["discover_search_completed"] == 0
        assert data_empty["totals"]["discover_search_zero_results"] == 0
        assert data_empty["event_ratios"]["discover_search_zero_results_per_discover_search_completed"] is None
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        db2.close()
        cleanup_db = SessionLocal()
        try:
            cleanup_db.query(AnalyticsEvent).filter(AnalyticsEvent.id.in_(event_ids)).delete(synchronize_session=False)
            if owner_created:
                cleanup_db.query(User).filter(User.id == owner_id).delete()
            cleanup_db.commit()
        finally:
            cleanup_db.close()
