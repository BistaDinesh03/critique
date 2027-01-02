import httpx
import logging
import re
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from itsdangerous import URLSafeTimedSerializer, BadData, BadSignature, SignatureExpired
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.config import settings
from app.database import get_db
from app.models import User, UserSession
from app.analytics import (
    get_or_create_visitor_id,
    link_visitor_to_user,
    set_visitor_cookie,
    track_event,
)
from app.csrf import CSRF_COOKIE_NAME, generate_csrf_token, set_csrf_cookie, require_csrf
from app.rate_limit import rate_limit
from app.ip_hash import hash_ip as _shared_hash_ip
from app.client_ip import get_client_ip
import hashlib
import hmac
import html
import secrets
from urllib.parse import parse_qs
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Optional
from pydantic import BaseModel, Field
from app.models import EmailLoginToken
from app.email import send_login_link, send_verification_link

router = APIRouter(prefix="/auth", tags=["auth"])

# --- Server-side auth analytics -------------------------------------------
# These events are the authoritative record of a completed sign-in. Client
# events such as ``login_success`` remain for historical continuity, but they
# only fire on draft-resume flows; the server records every successful login
# regardless of where the browser goes afterwards. Events carry only the
# anonymous visitor cookie and the internal user id -- never an email address,
# token, IP address, or other authentication material.
def _track_auth_event(db: Session, event_name: str, visitor_id: str, user_id: int = None) -> bool:
    """Record an auth event without ever letting analytics break sign-in."""
    try:
        return track_event(
            db=db,
            event_name=event_name,
            visitor_id=visitor_id,
            user_id=user_id,
        )
    except Exception:
        return False


def _email_link_error_response(
    db: Session,
    event_name: str,
    visitor_id: str,
) -> RedirectResponse:
    """Redirect to the friendly error page after recording what happened."""
    _track_auth_event(db, event_name, visitor_id)
    response = RedirectResponse("/?error=email_link")
    set_visitor_cookie(response, visitor_id)
    return response


def _consume_email_token(db: Session, token_hash: str, now: datetime, purpose: str = "login"):
    """Atomically mark a token used and return its row, if valid for ``purpose``.

    Purpose is part of the claim: a notification-verification token can never
    sign anyone in, and a login token can never verify a notification address.
    """
    from sqlalchemy import update as sa_update

    stmt = (
        sa_update(EmailLoginToken)
        .where(EmailLoginToken.token_hash == token_hash)
        .where(EmailLoginToken.purpose == purpose)
        .where(EmailLoginToken.used_at.is_(None))
        .where(EmailLoginToken.expires_at > now)
        .values(used_at=now)
        .returning(
            EmailLoginToken.id,
            EmailLoginToken.email,
            EmailLoginToken.return_to,
            EmailLoginToken.purpose,
            EmailLoginToken.user_id,
        )
    )
    return db.execute(stmt).first()


# --- Per-email cooldown for magic-link requests ---
# Separate from the IP-based rate limiter in app/rate_limit.py.
# Keyed on normalized email to prevent one IP from spamming a single inbox
# and to prevent a single email from being bombed from many IPs.
# The endpoint is unauthenticated, so the map must stay bounded the same way
# the general rate limiter was bounded in #48: expired entries are swept
# periodically and a hard cap with LRU eviction bounds memory when new
# addresses arrive faster than their 60-second windows expire.
_EMAIL_COOLDOWN: OrderedDict[str, float] = OrderedDict()
_EMAIL_COOLDOWN_SECONDS = 60
_EMAIL_COOLDOWN_SWEEP_INTERVAL = 100
_EMAIL_COOLDOWN_MAX_TRACKED_KEYS = 10_000
_email_cooldown_calls = 0


def _sweep_expired_email_cooldown(now: float) -> None:
    """Drop entries whose cooldown window has fully elapsed."""
    expired = [
        email
        for email, last in _EMAIL_COOLDOWN.items()
        if now - last >= _EMAIL_COOLDOWN_SECONDS
    ]
    for email in expired:
        del _EMAIL_COOLDOWN[email]


def _email_cooldown_check_and_set(normalized_email: str) -> bool:
    """Return True if a cooldown is active (block request).

    Otherwise record the request time and return False (allow).
    """
    global _email_cooldown_calls
    _email_cooldown_calls += 1
    now = time.time()
    if _email_cooldown_calls % _EMAIL_COOLDOWN_SWEEP_INTERVAL == 0:
        _sweep_expired_email_cooldown(now)

    last = _EMAIL_COOLDOWN.get(normalized_email)
    if last is not None and (now - last) < _EMAIL_COOLDOWN_SECONDS:
        return True
    if (
        normalized_email not in _EMAIL_COOLDOWN
        and len(_EMAIL_COOLDOWN) >= _EMAIL_COOLDOWN_MAX_TRACKED_KEYS
    ):
        _EMAIL_COOLDOWN.popitem(last=False)
    _EMAIL_COOLDOWN[normalized_email] = now
    _EMAIL_COOLDOWN.move_to_end(normalized_email)
    return False


def _clear_email_cooldown(normalized_email: str) -> None:
    """Clear cooldown entry for an address when email send failed (fixes #314)."""
    _EMAIL_COOLDOWN.pop(normalized_email, None)


serializer = URLSafeTimedSerializer(settings.SECRET_KEY, salt="session_v2")

SESSION_COOKIE_NAME = "critique_session"
SESSION_ID_BYTES = 32
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")
SESSION_RETENTION = timedelta(days=7)
SESSION_CLEANUP_BATCH_SIZE = 500


def _as_utc(value: datetime) -> datetime:
    """Normalize a database or caller timestamp to timezone-aware UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _hash_session_id(sid: str) -> str:
    return hashlib.sha256(sid.encode("utf-8")).hexdigest()


def _is_valid_session_id(sid) -> bool:
    return isinstance(sid, str) and SESSION_ID_PATTERN.fullmatch(sid) is not None


def cleanup_stale_sessions(
    db: Session,
    *,
    now: Optional[datetime] = None,
    retention: timedelta = SESSION_RETENTION,
    limit: int = SESSION_CLEANUP_BATCH_SIZE,
) -> int:
    """Delete one bounded batch of old revoked/expired session rows.

    Rows are retained for ``retention`` after they expire or are revoked so
    operational history stays available briefly. Active unexpired rows are
    never selected. The caller supplies the database session; the delete is
    committed as its own transaction and rolled back and re-raised on error.
    The batch is always capped at ``SESSION_CLEANUP_BATCH_SIZE`` (500).
    """
    current = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    cutoff = current - retention
    try:
        bounded = max(1, min(int(limit), SESSION_CLEANUP_BATCH_SIZE))
    except (TypeError, ValueError):
        bounded = SESSION_CLEANUP_BATCH_SIZE
    try:
        stale_ids = [
            row_id
            for (row_id,) in db.query(UserSession.id)
            .filter(
                or_(
                    and_(
                        UserSession.revoked_at.is_(None),
                        UserSession.expires_at <= cutoff,
                    ),
                    and_(
                        UserSession.revoked_at.is_not(None),
                        UserSession.revoked_at <= cutoff,
                    ),
                )
            )
            .order_by(UserSession.id)
            .limit(bounded)
            .all()
        ]
        deleted = 0
        if stale_ids:
            deleted = db.query(UserSession).filter(
                UserSession.id.in_(stale_ids)
            ).delete(synchronize_session=False)
        db.commit()
        return int(deleted or 0)
    except Exception:
        db.rollback()
        raise


def create_session_token(
    db: Session,
    user_id: int,
    *,
    now: Optional[datetime] = None,
) -> str:
    """Create and commit a server-side session, then return its signed cookie.

    The raw random SID is returned only inside the signed token; only its
    SHA-256 digest is stored. The commit happens before this returns, so callers
    can never issue a cookie for an uncommitted or failed session row. Stale
    session cleanup runs best-effort afterwards and cannot affect sign-in.
    """
    sid = secrets.token_urlsafe(SESSION_ID_BYTES)
    created_at = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    expires_at = created_at + timedelta(seconds=settings.SESSION_COOKIE_MAX_AGE)
    row = UserSession(
        user_id=user_id,
        session_id_hash=_hash_session_id(sid),
        created_at=created_at,
        expires_at=expires_at,
        revoked_at=None,
    )
    try:
        db.add(row)
        db.commit()
    except Exception:
        db.rollback()
        raise

    try:
        cleanup_stale_sessions(db, now=created_at)
    except Exception:
        logging.getLogger(__name__).warning("Stale session cleanup failed")

    return serializer.dumps({"sid": sid})


def _set_session_cookies(response: Response, session_token: str, csrf_token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session_token,
        httponly=True,
        max_age=settings.SESSION_COOKIE_MAX_AGE,
        samesite="lax",
        secure=settings.SESSION_COOKIE_SECURE,
    )
    set_csrf_cookie(response, csrf_token)


def _clear_session_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE_NAME)
    response.delete_cookie(CSRF_COOKIE_NAME)


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Return the authenticated user, or raise 401 for any invalid session."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        data = serializer.loads(token, max_age=settings.SESSION_COOKIE_MAX_AGE)
    except (BadData, ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Invalid or expired session")

    if not isinstance(data, dict):
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    sid = data.get("sid")
    if not _is_valid_session_id(sid):
        raise HTTPException(status_code=401, detail="Invalid or expired session")

    row = (
        db.query(User, UserSession)
        .join(UserSession, UserSession.user_id == User.id)
        .filter(
            UserSession.session_id_hash == _hash_session_id(sid),
            UserSession.revoked_at.is_(None),
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    user, user_session = row
    expires_at = user_session.expires_at
    if expires_at is None or _as_utc(expires_at) <= datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    return user


def get_current_user_optional(request: Request, db: Session = Depends(get_db)):
    """Dependency that returns the current user if authenticated, else None.

    Only an authentication failure resolves to None; database failures and
    other server errors are not swallowed.
    """
    try:
        return get_current_user(request, db)
    except HTTPException as exc:
        if exc.status_code == 401:
            return None
        raise


def session_cookie_is_valid(request: Request, max_age: Optional[int] = None) -> bool:
    """Cheap early-paint session probe; never use it for authorization.

    Verifies the cookie's signature and age only -- no database lookup. A
    revoked, expired, or unknown server-side session can therefore receive the
    cosmetic first-paint header stamp until the authoritative DB-backed
    /auth/check settles the header state. The configured session lifetime is
    used unless an explicit max_age is given.
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return False
    if max_age is None:
        max_age = settings.SESSION_COOKIE_MAX_AGE
    try:
        serializer.loads(token, max_age=max_age)
        return True
    except (BadData, ValueError, TypeError):
        return False


RETURN_TO_COOKIE_NAME = "critique_return_to"


def _is_safe_return_path(path: str) -> bool:
    """Return True if path is a safe same-origin relative path.

    The value ends up in a ``Location`` header, so anything a browser could
    interpret as another origin, a scheme, or a header/line break is rejected:
    control characters, whitespace, backslashes, protocol-relative URLs and
    explicit schemes. Percent-encoded characters stay allowed.
    """
    if not path or not isinstance(path, str):
        return False
    # Cap length to prevent abuse
    if len(path) > 500:
        return False
    # Must start with "/" (relative to origin), but never "//" or "/\".
    if not path.startswith("/"):
        return False
    if path.startswith("//"):
        return False
    # Reject anything containing a scheme separator or a backslash trick
    # ("/\evil.com", "\/evil.com").
    if "://" in path or "\\" in path:
        return False
    for ch in path:
        code = ord(ch)
        # URL parsers may strip controls before interpreting a redirect
        # target, so reject C0 and C1 controls plus any Unicode whitespace:
        # they are malformed here and can be used for header splitting.
        if code < 0x20 or 0x7F <= code <= 0x9F or ch.isspace():
            return False
    return True


# ---------------------------------------------------------------------------
# GitHub OAuth `state` (login CSRF protection)
#
# The state is generated at initiation, sent to GitHub, and its signed twin is
# kept in an httponly cookie that only this browser holds. The callback accepts
# a state only if that cookie proves we issued it (signature + age) and the
# query value matches it exactly. The accepted state is then dropped from the
# cookie, so it is single-use. No state value is ever logged.
# ---------------------------------------------------------------------------

OAUTH_STATE_COOKIE_NAME = "critique_oauth_state"
OAUTH_STATE_MAX_AGE = 600  # seconds; mirrors the return_to cookie lifetime
OAUTH_STATE_MAX_PENDING = 3  # newest-first cap on in-flight attempts per browser

# Separate salt from the session serializer: a state can never be replayed as
# a session token (or vice versa), and neither can be forged without SECRET_KEY.
oauth_state_serializer = URLSafeTimedSerializer(settings.SECRET_KEY, salt="oauth_state")


def _generate_oauth_state() -> str:
    """Cryptographically random, URL-safe state value."""
    return secrets.token_urlsafe(32)


def _sign_pending_states(states: list) -> str:
    """Serialize the browser's pending states into a signed cookie value."""
    return oauth_state_serializer.dumps({"states": list(states)})


def _load_pending_states(raw: Optional[str]) -> list:
    """Return this browser's pending states, or [] if the cookie is absent,
    expired, malformed, or signed by someone who is not us."""
    if not raw:
        return []
    try:
        data = oauth_state_serializer.loads(raw, max_age=OAUTH_STATE_MAX_AGE)
    except (BadSignature, SignatureExpired, ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    states = data.get("states")
    if not isinstance(states, list):
        return []
    return [s for s in states if isinstance(s, str) and s and len(s) <= 128]


def _state_is_valid(pending: list, state: Optional[str]) -> bool:
    """True only if `state` is one of this browser's server-issued pending states.

    Comparison is constant time; non-ASCII input is rejected before comparing
    (hmac.compare_digest rejects non-ASCII strings).
    """
    if not state or not state.isascii():
        return False
    return any(hmac.compare_digest(candidate, state) for candidate in pending)


def _set_pending_states_cookie(response, pending: list) -> None:
    """Persist the remaining pending states, or clear the cookie when empty."""
    if pending:
        response.set_cookie(
            OAUTH_STATE_COOKIE_NAME,
            _sign_pending_states(pending),
            max_age=OAUTH_STATE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=settings.SESSION_COOKIE_SECURE,
        )
    else:
        response.delete_cookie(OAUTH_STATE_COOKIE_NAME)


@router.get("/login")
def github_login(
    request: Request,
    return_to: str = None,
    _: None = Depends(rate_limit("auth")),
):
    """Redirect to GitHub OAuth with a per-browser, single-use state."""
    state = _generate_oauth_state()
    pending = _load_pending_states(request.cookies.get(OAUTH_STATE_COOKIE_NAME))
    # Newest attempt first; earlier in-flight attempts in this browser stay
    # valid so opening login in two tabs does not break the first one.
    pending = [state] + [s for s in pending if s != state]
    pending = pending[:OAUTH_STATE_MAX_PENDING]

    github_auth_url = (
        "https://github.com/login/oauth/authorize"
        f"?client_id={settings.GITHUB_CLIENT_ID}"
        f"&redirect_uri={settings.GITHUB_REDIRECT_URI}"
        "&scope=read:user+user:email"
        f"&state={state}"
    )
    response = RedirectResponse(github_auth_url)
    _set_pending_states_cookie(response, pending)
    if return_to and _is_safe_return_path(return_to):
        response.set_cookie(
            RETURN_TO_COOKIE_NAME,
            return_to,
            max_age=600,  # 10 minutes
            httponly=True,
            samesite="lax",
            secure=settings.SESSION_COOKIE_SECURE,
        )
    return response


# Indicator appended to the homepage URL when the visitor cancels on GitHub's
# consent screen. There is no flash-message system, so the callback reports the
# outcome through the query string and the homepage turns it into a banner.
AUTH_CANCELLED_INDICATOR = "/?auth=cancelled"
AUTH_EXPIRED_INDICATOR = "/?auth=expired"


def _oauth_expired_response() -> RedirectResponse:
    """Friendly outcome for an expired, invalid, or replayed OAuth state."""
    response = RedirectResponse(AUTH_EXPIRED_INDICATOR, status_code=302)
    response.delete_cookie(RETURN_TO_COOKIE_NAME)
    response.delete_cookie(OAUTH_STATE_COOKIE_NAME)
    return response


def _oauth_cancelled_response(remaining: list) -> RedirectResponse:
    """Friendly outcome for a GitHub OAuth attempt the visitor did not complete.

    Pressing "Cancel" on GitHub's consent screen is a normal user action, not a
    failure of ours, so this is not an error response. Two bookkeeping steps
    still have to happen, exactly as on the failure path:

    * the accepted state is consumed, so the browser is not left holding an
      in-flight attempt it can never finish (and which would otherwise linger
      for the rest of its ten-minute life);
    * ``critique_return_to`` is cleared, so a later, unrelated login does not
      suddenly bounce the visitor back to a page they asked for before they
      changed their mind.

    The target is a fixed literal, so no open-redirect validation is involved.
    """
    response = RedirectResponse(AUTH_CANCELLED_INDICATOR)
    response.delete_cookie(RETURN_TO_COOKIE_NAME)
    _set_pending_states_cookie(response, remaining)
    return response


def _pick_verified_github_email(payload) -> Optional[str]:
    """Choose a verified address from a GET /user/emails payload, or None.

    GitHub's ``/user`` profile email is only the *public* address and says
    nothing about verification, so it is never used. The emails endpoint
    reports a ``verified`` flag per address (and returns placeholders for
    unverified enterprise addresses); only ``verified is True`` entries are
    eligible, preferring the primary address. Anything else -- a non-list
    payload, a dict, malformed entries -- yields None.
    """
    if not isinstance(payload, list):
        return None
    verified: list[tuple[bool, str]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        if entry.get("verified") is not True:
            continue
        addr = _normalize_email(str(entry.get("email") or ""))
        if not _is_plausible_email(addr):
            continue
        verified.append((bool(entry.get("primary")), addr))
    if not verified:
        return None
    for is_primary, addr in verified:
        if is_primary:
            return addr
    return verified[0][1]


def _apply_github_verified_email(db: Session, user: User, verified_email: Optional[str]) -> None:
    """Attach a GitHub-verified address to ``user`` without account linking.

    Rules: an address owned by a different account is silently skipped (the
    GitHub identity stays exactly as it was -- no linking, no takeover); an
    existing *verified* address is never overwritten here; an existing
    unverified or missing address may be replaced by the verified one.
    Failures (races on the unique email column) leave the account untouched.
    """
    if not verified_email:
        return
    current = (user.email or "").strip().lower()
    if current == verified_email:
        if user.email_verified_at is None:
            user.email_verified_at = datetime.now(timezone.utc)
            try:
                db.commit()
            except Exception:
                # Best-effort only: email capture must never break sign-in.
                db.rollback()
        return
    if user.email_verified_at is not None:
        return
    owner = db.query(User).filter(User.email == verified_email, User.id != user.id).first()
    if owner is not None:
        return
    user.email = verified_email
    user.email_verified_at = datetime.now(timezone.utc)
    try:
        db.commit()
    except Exception:
        # Best-effort only: email capture must never break sign-in.
        db.rollback()
        try:
            db.refresh(user)
        except Exception:
            pass


@router.get("/callback")
async def github_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    _: None = Depends(rate_limit("auth")),
):
    """Handle GitHub OAuth callback, validating state, and create session.

    GitHub sends the browser back in one of two shapes: ``?code=...&state=...``
    when the visitor authorises the app, and ``?error=access_denied&state=...``
    with no ``code`` when they press Cancel. Both carry the state we issued, so
    both are gated on it before anything else happens.
    """
    # Validate state before contacting GitHub: missing, unknown, expired,
    # forged, or replayed states are rejected outright.
    pending = _load_pending_states(request.cookies.get(OAUTH_STATE_COOKIE_NAME))
    if not _state_is_valid(pending, state):
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            return _oauth_expired_response()
        raise HTTPException(status_code=400, detail="Invalid or missing OAuth state")

    # Single-use: this state is dropped from the browser's pending list on the
    # response we are about to return, success or failure.
    remaining = [s for s in pending if not hmac.compare_digest(s, state)]

    # Cancellation (or any other outcome GitHub reports through `error`), and
    # the no-code-at-all case, never reach the token exchange. Handling them
    # here keeps the visitor out of a framework-generated 422 validation blob.
    # No session is issued on this path, so nothing about it can authenticate
    # anyone.
    if error or not code:
        return _oauth_cancelled_response(remaining)

    def _auth_failed():
        failure = JSONResponse(
            status_code=400, content={"detail": "GitHub authentication failed"}
        )
        _set_pending_states_cookie(failure, remaining)
        return failure

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            token_response = await client.post(
                "https://github.com/login/oauth/access_token",
                json={
                    "client_id": settings.GITHUB_CLIENT_ID,
                    "client_secret": settings.GITHUB_CLIENT_SECRET,
                    "code": code,
                    "redirect_uri": settings.GITHUB_REDIRECT_URI,
                },
                headers={"Accept": "application/json"},
            )
            token_data = token_response.json()
            if not isinstance(token_data, dict):
                return _auth_failed()
            access_token = token_data.get("access_token")
            if not access_token:
                return _auth_failed()

            user_response = await client.get(
                "https://api.github.com/user",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            github_user = user_response.json()
            if not isinstance(github_user, dict) or "id" not in github_user:
                return _auth_failed()

            # Best-effort verified-email capture (scope: user:email). Failure
            # here must never fail sign-in: it is isolated in its own try so
            # a down or scope-less emails endpoint simply means "no email".
            verified_github_email = None
            try:
                emails_response = await client.get(
                    "https://api.github.com/user/emails",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Accept": "application/vnd.github+json",
                    },
                )
                if getattr(emails_response, "status_code", 200) == 200:
                    verified_github_email = _pick_verified_github_email(emails_response.json())
            except (httpx.RequestError, ValueError, KeyError):
                verified_github_email = None
    except (httpx.RequestError, ValueError, KeyError):
        return _auth_failed()

    user = db.query(User).filter(User.github_id == github_user["id"]).first()
    account_created = False
    if not user:
        user = User(
            github_id=github_user["id"],
            username=github_user["login"],
            avatar_url=github_user.get("avatar_url"),
        )
        db.add(user)
        try:
            db.commit()
            db.refresh(user)
            account_created = True
        except IntegrityError:
            db.rollback()
            failure = JSONResponse(
                status_code=400, content={"detail": "GitHub authentication failed"}
            )
            _set_pending_states_cookie(failure, remaining)
            return failure
    else:
        new_username = github_user.get("login")
        new_avatar_url = github_user.get("avatar_url")
        if new_username and (user.username != new_username or user.avatar_url != new_avatar_url):
            existing_conflict = (
                db.query(User)
                .filter(User.username == new_username, User.id != user.id)
                .first()
            )
            if not existing_conflict:
                user.username = new_username
            user.avatar_url = new_avatar_url
            try:
                db.commit()
                db.refresh(user)
            except IntegrityError:
                db.rollback()

    # Attach a GitHub-verified email for notifications when one is available.
    # Identity is the github_id row above; this never links to or overwrites
    # another account (see _apply_github_verified_email).
    _apply_github_verified_email(db, user, verified_github_email)

    try:
        session_token = create_session_token(db, user.id)
    except Exception:
        db.rollback()
        logging.getLogger(__name__).warning(
            "Could not create server-side session during GitHub sign-in"
        )
        failure = JSONResponse(
            status_code=500, content={"detail": "Internal server error"}
        )
        failure.delete_cookie(RETURN_TO_COOKIE_NAME)
        _set_pending_states_cookie(failure, remaining)
        return failure

    csrf_token = generate_csrf_token()
    user_id = user.id

    # Authoritative success record. Emitted for every GitHub sign-in, not just
    # the draft-resume paths that still fire the legacy client event.
    visitor_id = get_or_create_visitor_id(request)
    if account_created:
        _track_auth_event(db, "account_created", visitor_id, user_id)
    _track_auth_event(db, "login_succeeded", visitor_id, user_id)
    link_visitor_to_user(db, visitor_id, user_id)

    # Determine redirect target from safe return_to cookie
    redirect_target = "/"
    return_to = request.cookies.get(RETURN_TO_COOKIE_NAME)
    if return_to and _is_safe_return_path(return_to):
        redirect_target = return_to

    response = RedirectResponse(redirect_target)
    _set_session_cookies(response, session_token, csrf_token)
    set_visitor_cookie(response, visitor_id)
    # Clear the return_to cookie
    response.delete_cookie(RETURN_TO_COOKIE_NAME)
    # Persist consumption of the accepted state (single-use).
    _set_pending_states_cookie(response, remaining)
    return response


@router.get("/logout-confirm")
def logout_confirm_page():
    """Safe JavaScript-required explanation for non-JS logout navigation.

    GET never changes state. The visible Logout anchors point here so a click
    without JavaScript cannot look like a successful logout; with JavaScript,
    shared UI intercepts ordinary left clicks and sends the CSRF-protected
    POST to /auth/logout instead.
    """
    body = (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Log out of Critique</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;"
        "margin:0;background:#f6f6f3;color:#16181a;display:flex;min-height:100vh;"
        "align-items:center;justify-content:center;padding:24px;box-sizing:border-box}"
        "main{background:#fff;border:1px solid #ecece8;border-radius:12px;max-width:440px;"
        "width:100%;padding:32px;box-sizing:border-box}"
        "h1{font-size:24px;margin:0 0 12px}"
        "p{color:#555;line-height:1.6;margin:0 0 20px}"
        "a{color:#2563eb;font-weight:600}"
        "</style></head><body><main>"
        "<h1>JavaScript is required to log out</h1>"
        "<p>For your security, logging out needs the Logout button and JavaScript. "
        "No session was changed by opening this page.</p>"
        '<p><a href="/">Return to Critique</a></p>'
        "</main></body></html>"
    )
    return HTMLResponse(
        body,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.post("/logout")
def logout(
    request: Request,
    db: Session = Depends(get_db),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("logout")),
):
    """Revoke the matching server-side session after CSRF validation.

    The signed cookie is verified without its normal lifetime so an expired
    cookie can still revoke an existing row. Missing, malformed, legacy, or
    unknown cookies are idempotent success. Query or commit failures return
    503 and leave both auth cookies untouched.
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        sid = None
        try:
            data = serializer.loads(token)
            if isinstance(data, dict):
                sid = data.get("sid")
        except (BadData, ValueError, TypeError):
            sid = None
        if _is_valid_session_id(sid):
            try:
                row = (
                    db.query(UserSession)
                    .filter(
                        UserSession.session_id_hash == _hash_session_id(sid),
                        UserSession.revoked_at.is_(None),
                    )
                    .first()
                )
                if row is not None:
                    row.revoked_at = datetime.now(timezone.utc)
                db.commit()
            except Exception:
                db.rollback()
                logging.getLogger(__name__).warning(
                    "Logout session revocation failed"
                )
                raise HTTPException(
                    status_code=503,
                    detail="Unable to log out. Please try again.",
                )

    response = RedirectResponse("/", status_code=303)
    _clear_session_cookies(response)
    return response


@router.post("/logout-all")
def logout_all(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("logout_all")),
):
    """Revoke every active session belonging to the authenticated user."""
    try:
        now = datetime.now(timezone.utc)
        db.query(UserSession).filter(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
        ).update({UserSession.revoked_at: now}, synchronize_session=False)
        db.commit()
    except Exception:
        db.rollback()
        logging.getLogger(__name__).warning("Logout-all revocation failed")
        raise HTTPException(
            status_code=503,
            detail="Unable to log out. Please try again.",
        )

    response = RedirectResponse("/", status_code=303)
    _clear_session_cookies(response)
    return response


@router.get("/check")
def check_auth(user: User = Depends(get_current_user)):
    """Check if the current user is authenticated."""
    return {"authenticated": True, "username": user.username, "id": user.id}


@router.get("/csrf-token")
def get_csrf_token(request: Request, response: Response):
    """Return the CSRF token for the current session, setting the cookie if absent."""
    token = request.cookies.get("critique_csrf")
    if not token:
        token = generate_csrf_token()
        set_csrf_cookie(response, token)
    return {"csrf_token": token}

# ============================================================================
# Passwordless email authentication
# ============================================================================

def _normalize_email(raw: str) -> str:
    """Trim and lowercase. No Gmail dot/plus folding."""
    return (raw or "").strip().lower()


def _is_plausible_email(addr: str) -> bool:
    """Conservative format check. Not full RFC validation, by design."""
    if not addr or len(addr) > 320:
        return False
    if " " in addr or "\t" in addr or "\n" in addr:
        return False
    if addr.count("@") != 1:
        return False
    local, _, domain = addr.partition("@")
    if not local or not domain:
        return False
    if "." not in domain:
        return False
    return True


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _hash_ip(ip: str) -> str:
    """Hash an IP address using the shared keyed hashing helper."""
    return _shared_hash_ip(ip)


def _client_ip_for_hash(request: Request) -> str:
    """Return the client IP to hash for requester audit fields."""
    return get_client_ip(request)


class EmailStartRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)
    return_to: Optional[str] = None


@router.post("/email/start")
def email_start(
    payload: EmailStartRequest,
    request: Request,
    db: Session = Depends(get_db),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("email_login_start")),
):
    """Request a magic link. Always returns a generic success response."""
    normalized = _normalize_email(payload.email)

    # Per-email cooldown. Silently accept but do not send if on cooldown.
    cooldown_active = False
    if _is_plausible_email(normalized):
        cooldown_active = _email_cooldown_check_and_set(normalized)

    # Validate return_to with the existing safe-return helper.
    return_to = None
    if payload.return_to and _is_safe_return_path(payload.return_to):
        return_to = payload.return_to

    sent = False
    if _is_plausible_email(normalized) and not cooldown_active:
        raw_token = secrets.token_urlsafe(32)
        token_hash = _hash_token(raw_token)
        now = datetime.now(timezone.utc)
        expires_at = now + EMAIL_TOKEN_LIFETIME

        row = EmailLoginToken(
            email=normalized,
            token_hash=token_hash,
            created_at=now,
            expires_at=expires_at,
            used_at=None,
            requester_ip_hash=_hash_ip(_client_ip_for_hash(request)),
            return_to=return_to,
            purpose="login",
            user_id=None,
        )
        db.add(row)
        db.commit()

        # Send. Failure is swallowed intentionally; the response is identical either way.
        try:
            dispatched = send_login_link(normalized, raw_token)
            if dispatched:
                sent = True
        except Exception:
            import logging
            # Never log the address or token: only that dispatch failed.
            logging.getLogger(__name__).warning("Failed to send login link")
            _clear_email_cooldown(normalized)

    # Generic response regardless of whether email exists, is valid, or is on cooldown.
    return {"ok": True, "sent": sent}


# Phase 0 security decision, applied in Phase 2's confirmation change: email
# tokens (login and notification verification) live 24 hours from issuance,
# because link scanners/previews may open the URL well before the human does.
# This only sets expiry for *newly issued* tokens; already-issued tokens keep
# the expiry they were created with -- nothing is extended or backfilled.
EMAIL_TOKEN_LIFETIME = timedelta(hours=24)


def _classify_token(db: Session, token_hash: str, purpose: str, now: datetime) -> str:
    """Read-only token classification for the GET confirmation page.

    Returns "ok", "invalid" (unknown, wrong purpose, or already used), or
    "expired". Never marks anything used -- GET must not consume tokens, so
    scanners and mail previews opening the link cannot burn it.
    """
    row = (
        db.query(EmailLoginToken)
        .filter(
            EmailLoginToken.token_hash == token_hash,
            EmailLoginToken.purpose == purpose,
        )
        .first()
    )
    if row is None or row.used_at is not None:
        return "invalid"
    expires_at = row.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            return "expired"
    return "ok"


def _token_confirmation_response(
    *, action: str, token: str, csrf_token: str, title: str, heading: str, intro: str, button_label: str
) -> HTMLResponse:
    """Minimal same-origin confirmation page for a token link.

    No external scripts, styles, images, or assets (nothing for a scanner to
    fetch and nothing to leak the token to third parties); the only request
    it can make is the explicit form POST back to ``action``. The CSRF token
    is embedded as a hidden field and must match the cookie set alongside.
    """
    esc = lambda v: html.escape(str(v), quote=True)  # noqa: E731
    body = (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(title)}</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;"
        "margin:0;background:#f6f6f3;color:#16181a;display:flex;min-height:100vh;"
        "align-items:center;justify-content:center;padding:24px;box-sizing:border-box}"
        "main{background:#fff;border:1px solid #ecece8;border-radius:12px;max-width:440px;"
        "width:100%;padding:32px;box-sizing:border-box}"
        "h1{font-size:24px;margin:0 0 12px}"
        "p{color:#555;line-height:1.6;margin:0 0 20px}"
        "button{background:#2563eb;color:#fff;border:0;border-radius:8px;padding:12px 20px;"
        "font-size:16px;cursor:pointer;width:100%}"
        "</style></head><body><main>"
        f"<h1>{esc(heading)}</h1>"
        f"<p>{esc(intro)}</p>"
        f'<form method="post" action="{esc(action)}">'
        f'<input type="hidden" name="token" value="{esc(token)}">'
        f'<input type="hidden" name="csrf_token" value="{esc(csrf_token)}">'
        f'<button type="submit">{esc(button_label)}</button>'
        "</form>"
        "<p style=\"margin-top:16px;margin-bottom:0\">This link can only be used once and expires 24 hours after it was sent.</p>"
        "</main></body></html>"
    )
    return HTMLResponse(
        body,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


async def _read_token_form(request: Request) -> dict:
    """Parse a small urlencoded form body without extra dependencies."""
    try:
        raw = await request.body()
    except Exception:
        return {}
    if len(raw) > 4096:
        return {}
    try:
        parsed = parse_qs(raw.decode("utf-8", "strict"), keep_blank_values=True)
    except (UnicodeDecodeError, ValueError):
        return {}
    return {key: values[0] for key, values in parsed.items() if values}


def _form_csrf_valid(request: Request, submitted) -> bool:
    """CSRF check for token-confirmation POSTs: cookie must match the form field."""
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    if not cookie_token or not submitted:
        return False
    if not cookie_token.isascii() or not str(submitted).isascii():
        return False
    return hmac.compare_digest(cookie_token, str(submitted))


@router.get("/email/verify")
def email_verify_page(
    request: Request,
    token: Optional[str] = None,
    db: Session = Depends(get_db),
    _: None = Depends(rate_limit("email_login_verify")),
):
    """Show the sign-in confirmation page WITHOUT consuming the token.

    Mail scanners and link previews may open this URL automatically; GET
    therefore only classifies the token (read-only) and renders a minimal
    confirmation page. Only the explicit POST consumes it.
    """
    visitor_id = get_or_create_visitor_id(request)

    if not token or len(token) > 200:
        return _email_link_error_response(db, "email_link_invalid", visitor_id)

    now = datetime.now(timezone.utc)
    outcome = _classify_token(db, _hash_token(token), "login", now)
    if outcome == "expired":
        return _email_link_error_response(db, "email_link_expired", visitor_id)
    if outcome != "ok":
        return _email_link_error_response(db, "email_link_invalid", visitor_id)

    csrf_token = generate_csrf_token()
    response = _token_confirmation_response(
        action="/auth/email/verify",
        token=token,
        csrf_token=csrf_token,
        title="Continue to Critique",
        heading="Continue to Critique",
        intro="This sign-in link was requested for your email address. Press the button to finish signing in.",
        button_label="Continue to Critique",
    )
    set_csrf_cookie(response, csrf_token)
    set_visitor_cookie(response, visitor_id)
    return response


@router.post("/email/verify")
async def email_verify(
    request: Request,
    db: Session = Depends(get_db),
    _: None = Depends(rate_limit("email_login_verify")),
):
    """Consume a magic-link token on explicit confirmation, then sign in."""
    visitor_id = get_or_create_visitor_id(request)

    form = await _read_token_form(request)
    token = form.get("token") or ""
    if not _form_csrf_valid(request, form.get("csrf_token")) or not token or len(token) > 200:
        return _email_link_error_response(db, "email_link_invalid", visitor_id)

    token_hash = _hash_token(token)
    now = datetime.now(timezone.utc)

    # Atomic consume: UPDATE ... WHERE used_at IS NULL AND expires_at > now RETURNING *.
    result = _consume_email_token(db, token_hash, now)
    if not result:
        db.rollback()
        # The atomic update failed. A read-only lookup classifies the outcome
        # (expired, replayed, unknown) without exposing the token or email.
        existing = (
            db.query(EmailLoginToken)
            .filter(EmailLoginToken.token_hash == token_hash)
            .first()
        )
        if existing is None or existing.used_at is not None:
            return _email_link_error_response(db, "email_link_invalid", visitor_id)
        expires_at = existing.expires_at
        if expires_at is not None:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= now:
                return _email_link_error_response(db, "email_link_expired", visitor_id)
        return _email_link_error_response(db, "email_link_failed", visitor_id)

    token_id, normalized_email, stored_return_to, _purpose, _token_user_id = result
    account_created = False

    # Find or create the user within the same atomic transaction so token consumption
    # commits simultaneously with user creation and session establishment.
    try:
        user = db.query(User).filter(User.email == normalized_email).first()
        if not user:
            # Synthetic username derived from HMAC-SHA256 of normalized email keyed with SECRET_KEY.
            # "email_" prefix cannot collide with GitHub logins (GitHub usernames
            # may only contain alphanumerics and hyphens). Keyed to prevent account-existence oracles (fixes #199).
            secret = (settings.SECRET_KEY or "fallback_secret").encode("utf-8")
            synthetic = "email_" + hmac.new(secret, normalized_email.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
            user = User(
                email=normalized_email,
                username=synthetic,
            )
            savepoint = db.begin_nested()
            try:
                db.add(user)
                db.flush()
                savepoint.commit()
                account_created = True
            except IntegrityError:
                # Race: another concurrent verification created the user.
                # Roll back only this savepoint so the outer transaction keeps
                # the atomic token-consumption update intact.
                savepoint.rollback()
                try:
                    db.expunge(user)
                except Exception:
                    pass
                user = db.query(User).filter(User.email == normalized_email).first()
                if not user:
                    return _email_link_error_response(db, "email_link_failed", visitor_id)

        # Determine redirect target from stored return_to, re-validated.
        redirect_target = "/"
        if stored_return_to and _is_safe_return_path(stored_return_to):
            redirect_target = stored_return_to

        # Consuming a magic link proves control of this inbox, so the stored
        # address becomes verified for notification delivery too. This only
        # stamps the address the token was issued for -- it never merges or
        # reassigns accounts.
        if user.email_verified_at is None:
            user.email_verified_at = now

        session_token = create_session_token(db, user.id)
        csrf_token = generate_csrf_token()
        user_id = user.id
    except Exception:
        db.rollback()
        _track_auth_event(db, "email_link_failed", visitor_id)
        raise

    # Authoritative server-side outcomes. ``email_link_opened`` means the token
    # was consumed successfully, not merely that the URL was visited.
    _track_auth_event(db, "email_link_opened", visitor_id, user_id)
    if account_created:
        _track_auth_event(db, "account_created", visitor_id, user_id)
    _track_auth_event(db, "login_succeeded", visitor_id, user_id)
    link_visitor_to_user(db, visitor_id, user_id)

    response = RedirectResponse(redirect_target)
    _set_session_cookies(response, session_token, csrf_token)
    set_visitor_cookie(response, visitor_id)
    return response


# ============================================================================
# Notification email verification (purpose-bound tokens, same table/patterns)
# ============================================================================

class EmailVerificationStartRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)


@router.post("/email/verification/start")
def email_verification_start(
    payload: EmailVerificationStartRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("email_login_start")),
):
    """Ask for a verification link for a notification email on this account.

    Authenticated + CSRF-protected. The response is deliberately generic
    (``{"ok": True}``) whether or not a link was sent -- an already-verified
    own address, an address owned by another account, a cooldown, and a
    malformed address are indistinguishable, so this reveals nothing about
    which addresses belong to other accounts. Tokens are hashed, single-use,
    24-hour, and purpose-bound to this user; they never sign anyone in.
    """
    normalized = _normalize_email(payload.email)

    if _is_plausible_email(normalized):
        cooldown_active = _email_cooldown_check_and_set(normalized)
        already_verified_here = (
            (user.email or "").strip().lower() == normalized
            and user.email_verified_at is not None
        )
        owned_by_other = (
            db.query(User.id)
            .filter(User.email == normalized, User.id != user.id)
            .first()
            is not None
        )
        if not cooldown_active and not already_verified_here and not owned_by_other:
            raw_token = secrets.token_urlsafe(32)
            now = datetime.now(timezone.utc)
            row = EmailLoginToken(
                email=normalized,
                token_hash=_hash_token(raw_token),
                created_at=now,
                expires_at=now + EMAIL_TOKEN_LIFETIME,
                used_at=None,
                requester_ip_hash=_hash_ip(_client_ip_for_hash(request)),
                return_to=None,
                purpose="notification",
                user_id=user.id,
            )
            db.add(row)
            db.commit()
            try:
                dispatched = send_verification_link(normalized, raw_token)
            except Exception:
                dispatched = False
            if not dispatched:
                _clear_email_cooldown(normalized)

    return {"ok": True}


@router.get("/email/verify-notification")
def email_verify_notification_page(
    request: Request,
    token: Optional[str] = None,
    db: Session = Depends(get_db),
    _: None = Depends(rate_limit("email_login_verify")),
):
    """Show the verification confirmation page WITHOUT consuming the token.

    Like the sign-in page, GET is read-only classification only, so mail
    scanners/previews can open the link without burning it. Consumption and
    verification happen exclusively on the explicit POST below.
    """
    failure = RedirectResponse("/?error=email_link")
    if not token or len(token) > 200:
        return failure

    now = datetime.now(timezone.utc)
    if _classify_token(db, _hash_token(token), "notification", now) != "ok":
        return failure

    csrf_token = generate_csrf_token()
    response = _token_confirmation_response(
        action="/auth/email/verify-notification",
        token=token,
        csrf_token=csrf_token,
        title="Verify your email address",
        heading="Verify your email address",
        intro="This link was requested to connect an email address to your Critique account for feedback notifications. Press the button to confirm it.",
        button_label="Verify email address",
    )
    set_csrf_cookie(response, csrf_token)
    return response


@router.post("/email/verify-notification")
async def email_verify_notification(
    request: Request,
    db: Session = Depends(get_db),
    _: None = Depends(rate_limit("email_login_verify")),
):
    """Consume a notification-verification token and mark the address verified.

    The token is the capability (hashed at rest, single-use, expiring), bound
    to the requesting user at issuance. No session is issued and no account
    is created or looked up by address: ownership is rechecked inside the
    same transaction, so an address claimed by another account in the
    meantime is refused. Failures reuse the generic email-link error page.
    """
    failure = RedirectResponse("/?error=email_link")
    form = await _read_token_form(request)
    token = form.get("token") or ""
    if not _form_csrf_valid(request, form.get("csrf_token")) or not token or len(token) > 200:
        return failure

    now = datetime.now(timezone.utc)
    result = _consume_email_token(db, _hash_token(token), now, purpose="notification")
    if not result:
        db.rollback()
        return failure

    _token_id, token_email, _return_to, _purpose, token_user_id = result
    try:
        user = db.get(User, token_user_id) if token_user_id else None
        if user is None:
            db.rollback()
            return failure
        owner = (
            db.query(User)
            .filter(User.email == token_email, User.id != user.id)
            .first()
        )
        if owner is not None:
            db.rollback()
            return failure
        user.email = token_email
        user.email_verified_at = now
        db.commit()
    except Exception:
        db.rollback()
        return failure

    return RedirectResponse("/email-preferences")
