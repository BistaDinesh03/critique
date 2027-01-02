"""Tests for the same-origin SSRF-safe /api/projects/{id}/screenshot proxy."""

import socket

import httpx
from fastapi.testclient import TestClient

from app import routes_projects
from app.database import SessionLocal
from app.main import app
from app.models import Project, User


def _seed_project(image_url: str) -> int:
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == "ss_proxy_user").first()
        if not user:
            user = User(github_id=955001, username="ss_proxy_user")
            db.add(user)
            db.commit()
            db.refresh(user)
        project = Project(title="Proxy App", description="Desc", image_url=image_url, owner_id=user.id)
        db.add(project)
        db.commit()
        db.refresh(project)
        return project.id
    finally:
        db.close()


def _public_dns(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
    )


def test_screenshot_proxy_serves_and_caches_valid_image(monkeypatch):
    routes_projects._SCREENSHOT_CACHE.clear()
    _public_dns(monkeypatch)
    pid = _seed_project("https://cdn.example.com/shot.png")
    calls = {"n": 0}

    class _FakeResp:
        status_code = 200
        headers = {"content-type": "image/png"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield b"\x89PNG\r\n\x1a\n"

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, **kwargs):
            calls["n"] += 1
            assert "93.184.216.34" in url
            assert kwargs.get("headers", {}).get("Host") == "cdn.example.com"
            assert kwargs.get("extensions", {}).get("sni_hostname") == "cdn.example.com"
            return _FakeResp()

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    client = TestClient(app)

    r1 = client.get(f"/api/projects/{pid}/screenshot")
    assert r1.status_code == 200
    assert r1.headers["content-type"] == "image/png"
    assert "max-age=86400" in r1.headers["cache-control"]
    assert r1.content == b"\x89PNG\r\n\x1a\n"
    assert calls["n"] == 1

    r2 = client.get(f"/api/projects/{pid}/screenshot")
    assert r2.status_code == 200
    assert calls["n"] == 1


def test_screenshot_proxy_rejects_http_and_non_image_and_oversize_and_timeout(monkeypatch):
    routes_projects._SCREENSHOT_CACHE.clear()
    _public_dns(monkeypatch)
    client = TestClient(app)

    pid_http = _seed_project("http://cdn.example.com/shot.png")
    assert client.get(f"/api/projects/{pid_http}/screenshot").status_code == 404

    class _HtmlResp:
        status_code = 200
        headers = {"content-type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield b"<html>nope</html>"

    class _HugeResp:
        status_code = 200
        headers = {"content-type": "image/png"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield b"x" * (routes_projects._SCREENSHOT_MAX_BYTES + 1)

    def _make_client(resp_obj=None, exc=None):
        class _C:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def stream(self, method, url, **kwargs):
                if exc:
                    raise exc
                return resp_obj

        return _C

    pid_html = _seed_project("https://cdn.example.com/html.png")
    monkeypatch.setattr(httpx, "Client", _make_client(resp_obj=_HtmlResp()))
    assert client.get(f"/api/projects/{pid_html}/screenshot").status_code == 404

    class _SvgResp(_HtmlResp):
        headers = {"content-type": "image/svg+xml"}

    pid_svg = _seed_project("https://cdn.example.com/xss.svg")
    monkeypatch.setattr(httpx, "Client", _make_client(resp_obj=_SvgResp()))
    assert client.get(f"/api/projects/{pid_svg}/screenshot").status_code == 404

    pid_huge = _seed_project("https://cdn.example.com/huge.png")
    monkeypatch.setattr(httpx, "Client", _make_client(resp_obj=_HugeResp()))
    assert client.get(f"/api/projects/{pid_huge}/screenshot").status_code == 404

    pid_timeout = _seed_project("https://cdn.example.com/slow.png")
    monkeypatch.setattr(httpx, "Client", _make_client(exc=httpx.ReadTimeout("slow")))
    assert client.get(f"/api/projects/{pid_timeout}/screenshot").status_code == 404


def test_screenshot_proxy_blocks_redirect_to_private_ip(monkeypatch):
    routes_projects._SCREENSHOT_CACHE.clear()
    pid = _seed_project("https://cdn.example.com/redir.png")

    def _dns(host, port):
        if host == "127.0.0.1" or host == "internal.local":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _dns)

    class _RedirResp:
        status_code = 302
        headers = {"location": "https://internal.local/secret.png"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _C:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, method, url, **kwargs):
            return _RedirResp()

    monkeypatch.setattr(httpx, "Client", _C)
    client = TestClient(app)
    assert client.get(f"/api/projects/{pid}/screenshot").status_code == 404
