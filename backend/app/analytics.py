import hashlib
import logging
import re
import secrets
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import AnalyticsEvent, AnalyticsIdentityLink, Project

logger = logging.getLogger(__name__)

VISITOR_COOKIE_NAME = "critique_visitor"
VISITOR_COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 year
_VISITOR_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def _is_valid_visitor_id(visitor_id: str) -> bool:
    return bool(visitor_id and isinstance(visitor_id, str) and _VISITOR_ID_PATTERN.match(visitor_id))


def _generate_visitor_id() -> str:
    return secrets.token_hex(16)


def get_or_create_visitor_id(request) -> str:
    visitor_id = request.cookies.get(VISITOR_COOKIE_NAME)
    if not _is_valid_visitor_id(visitor_id):
        visitor_id = _generate_visitor_id()
    return visitor_id


def set_visitor_cookie(response, visitor_id: str):
    response.set_cookie(
        VISITOR_COOKIE_NAME,
        visitor_id,
        max_age=VISITOR_COOKIE_MAX_AGE,
        # The visitor ID is read server-side; client-side analytics never reads it.
        httponly=True,
        samesite="lax",
        secure=settings.SESSION_COOKIE_SECURE,
    )


def track_event(
    db: Session,
    event_name: str,
    visitor_id: str,
    user_id: int = None,
    project_id: int = None,
    event_key: str = None,
    project_verified: bool = False,
) -> bool:
    # Validate project_id refers to an existing project when provided. Callers
    # that have already verified the project in this transaction may skip the
    # duplicate lookup.
    if project_id is not None and not project_verified:
        exists = db.query(Project.id).filter(Project.id == project_id).first()
        if exists is None:
            return False
    # Only a digest of the client's key is stored, so the column cannot carry
    # text the client chose.
    key_digest = hashlib.sha256(event_key.encode()).hexdigest() if event_key else None
    try:
        event = AnalyticsEvent(
            event_name=event_name,
            visitor_id=visitor_id,
            user_id=user_id,
            project_id=project_id,
            created_at=datetime.now(timezone.utc),
            event_key=key_digest,
        )
        db.add(event)
        db.commit()
        return True
    except Exception as exc:
        db.rollback()
        if isinstance(exc, IntegrityError) and key_digest is not None:
            try:
                if db.query(AnalyticsEvent.id).filter(AnalyticsEvent.event_key == key_digest).first():
                    return True  # a retry of an event that was already stored
            except Exception:
                db.rollback()
        # The exception's text can carry the row's values (visitor id, user id),
        # so only its type is logged.
        logger.warning("Analytics event was not stored (%s)", type(exc).__name__)
        return False


def record_first_feedback_event(project_id: int, owner_id: int) -> bool:
    """Record ``first_feedback_received`` in its own database session.

    This event is authoritative, but it must never decide whether the feedback
    response itself survives. It therefore runs *after* the response
    transaction commits, in an independent session, and it never raises: a
    failed analytics write is logged and the caller keeps its 201.

    The event is attributed to the project owner with a system-generated
    visitor id, never the reviewer's cookie. The existence guard keeps the
    event idempotent if this is called again for the same project (for
    example, after a retry or an older event already exists).

    Returns True when the event is present (recorded now or already stored).
    """
    db = SessionLocal()
    try:
        existing = (
            db.query(AnalyticsEvent.id)
            .filter(
                AnalyticsEvent.project_id == project_id,
                AnalyticsEvent.event_name == "first_feedback_received",
            )
            .first()
        )
        if existing is not None:
            return True
        return track_event(
            db=db,
            event_name="first_feedback_received",
            visitor_id=secrets.token_hex(16),  # system ID; never reviewer cookie
            user_id=owner_id,
            project_id=project_id,
        )
    except Exception as exc:
        # Exception text can carry stored values, so only the type is logged.
        logger.warning("First-feedback event was not stored (%s)", type(exc).__name__)
        return False
    finally:
        db.close()


def link_visitor_to_user(db: Session, visitor_id: str, user_id: int) -> bool:
    """Persist an opaque (visitor_id, user_id) link in an isolated session."""
    if not _is_valid_visitor_id(visitor_id) or not user_id:
        return False
    link_db = SessionLocal()
    try:
        existing = (
            link_db.query(AnalyticsIdentityLink.id)
            .filter(
                AnalyticsIdentityLink.visitor_id == visitor_id,
                AnalyticsIdentityLink.user_id == user_id,
            )
            .first()
        )
        if existing is not None:
            return True
        link_db.add(AnalyticsIdentityLink(visitor_id=visitor_id, user_id=user_id))
        link_db.commit()
        return True
    except IntegrityError:
        link_db.rollback()
        return True
    except Exception as exc:
        link_db.rollback()
        logger.warning("Analytics identity link was not stored (%s)", type(exc).__name__)
        return False
    finally:
        link_db.close()


def resolve_event_person_id(event, visitor_to_user_map: dict):
    """Resolve an event to a user_id if known, or None for unlinked/anonymous."""
    if getattr(event, "user_id", None) is not None:
        return event.user_id
    visitor_id = getattr(event, "visitor_id", None)
    if visitor_id and visitor_id in visitor_to_user_map:
        return visitor_to_user_map[visitor_id]
    return None
