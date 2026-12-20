"""Server-stamped early auth state on served pages.

An authenticated visitor returning to Critique used to see the Login button
until the browser's /auth/check round-trip resolved. The server now stamps a
``data-auth="in"`` hint plus its two CSS rules into ``<head>`` whenever the
session cookie's signature and age verify, so the correct header is part of
the first paint instead of a later swap.

The rules these tests hold the stamping to:

* it fires only for a valid session cookie -- missing, tampered or expired
  cookies must never produce it, because a failed check must not end up
  showing authenticated UI;
* it lands inside ``<head>``, before the header markup it styles, or it would
  be a race rather than a fix;
* it is presentation only: the token is never echoed into the page and no
  other response body content changes;
* it covers every page served through the frontend routes -- including the
  results page -- without modifying that page's own file;
* its pages are never cacheable (``private, no-store`` + ``Vary: Cookie``),
  because the body varies with the session cookie and no cache may replay
  one visitor's header to another.

The stamp deliberately skips the database (signature + age only): it is a
first-paint hint, and the browser's DB-backed /auth/check stays authoritative.
"""

import secrets
import uuid
from pathlib import Path

import pytest
from app import auth as auth_module
from app.auth import create_session_token, session_cookie_is_valid
from app.database import SessionLocal
from app.main import app
from app.models import Project, User, UserSession
from fastapi.testclient import TestClient
from starlette.requests import Request

PAGES = ["/", "/discover", "/my-projects", "/project/1", "/project/1/results"]

STAMP = 'data-auth="in"'
LOGIN_RULE = 'html[data-auth="in"] #login-btn{display:none}'
LOGOUT_RULE = 'html[data-auth="in"] #logout-btn{display:inline-flex}'

SHARED_CSS = Path(__file__).resolve().parent.parent.parent / "static" / "shared.css"
_CREATED_USER_IDS = []


def _new_session_token():
    """Create a DB-backed session for a fresh user, cleaned up after module."""
    with SessionLocal() as db:
        identifier = uuid.uuid4().hex
        user = User(
            username=f"early_auth_{identifier}",
            email=f"early_auth_{identifier}@example.com",
        )
        db.add(user)
        db.commit()
        _CREATED_USER_IDS.append(user.id)
        return create_session_token(db, user.id)


@pytest.fixture(scope="module", autouse=True)
def existing_project_for_page_checks():
    """These 200/auth-state checks require a real project, not a missing shell.

    Remove any rows created for this module once it finishes so the shared
    session database is not left with a stray Project id=1 for later tests.
    A project that already existed is left untouched.
    """
    created_owner_id = None
    with SessionLocal() as db:
        if db.get(Project, 1) is None:
            owner = User(username=f"synthetic-auth-page-{uuid.uuid4().hex[:12]}")
            db.add(owner)
            db.flush()
            created_owner_id = owner.id
            db.add(Project(id=1, title="Synthetic auth page", owner_id=owner.id))
            db.commit()
    yield
    with SessionLocal() as db:
        if created_owner_id is not None:
            db.query(Project).filter(Project.id == 1).delete()
            db.query(User).filter(User.id == created_owner_id).delete()
        if _CREATED_USER_IDS:
            db.query(UserSession).filter(
                UserSession.user_id.in_(_CREATED_USER_IDS)
            ).delete(synchronize_session=False)
            db.query(User).filter(
                User.id.in_(_CREATED_USER_IDS)
            ).delete(synchronize_session=False)
        db.commit()


def get_page(path, token=None):
    """Fresh client per request so cookies never leak between calls."""
    client = TestClient(app)
    if token is not None:
        client.cookies.set("critique_session", token)
    response = client.get(path)
    assert response.status_code == 200, f"{path}: {response.status_code}"
    return response.text


def _client(token=None):
    """A fresh client with an optional session cookie (never shared state)."""
    client = TestClient(app)
    if token is not None:
        client.cookies.set("critique_session", token)
    return client


def cookie_request(value=None):
    """A minimal ASGI request carrying an optional session cookie."""
    headers = []
    if value is not None:
        headers.append((b"cookie", f"critique_session={value}".encode()))
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers})


def test_anonymous_pages_carry_no_auth_stamp():
    for path in PAGES:
        assert STAMP not in get_page(path), f"anonymous {path} was stamped"


def test_tampered_cookie_is_ignored():
    assert STAMP not in get_page("/", token="not-a-session-token")


def test_stamp_never_echoes_the_token():
    token = _new_session_token()
    html = get_page("/", token=token)
    assert token not in html, "the session token must not leak into the page"


def test_validity_helper_requires_signature_and_freshness():
    token = _new_session_token()
    assert session_cookie_is_valid(cookie_request(token)) is True
    assert session_cookie_is_valid(cookie_request()) is False
    assert session_cookie_is_valid(cookie_request("garbage")) is False
    # Same age window get_current_user enforces; a negative max age expires
    # anything issued, which is how the expiry branch is exercised without
    # waiting a week.
    assert session_cookie_is_valid(cookie_request(token), max_age=-1) is False


def test_stamp_styles_both_auth_buttons():
    html = get_page("/", token=_new_session_token())
    assert LOGIN_RULE in html
    assert LOGOUT_RULE in html
    # The shared default that keeps anonymous visitors on the logged-out
    # header even before any script runs.
    shared_css = SHARED_CSS.read_text(encoding="utf-8")
    assert "#logout-btn" in shared_css and "display: none" in shared_css


def _stamp_precedes_header(html):
    return (
        html.index(STAMP) < html.index("</head>") < html.index("<header")
    )


def test_valid_session_stamps_every_page_before_its_header():
    token = _new_session_token()
    for path in PAGES:
        html = get_page(path, token=token)
        assert STAMP in html, f"authenticated {path} was not stamped"
        assert _stamp_precedes_header(html), f"stamp races the header on {path}"


# A correctly signed token can name a SID with no database row; the test
# exercises the "valid signature, unknown session" split.
def _signed_unknown_session_token():
    return auth_module.serializer.dumps({"sid": secrets.token_urlsafe(32)})


def test_signed_token_for_an_unknown_session_grants_only_the_presentation_stamp():
    """Signature + age may stamp first paint; authorization still says no.

    The stamp is a hint without a payload: the token and its SID never enter
    the page, /auth/check keeps answering with its existing 401 for a session
    the database does not have, and a protected endpoint refuses the very same
    cookie outright.
    """
    token = _signed_unknown_session_token()

    html = get_page("/", token=token)
    assert STAMP in html, "a correctly signed cookie may stamp first paint"
    assert token not in html, "the session token must not leak into the page"

    client = _client(token)
    check = client.get("/auth/check")
    assert check.status_code == 401
    assert check.json() == {"detail": "Invalid or expired session"}

    protected = client.get("/api/projects/my/list")
    assert protected.status_code == 401
    assert protected.json() == {"detail": "Invalid or expired session"}


def test_a_token_altered_without_resigning_is_rejected_everywhere():
    """Payload edit and signature edit both fail closed, page included."""
    token = _new_session_token()
    payload, signature = token.rsplit(".", 1)

    def flip_first_char(segment):
        replacement = "A" if segment[0] != "A" else "B"
        return replacement + segment[1:]

    tampered_tokens = [
        flip_first_char(payload) + "." + signature,  # contents altered
        payload + "." + flip_first_char(signature),  # HMAC altered
    ]
    for tampered in tampered_tokens:
        assert tampered != token
        assert session_cookie_is_valid(cookie_request(tampered)) is False
        assert STAMP not in get_page("/", token=tampered), (
            "an unresigned token must never be stamped into the page"
        )


def test_pages_opt_out_of_caching_because_their_body_varies_by_cookie():
    """Every stamped-capable page: private, no-store, Vary: Cookie."""
    token = _new_session_token()
    for path in PAGES:
        for candidate in (None, token):
            response = _client(candidate).get(path)
            assert response.status_code == 200, path
            assert response.headers["cache-control"] == "private, no-store", path
            assert response.headers["vary"] == "Cookie", path


def test_cache_headers_match_asset_mutability():
    """Scripts and styles revalidate; images keep their one-day cache."""
    client = _client()

    for path in ("/static/shared.css", "/static/ui.js"):
        static = client.get(path)
        assert static.status_code == 200, path
        assert static.headers["cache-control"] == "no-cache", path
        assert "vary" not in static.headers

    image = client.get("/static/logo.png")
    assert image.status_code == 200
    assert image.headers["cache-control"] == "public, max-age=86400"
    assert "vary" not in image.headers

    listing = client.get("/api/projects/")
    assert listing.status_code == 200
    assert "cache-control" not in listing.headers
    assert "vary" not in listing.headers

    check = client.get("/auth/check")
    assert check.status_code == 401
    assert "cache-control" not in check.headers
    assert "vary" not in check.headers
