from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import Response as FastAPIResponse
from sqlalchemy.orm import Session
from sqlalchemy import case, func, update, or_
from sqlalchemy.exc import IntegrityError
from app.database import get_db, in_int64_range
from app.notifications import wake_notification_dispatcher
from app.models import (
    AnalyticsEvent,
    MakerFeedbackEvent,
    MakerNotification,
    MakerNotificationAttempt,
    Project,
    ProjectView,
    Question,
    Response,
    User,
)
from app.schemas import (
    ProjectCreate,
    ProjectOut,
    ProjectListItem,
    ProjectUpdate,
    QuestionCreate,
    QuestionOut,
    ProjectWithQuestion,
    PaginatedProjects,
)
from typing import Optional

from app.analytics import get_or_create_visitor_id, set_visitor_cookie, track_event
from app.auth import get_current_user, get_current_user_optional
from app.csrf import require_csrf
from app.rate_limit import rate_limit
from app.ranking import calculate_project_score, get_match_reason, calculate_need_score, calculate_freshness_score, calculate_unseen_score, calculate_question_score, calculate_reciprocity_score, calculate_exploration_score
from datetime import datetime, timedelta, timezone

router = APIRouter(prefix="/api/projects", tags=["projects"])

# Conservative markers for clients that are clearly automated. An impression
# is a reach metric, not billing: missing an unusual embedded browser is
# preferable to counting crawlers, prefetchers, and monitoring probes.
_AUTOMATED_USER_AGENT_MARKERS = (
    "bot",
    "crawler",
    "spider",
    "slurp",
    "headlesschrome",
    "lighthouse",
    "pingdom",
    "uptime",
    "facebookexternalhit",
    "embedly",
)


def _looks_automated(user_agent: str) -> bool:
    """Whether this User-Agent is an obvious crawler or automated client."""
    ua = (user_agent or "").lower()
    return any(marker in ua for marker in _AUTOMATED_USER_AGENT_MARKERS)


_MAX_SEARCH_TOKENS = 5


def _escape_like(value: str) -> str:
    """Escape LIKE wildcards so user input is matched literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_tokens(search: str) -> list[str]:
    """Split a normalized query into bounded non-empty whitespace tokens."""
    return search.split()[:_MAX_SEARCH_TOKENS]


def _like_pattern(value: str) -> str:
    return f"%{_escape_like(value)}%"


def _latest_active_question_subquery(db: Session):
    """Return one row per project with its newest active question text.

    ROW_NUMBER is supported by both SQLite and PostgreSQL. The question ID is
    a deterministic tie-breaker when two questions share the same timestamp.
    """
    ranked_questions = (
        db.query(
            Question.project_id.label("project_id"),
            Question.id.label("question_id"),
            Question.text.label("question_text"),
            func.row_number()
            .over(
                partition_by=Question.project_id,
                order_by=(Question.created_at.desc(), Question.id.desc()),
            )
            .label("question_rank"),
        )
        .filter(Question.is_active == True)
        .subquery()
    )
    return (
        db.query(
            ranked_questions.c.project_id,
            ranked_questions.c.question_id,
            ranked_questions.c.question_text,
        )
        .filter(ranked_questions.c.question_rank == 1)
        .subquery()
    )


def _parse_idempotency_key(request: Request) -> Optional[str]:
    raw = request.headers.get("idempotency-key")
    if raw is None:
        return None
    key = raw.strip()
    if not key or len(key) > 64 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise HTTPException(
            status_code=400,
            detail="Invalid Idempotency-Key header",
        )
    return key


@router.post("/", response_model=ProjectWithQuestion, status_code=201)
def create_project_with_question(
    project_data: ProjectCreate,
    question_data: QuestionCreate,
    request: Request,
    response: FastAPIResponse,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("project_create")),
):
    """Create a project with its first question."""
    idempotency_key = _parse_idempotency_key(request)
    if idempotency_key:
        existing = (
            db.query(Project)
            .filter(
                Project.owner_id == user.id,
                Project.idempotency_key == idempotency_key,
            )
            .first()
        )
        if existing:
            existing_q = (
                db.query(Question)
                .filter(Question.project_id == existing.id)
                .order_by(Question.id.asc())
                .first()
            )
            if existing_q:
                return ProjectWithQuestion(project=existing, question=existing_q)

    project = Project(
        title=project_data.title,
        description=project_data.description,
        url=project_data.url,
        image_url=project_data.image_url,
        owner_id=user.id,
        idempotency_key=idempotency_key,
        feedback_count=0,
        discover_impressions=0,
    )
    db.add(project)
    try:
        db.flush()
        question = Question(
            text=question_data.text,
            project_id=project.id,
            is_active=True,
        )
        db.add(question)
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing = (
                db.query(Project)
                .filter(
                    Project.owner_id == user.id,
                    Project.idempotency_key == idempotency_key,
                )
                .first()
            )
            if existing:
                existing_q = (
                    db.query(Question)
                    .filter(Question.project_id == existing.id)
                    .order_by(Question.id.asc())
                    .first()
                )
                if existing_q:
                    return ProjectWithQuestion(project=existing, question=existing_q)
        raise
    db.refresh(project)
    db.refresh(question)

    # Authoritative server-side publication event. Emitted only after the
    # project and its first question have been committed successfully.
    visitor_id = get_or_create_visitor_id(request)
    set_visitor_cookie(response, visitor_id)
    track_event(
        db=db,
        event_name="project_published",
        visitor_id=visitor_id,
        user_id=user.id,
        project_id=project.id,
    )

    return ProjectWithQuestion(project=project, question=question)


@router.get("/", response_model=PaginatedProjects)
def list_projects(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
    hide_answered: bool = Query(False),
    search: Optional[str] = Query(None, max_length=100),
    track_impression: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """List projects with ranking. Public endpoint."""
    # No SELECT count(*) here: the paginated response is built from the ranked
    # result, so no separate count query is needed. Dropping it
    # removes one database round trip from the busiest read endpoint.
    offset = (page - 1) * page_size

    # Normalize the optional keyword search. Empty/whitespace-only input is
    # treated as "no search" so the endpoint behaves like the unfiltered feed.
    if search is not None:
        search = search.strip()
    if not search:
        search = None

    # Get recently viewed project IDs for current user (24h cooldown)
    recent_viewed = set()
    if current_user:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        recent_views = (
            db.query(ProjectView.project_id)
            .filter(ProjectView.user_id == current_user.id, ProjectView.viewed_at >= cutoff)
            .all()
        )
        recent_viewed = {v[0] for v in recent_views}

    # Get candidate projects with the latest active question text.
    question_subq = _latest_active_question_subquery(db)

    # When a signed-in user enables hide_answered, load answered project IDs
    # against each project's latest active question once before ranking and
    # pagination so counts, pages, and diversity stay exact. Ignored for guests.
    answered_ids = set()
    if current_user and hide_answered:
        answered_ids = {
            row[0]
            for row in db.query(question_subq.c.project_id)
            .join(Response, Response.question_id == question_subq.c.question_id)
            .filter(Response.user_id == current_user.id)
            .all()
        }

    response_count_subq = (
        db.query(
            Question.project_id,
            func.count(Response.id).label("response_count"),
        )
        .join(Response, Response.question_id == Question.id)
        .group_by(Question.project_id)
        .subquery()
    )

    projects_query = (
        db.query(
            Project,
            question_subq.c.question_text,
            func.coalesce(response_count_subq.c.response_count, 0).label("response_count"),
        )
        .outerjoin(question_subq, question_subq.c.project_id == Project.id)
        .outerjoin(response_count_subq, response_count_subq.c.project_id == Project.id)
    )

    # Optional keyword search across the meaningful project fields. Applied in
    # SQL so the result set (and pagination count) only contains matches, rather
    # than loading every project into memory. Every whitespace token must match
    # at least one field (AND across tokens, OR across fields), and wildcards in
    # each token are escaped so "%", "_" and "\" are matched literally.
    search_tokens = []
    if search:
        search_tokens = _search_tokens(search)
        for token in search_tokens:
            pattern = _like_pattern(token)
            projects_query = projects_query.filter(
                or_(
                    Project.title.ilike(pattern, escape="\\"),
                    Project.description.ilike(pattern, escape="\\"),
                    question_subq.c.question_text.ilike(pattern, escape="\\"),
                )
            )

        # Relevance tiers for deterministic ordering when a search is present:
        # 0 contiguous full phrase, 1 any token in title, 2 any token in
        # question, 3 description-only match. The existing ranking score and
        # project id remain the tie-breakers inside each tier.
        phrase_pattern = _like_pattern(" ".join(search_tokens))
        phrase_match = or_(
            Project.title.ilike(phrase_pattern, escape="\\"),
            Project.description.ilike(phrase_pattern, escape="\\"),
            question_subq.c.question_text.ilike(phrase_pattern, escape="\\"),
        )
        title_match = or_(
            *[
                Project.title.ilike(_like_pattern(token), escape="\\")
                for token in search_tokens
            ]
        )
        question_match = or_(
            *[
                question_subq.c.question_text.ilike(_like_pattern(token), escape="\\")
                for token in search_tokens
            ]
        )
        search_relevance = case(
            (phrase_match, 0),
            (title_match, 1),
            (question_match, 2),
            else_=3,
        )
        projects_query = projects_query.add_columns(
            search_relevance.label("search_relevance")
        )

    projects = projects_query.order_by(Project.id.asc()).all()

    # Filter eligible and rank
    ranked_items = []
    feedback_count_changed = False
    for row in projects:
        if search_tokens:
            project, question_text, response_count, relevance = row
        else:
            project, question_text, response_count = row
            relevance = 0
        # Exclude user's own projects from Discover
        if current_user and project.owner_id == current_user.id:
            continue

        # Exclude recently viewed
        if project.id in recent_viewed:
            continue

        # Exclude projects whose latest active question the user already answered
        if project.id in answered_ids:
            continue

        # Update feedback_count if stale (from response_count subquery)
        if response_count != (project.feedback_count or 0):
            project.feedback_count = response_count
            feedback_count_changed = True

        score_components = {
            "need": calculate_need_score(project),
            "freshness": calculate_freshness_score(project),
            "unseen": calculate_unseen_score(project, current_user, recent_viewed),
            "question": calculate_question_score(project, question_text),
            "reciprocity": calculate_reciprocity_score(current_user),
            "exploration": calculate_exploration_score(project, current_user),
        }

        score = min(sum(score_components.values()), 100)
        match_reason = get_match_reason(project, score_components)

        ranked_items.append({
            "project": project,
            "question_text": question_text,
            "response_count": response_count,
            "score": score,
            "match_reason": match_reason,
            "relevance": relevance,
        })

    # Sort by relevance tier (when searching), then score descending, with
    # project id ascending as the deterministic final tie-breaker.
    ranked_items.sort(
        key=lambda x: (x["relevance"], -x["score"], x["project"].id)
    )

    # Apply diversity: max 1 project per owner in first 6 results
    first_six = []
    seen_owners = set()
    others = []
    for item in ranked_items:
        owner_id = item["project"].owner_id
        if len(first_six) < 6:
            if owner_id not in seen_owners:
                first_six.append(item)
                seen_owners.add(owner_id)
            else:
                others.append(item)
        else:
            others.append(item)

    final_ranked = first_six + others

    # Paginate
    page_items = final_ranked[offset:offset + page_size]

    # One query for the whole page: projects whose latest active question
    # this user has answered. Older superseded questions do not count.
    responded_ids = set()
    page_project_ids = [item["project"].id for item in page_items]
    if current_user and page_project_ids and not hide_answered:
        responded_ids = {
            row[0]
            for row in db.query(question_subq.c.project_id)
            .join(Response, Response.question_id == question_subq.c.question_id)
            .filter(
                Response.user_id == current_user.id,
                question_subq.c.project_id.in_(page_project_ids),
            )
            .all()
        }

    items = []
    for item in page_items:
        p = item["project"]
        items.append(
            ProjectListItem(
                id=p.id,
                title=p.title,
                description=p.description,
                url=p.url,
                image_url=p.image_url,
                owner_id=p.owner_id,
                created_at=p.created_at,
                question_text=item["question_text"],
                response_count=item["response_count"],
                has_responded=p.id in responded_ids,
            )
        )

    # Count impressions for the cards actually shown, in a single statement.
    # The previous per-object assignment made the ORM emit one UPDATE round
    # trip per project row on every public read. Measured against production:
    # the same two SELECTs cost ~1200ms with no rows written, ~1436ms with one
    # row written and ~2534ms with six (~220ms per written row), so that loop
    # was adding roughly 1.3s to each homepage/discover load. Incrementing in
    # the database keeps every impression counted while costing one round trip,
    # and it cannot lose a concurrent increment the way read-modify-write can.
    #
    # Impressions are a Discover reach metric, not a side effect of every
    # public read: the homepage preview and the project-detail "next project"
    # link call this endpoint too. Only an explicit Discover request counts,
    # and never an obviously automated client.
    page_ids = [item["project"].id for item in page_items]
    track = (
        track_impression
        and bool(page_ids)
        and not _looks_automated(request.headers.get("user-agent", ""))
    )
    if track:
        db.execute(
            update(Project)
            .where(Project.id.in_(page_ids))
            .values(discover_impressions=Project.discover_impressions + 1)
        )
    # The feedback_count repair above is not an impression: persist it only
    # when it actually changed a row, and never open a write transaction for a
    # plain read.
    if track or feedback_count_changed:
        db.commit()

    return PaginatedProjects(
        items=items,
        total=len(final_ranked),
        page=page,
        page_size=page_size,
        total_pages=max(1, (len(final_ranked) + page_size - 1) // page_size),
    )


@router.get("/my/list")
def list_my_projects(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """List projects owned by the current user."""
    question_subq = _latest_active_question_subquery(db)

    response_count_subq = (
        db.query(
            Question.project_id,
            func.count(Response.id).label("response_count"),
        )
        .join(Response, Response.question_id == Question.id)
        .group_by(Question.project_id)
        .subquery()
    )

    unread_subq = (
        db.query(
            MakerFeedbackEvent.project_id,
            func.count(MakerFeedbackEvent.id).label("unread_count"),
        )
        .filter(MakerFeedbackEvent.read_at.is_(None))
        .group_by(MakerFeedbackEvent.project_id)
        .subquery()
    )

    projects = (
        db.query(
            Project,
            question_subq.c.question_text,
            func.coalesce(response_count_subq.c.response_count, 0).label("response_count"),
            func.coalesce(unread_subq.c.unread_count, 0).label("unread_count"),
        )
        .outerjoin(question_subq, question_subq.c.project_id == Project.id)
        .outerjoin(response_count_subq, response_count_subq.c.project_id == Project.id)
        .outerjoin(unread_subq, unread_subq.c.project_id == Project.id)
        .filter(Project.owner_id == user.id)
        .order_by(Project.created_at.desc())
        .all()
    )

    items = []
    for project, question_text, response_count, unread_count in projects:
        items.append(
            ProjectListItem(
                id=project.id,
                title=project.title,
                description=project.description,
                url=project.url,
                image_url=project.image_url,
                owner_id=project.owner_id,
                created_at=project.created_at,
                question_text=question_text,
                response_count=response_count,
                unread_count=unread_count,
                last_feedback_at=project.last_feedback_at,
            )
        )

    return items


@router.get("/{project_id}", response_model=ProjectWithQuestion)
def get_project(project_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user_optional)):
    """Get a project with its active question. Public endpoint."""
    if not in_int64_range(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Record project view
    if current_user:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        existing_view = (
            db.query(ProjectView)
            .filter(
                ProjectView.user_id == current_user.id,
                ProjectView.project_id == project_id,
                ProjectView.viewed_at >= cutoff,
            )
            .first()
        )
        if not existing_view:
            view = ProjectView(user_id=current_user.id, project_id=project_id)
            db.add(view)
            db.commit()

    question = (
        db.query(Question)
        .filter(Question.project_id == project_id, Question.is_active == True)
        .order_by(Question.created_at.desc())
        .first()
    )

    resp_count = (
        db.query(func.count(Response.id))
        .join(Question, Response.question_id == Question.id)
        .filter(Question.project_id == project_id)
        .scalar()
    ) or 0
    project.response_count = resp_count
    is_owner = bool(current_user and current_user.id == project.owner_id)

    has_responded = False
    if current_user is not None and question is not None:
        has_responded = (
            db.query(Response.id)
            .filter(
                Response.question_id == question.id,
                Response.user_id == current_user.id,
            )
            .first()
            is not None
        )

    return ProjectWithQuestion(
        project=project,
        question=question,
        is_owner=is_owner,
        has_responded=has_responded,
    )


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(
    project_id: int,
    payload: ProjectUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("project_update")),
):
    """Update a project's display title and/or description.

    Only the owner can update it. The public URL is derived from the immutable
    integer id, so editing never changes it, and no question, feedback,
    ownership, or analytics row is touched.
    """
    if not in_int64_range(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.owner_id != user.id:
        raise HTTPException(status_code=403, detail="You cannot edit this project")

    if "title" in payload.model_fields_set:
        project.title = payload.title
    if "description" in payload.model_fields_set:
        project.description = payload.description
    db.commit()
    db.refresh(project)
    return project


@router.delete("/{project_id}", status_code=204)
def delete_project(
    project_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("project_delete")),
):
    """Delete a project. Only the owner can delete it."""
    if not in_int64_range(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.owner_id != user.id:
        raise HTTPException(status_code=403, detail="You cannot delete this project")

    questions = db.query(Question).filter(Question.project_id == project_id).all()
    for question in questions:
        db.query(Response).filter(Response.question_id == question.id).delete()
        db.delete(question)

    # Delete dependent records that reference this project
    db.query(AnalyticsEvent).filter(AnalyticsEvent.project_id == project_id).delete()
    db.query(ProjectView).filter(ProjectView.project_id == project_id).delete()

    notification_ids = [
        row.id
        for row in db.query(MakerNotification.id)
        .filter(MakerNotification.project_id == project_id)
        .all()
    ]
    if notification_ids:
        db.query(MakerNotificationAttempt).filter(
            MakerNotificationAttempt.notification_id.in_(notification_ids)
        ).delete(synchronize_session=False)
    db.query(MakerFeedbackEvent).filter(
        MakerFeedbackEvent.project_id == project_id
    ).delete(synchronize_session=False)
    db.query(MakerNotification).filter(
        MakerNotification.project_id == project_id
    ).delete(synchronize_session=False)

    db.delete(project)
    db.commit()
    if notification_ids:
        # The transaction removed pending work; wake a sleeping dispatcher so
        # it does not keep a stale timer for a deleted project.
        wake_notification_dispatcher()


_SCREENSHOT_CACHE_MAX = 128
_SCREENSHOT_CACHE_MAX_BYTES = 32 * 1024 * 1024
_SCREENSHOT_MAX_BYTES = 5 * 1024 * 1024
_SCREENSHOT_MAX_REDIRECTS = 3
_ALLOWED_SCREENSHOT_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_SCREENSHOT_CACHE: dict[tuple[int, str], tuple[bytes, str]] = {}
_SCREENSHOT_CACHE_BYTES = 0


def _validate_screenshot_url(raw_url: str) -> tuple[str, str, str]:
    """Validate that a screenshot URL is https, credential-free, and resolves publicly.

    Returns (hostname, pinned_ip, raw_url) so the caller can pin the connection
    to the validated IP and prevent DNS-rebinding/TOCTOU SSRF.
    """
    import ipaddress
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(raw_url)
    if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Invalid screenshot URL")
    try:
        addr_infos = socket.getaddrinfo(parsed.hostname, None)
    except OSError as exc:
        raise ValueError("Unresolvable screenshot host") from exc
    if not addr_infos:
        raise ValueError("Unresolvable screenshot host")
    pinned_ip = None
    for info in addr_infos:
        ip_str = info[4][0].split("%")[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError("Blocked non-public screenshot IP")
        if pinned_ip is None:
            pinned_ip = ip_str
    return parsed.hostname, pinned_ip, raw_url


def _fetch_screenshot_bytes(url: str) -> tuple[bytes, str]:
    """Fetch an external screenshot safely with SSRF checks, IP pinning, redirect limit, and size cap."""
    import httpx
    from urllib.parse import urljoin, urlparse, urlunparse

    hostname, pinned_ip, current_url = _validate_screenshot_url(url)
    with httpx.Client(timeout=5.0, follow_redirects=False) as client:
        for _ in range(_SCREENSHOT_MAX_REDIRECTS + 1):
            parsed = urlparse(current_url)
            ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
            netloc = f"{ip_host}:{parsed.port}" if parsed.port else ip_host
            pinned_url = urlunparse(parsed._replace(netloc=netloc))
            req_headers = {"Host": parsed.netloc}
            with client.stream(
                "GET",
                pinned_url,
                headers=req_headers,
                extensions={"sni_hostname": hostname},
            ) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise ValueError("Redirect without location")
                    hostname, pinned_ip, current_url = _validate_screenshot_url(
                        urljoin(current_url, location)
                    )
                    continue
                if resp.status_code != 200:
                    raise ValueError(f"Upstream status {resp.status_code}")
                content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                if content_type not in _ALLOWED_SCREENSHOT_TYPES:
                    raise ValueError("Unsupported image content type")
                chunks = []
                total = 0
                for chunk in resp.iter_bytes():
                    total += len(chunk)
                    if total > _SCREENSHOT_MAX_BYTES:
                        raise ValueError("Screenshot too large")
                    chunks.append(chunk)
                return b"".join(chunks), content_type
    raise ValueError("Too many redirects")


@router.get("/{project_id}/screenshot")
def get_project_screenshot(
    project_id: str,
    db: Session = Depends(get_db),
    _: None = Depends(rate_limit("project_detail")),
):
    """Serve a project's screenshot from same-origin with SSRF protection and caching."""
    try:
        parsed_id = int(project_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Screenshot not found") from None
    if not in_int64_range(parsed_id):
        raise HTTPException(status_code=404, detail="Screenshot not found")
    project = db.query(Project).filter(Project.id == parsed_id).first()
    if not project or not project.image_url:
        raise HTTPException(status_code=404, detail="Screenshot not found")

    global _SCREENSHOT_CACHE_BYTES
    cache_key = (project.id, project.image_url)
    cached = _SCREENSHOT_CACHE.get(cache_key)
    if cached is None:
        try:
            data, media_type = _fetch_screenshot_bytes(project.image_url)
        except Exception:
            raise HTTPException(status_code=404, detail="Screenshot unavailable") from None
        while _SCREENSHOT_CACHE and (
            len(_SCREENSHOT_CACHE) >= _SCREENSHOT_CACHE_MAX
            or _SCREENSHOT_CACHE_BYTES + len(data) > _SCREENSHOT_CACHE_MAX_BYTES
        ):
            evicted_key = next(iter(_SCREENSHOT_CACHE))
            evicted_data, _ = _SCREENSHOT_CACHE.pop(evicted_key)
            _SCREENSHOT_CACHE_BYTES -= len(evicted_data)
        _SCREENSHOT_CACHE[cache_key] = (data, media_type)
        _SCREENSHOT_CACHE_BYTES += len(data)
    else:
        data, media_type = cached

    return FastAPIResponse(
        content=data,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )

