from contextlib import asynccontextmanager
import logging
import mimetypes
import re
import uuid
from pathlib import Path
from typing import Annotated, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.auth import router as auth_router
from app.auth import session_cookie_is_valid
from app.config import settings
from app.csrf import CSRF_COOKIE_NAME, generate_csrf_token, set_csrf_cookie
from app.database import (
    get_db,
    in_int64_range,
    init_db,
    start_database_pool_reaper,
    stop_database_pool_reaper,
)
from app.models import Project
from app.notifications import start_notification_dispatcher, stop_notification_dispatcher
from app.rate_limit import rate_limit_headers_for
from app.routes_analytics import router as analytics_router
from app.routes_analytics_dashboard import router as analytics_dashboard_router
from app.routes_badge import router as badge_router
from app.routes_digests import router as digests_router
from app.routes_notifications import router as notifications_router
from app.routes_projects import router as projects_router
from app.routes_responses import router as responses_router
from app.routes_results import router as results_router
from app.routes_seo import router as seo_router, site_url
from app.routes_admin import router as admin_router, require_admin
from app.routes_stats import router as stats_router


_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Ensure every response carries a safe X-Request-ID for correlation.

    Incoming IDs are validated against a strict allowlist; anything missing or
    invalid is replaced with a server-generated UUID4 hex string.
    """

    async def dispatch(self, request, call_next):
        incoming = request.headers.get("X-Request-ID")
        if incoming and _REQUEST_ID_RE.fullmatch(incoming):
            request_id = incoming
        else:
            request_id = uuid.uuid4().hex
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response


class RateLimitHeadersMiddleware(BaseHTTPMiddleware):
    """Copy the RateLimit-* headers computed by the rate_limit dependency onto
    the response.

    A dependency's ``response: Response`` parameter is ignored when a route
    returns a Response itself (the OAuth and magic-link routes redirect), and
    a 429 is raised as an exception, so the headers are set here instead.
    """

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers.update(rate_limit_headers_for(request))
        return response


_FEEDBACK_SUBMIT_PATH_RE = re.compile(r"^/api/projects/\d+/responses$")


def log_feedback_outcome(request: Request, status_code: int) -> None:
    """Log a feedback submission's HTTP status and request id, never the body.

    Shared by the normal-path middleware and the catch-all exception handler so
    an unhandled 500 emits the same correlation line exactly once.
    """
    if request.method == "POST" and _FEEDBACK_SUBMIT_PATH_RE.match(request.url.path):
        logging.getLogger("app.feedback").info(
            "feedback_submit status=%s request_id=%s",
            status_code,
            getattr(request.state, "request_id", "-"),
        )


class FeedbackOutcomeLogMiddleware(BaseHTTPMiddleware):
    """Record the HTTP status of feedback submissions, with no personal data.

    Product analytics can only say *that* a submission failed, not why. This
    line (status + request id) lets the production failure classes -- CSRF 403,
    rate limit 429, validation 422, server 5xx -- be counted from logs and
    correlated with the browser's ``feedback_submit_error`` event via the
    ``X-Request-ID`` header. The request body, email, IP, and free-text
    suggestion are never logged.
    """

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        log_feedback_outcome(request, response.status_code)
        return response


class CacheControlMiddleware(BaseHTTPMiddleware):
    """Add cache headers to static files."""
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            # Script and style URLs stay the same across deploys, so browsers
            # must revalidate them. Images can keep the longer cache lifetime.
            if request.url.path.endswith((".js", ".css")):
                response.headers["Cache-Control"] = "no-cache"
            else:
                response.headers["Cache-Control"] = "public, max-age=86400"
        # Baseline security headers for every response.
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if settings.HSTS_ENABLED or settings.is_production:
            hsts_val = f"max-age={settings.HSTS_MAX_AGE}"
            if settings.HSTS_INCLUDE_SUBDOMAINS:
                hsts_val += "; includeSubDomains"
            if settings.HSTS_PRELOAD:
                hsts_val += "; preload"
            response.headers.setdefault("Strict-Transport-Security", hsts_val)
        csp = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https:; "
            "font-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "frame-src 'none'; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        )
        response.headers.setdefault("Content-Security-Policy", csp)
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize database, run the single outbox loop, and shut down cleanly."""
    init_db()
    dispatcher_task = None
    pool_reaper_task = None
    try:
        dispatcher_task = await start_notification_dispatcher()
        pool_reaper_task = await start_database_pool_reaper()
        yield
    finally:
        await stop_notification_dispatcher(dispatcher_task)
        await stop_database_pool_reaper(pool_reaper_task)
        # Graceful shutdown: release database pool connections
        try:
            from app.database import engine
            engine.dispose()
        except Exception:
            pass


app = FastAPI(
    title=settings.APP_NAME,
    description="Ask one question. Get real answers.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(CacheControlMiddleware)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(RateLimitHeadersMiddleware)
app.add_middleware(FeedbackOutcomeLogMiddleware)

app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(responses_router)
app.include_router(results_router)
app.include_router(badge_router)
app.include_router(stats_router)
app.include_router(analytics_router)
app.include_router(analytics_dashboard_router)
app.include_router(notifications_router)
app.include_router(digests_router)
app.include_router(seo_router)
app.include_router(admin_router)

mimetypes.add_type("image/webp", ".webp")

static_dir = Path(__file__).resolve().parent.parent.parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


def _read_frontend_file(filename: str) -> str:
    frontend_dir = Path(__file__).resolve().parent.parent.parent / "frontend"
    file_path = frontend_dir / filename
    return file_path.read_text(encoding="utf-8")


# Early auth state for the navbar. Stamped into <head> before the header is
# parsed, so a returning authenticated visitor's first paint already shows the
# logged-in header instead of flashing Login while /auth/check is in flight.
# The client-side check remains authoritative: its inline styles override
# these rules, so a failed or 401 check always lands on the logged-out UI.
_EARLY_AUTH_SCRIPT = (
    '<script>document.documentElement.setAttribute("data-auth","in");</script>'
)
_EARLY_AUTH_STYLE = (
    "<style>"
    'html[data-auth="in"] #login-btn{display:none}'
    'html[data-auth="in"] #logout-btn{display:inline-flex}'
    "</style>"
)


def _build_project_jsonld(project: Project) -> str:
    """Build safe schema.org CreativeWork JSON-LD for a public project page."""
    import json

    base_url = site_url()
    payload = {
        "@context": "https://schema.org",
        "@type": "CreativeWork",
        "name": project.title,
        "description": project.description or "Give honest feedback on Critique.",
        "url": f"{base_url}/project/{project.id}",
        "isPartOf": {
            "@type": "WebApplication",
            "@id": f"{base_url}/#application",
            "name": "Critique",
            "url": f"{base_url}/",
        },
    }
    if project.created_at:
        payload["dateCreated"] = project.created_at.isoformat()
    raw_json = json.dumps(payload, ensure_ascii=False)
    return raw_json.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _page_response(
    request: Request,
    filename: str,
    status_code: int = 200,
    title: Optional[str] = None,
    description: Optional[str] = None,
    json_ld: Optional[str] = None,
) -> HTMLResponse:
    """Serve a frontend page, stamping early auth state when a valid session
    cookie accompanies the request (signature + age only, no DB lookup)."""
    html = _read_frontend_file(filename)
    if title:
        import re
        html = re.sub(r"<title>.*?</title>", f"<title>{title}</title>", html, count=1)
    if description:
        import re
        if "<meta name=\"description\"" in html:
            html = re.sub(
                r'(<meta name="description"[^>]*content=")[^"]*(")',
                rf"\g<1>{description}\g<2>",
                html,
                count=1,
            )
        else:
            html = html.replace("</head>", f'    <meta name="description" content="{description}">\n</head>', 1)
    if status_code != 404 and filename != "404.html":
        clean_path = request.url.path or "/"
        canonical_url = f"{site_url()}{clean_path}"
        canonical_tag = f'<link rel="canonical" href="{canonical_url}">'
        if "</head>" in html and 'rel="canonical"' not in html:
            html = html.replace("</head>", f"    {canonical_tag}\n</head>", 1)
        if json_ld and "</head>" in html:
            html = html.replace(
                "</head>",
                f'    <script type="application/ld+json">{json_ld}</script>\n</head>',
                1,
            )
    if session_cookie_is_valid(request):
        html = html.replace(
            "</head>", _EARLY_AUTH_SCRIPT + _EARLY_AUTH_STYLE + "</head>", 1
        )
    response = HTMLResponse(content=html, status_code=status_code)
    # The body varies with the session cookie (the early-auth stamp), so no
    # cache -- shared or browser -- may replay one visitor's page to another.
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    # Reuse the visitor's existing CSRF token instead of rotating it on every
    # page load. Rotating here made a token read in one tab stale the moment
    # another tab loaded any page, which could turn a legitimate submission
    # into a 403. Rotation still happens at the authentication boundary
    # (login/logout) where it protects against session fixation.
    existing_csrf = request.cookies.get(CSRF_COOKIE_NAME)
    set_csrf_cookie(response, existing_csrf or generate_csrf_token())
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc):
    """Generic error handler that doesn't leak stack traces.

    Starlette's ``ServerErrorMiddleware`` sits outside the user middleware
    stack, so the normal ``RequestIDMiddleware`` and
    ``FeedbackOutcomeLogMiddleware`` epilogues never run for an unhandled
    exception. Re-apply the correlation here: a valid ``X-Request-ID`` on the
    response and the same ``feedback_submit status=500`` line the middleware
    would have written, without exposing the exception itself.
    """
    request_id = getattr(request.state, "request_id", None)
    if not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id):
        request_id = uuid.uuid4().hex
        request.state.request_id = request_id
    log_feedback_outcome(request, 500)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
        headers={"X-Request-ID": request_id},
    )


def _wants_html(request: Request) -> bool:
    """A browser navigation wants an HTML page; a JSON client (or anything
    under /api/) wants the JSON detail shape."""
    if request.url.path.startswith("/api/"):
        return False
    return "text/html" in request.headers.get("accept", "")


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler_custom(request: Request, exc: StarletteHTTPException):
    """Serve a branded HTML 404 for browser navigation to an unknown route,
    while every JSON client -- and every /api/* route -- keeps the default
    {"detail": ...} body, status, and headers."""
    if exc.status_code == 404 and _wants_html(request):
        return _page_response(request, "404.html", status_code=404)
    return await http_exception_handler(request, exc)


@app.get("/", response_class=HTMLResponse)
def homepage(request: Request):
    return _page_response(request, "index.html")


@app.get("/my-projects", response_class=HTMLResponse)
def my_projects_page(request: Request):
    return _page_response(request, "my_projects.html")


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, _=Depends(require_admin)):
    return _page_response(request, "admin.html")


@app.get("/email-preferences", response_class=HTMLResponse)
def email_preferences_page(request: Request):
    """Opaque-token or signed-in page for feedback email preferences."""
    return _page_response(request, "email_preferences.html")


@app.get("/discover", response_class=HTMLResponse)
def discover_page(request: Request):
    return _page_response(request, "discover.html")


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page(request: Request):
    return _page_response(request, "privacy.html")


@app.get("/project/{project_id}", response_class=HTMLResponse)
def project_detail_page(request: Request, project_id: str, db: Annotated[Session, Depends(get_db)]):
    project = _require_project(project_id, db)
    import html as html_lib
    safe_title = html_lib.escape(project.title[:60])
    safe_desc = html_lib.escape((project.description or "Give honest feedback on Critique.")[:160])
    return _page_response(
        request,
        "project_detail.html",
        title=f"{safe_title} — Critique",
        description=safe_desc,
        json_ld=_build_project_jsonld(project),
    )


@app.get("/project/{project_id}/results", response_class=HTMLResponse)
def project_results_page(request: Request, project_id: str, db: Annotated[Session, Depends(get_db)]):
    project = _require_project(project_id, db)
    import html as html_lib
    safe_title = html_lib.escape(project.title[:60])
    return _page_response(
        request,
        "project_results.html",
        title=f"Results: {safe_title} — Critique",
    )


def _require_project(project_id: str, db: Session) -> Project:
    """Reject absent or malformed IDs before serving a successful HTML shell."""
    try:
        parsed_id = int(project_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Project not found") from None
    if not in_int64_range(parsed_id):
        raise HTTPException(status_code=404, detail="Project not found")
    proj = db.get(Project, parsed_id)
    if proj is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return proj




@app.get("/google8ffd0ae5f931d1e6.html", response_class=HTMLResponse)
def google_verification():
    """Serve Google Search Console verification file."""
    static_dir = Path(__file__).resolve().parent.parent.parent / "static"
    file_path = static_dir / "google8ffd0ae5f931d1e6.html"
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Verification file not found")
    return HTMLResponse(content=file_path.read_text(encoding="utf-8"))


@app.get("/.well-known/security.txt", response_class=PlainTextResponse)
def security_txt():
    """Serve RFC 9116 security.txt contact and disclosure policy."""
    static_dir = Path(__file__).resolve().parent.parent.parent / "static"
    file_path = static_dir / ".well-known" / "security.txt"
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="security.txt not found")
    return PlainTextResponse(content=file_path.read_text(encoding="utf-8"), media_type="text/plain")


@app.get("/health")
def health_check():
    return {"status": "ok"}




