from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.csrf import require_csrf
from app.database import get_db
from app.models import User
from app.notifications import (
    cancel_pending_notifications_for_user,
    get_or_create_preferences,
    get_preferences_by_token,
    rotate_preference_token,
    usable_email,
    wake_notification_dispatcher,
)
from app.rate_limit import rate_limit
from app.schemas import (
    NotificationPreferencesOut,
    NotificationPreferencesUpdate,
    TokenPreferencesOut,
    TokenPreferencesUpdate,
)

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _email_flags(user) -> dict:
    """Booleans about the stored address; never the address itself."""
    if user is None:
        return {"has_usable_email": False, "has_email": False, "email_verified": False}
    return {
        "has_usable_email": usable_email(user) is not None,
        "has_email": bool((user.email or "").strip()),
        "email_verified": bool(user.email) and getattr(user, "email_verified_at", None) is not None,
    }


def _prefs_out(db: Session, user: User) -> NotificationPreferencesOut:
    pref = get_or_create_preferences(db, user.id)
    db.commit()
    return NotificationPreferencesOut(
        feedback_emails_enabled=bool(pref.feedback_emails_enabled),
        digest_enabled=bool(pref.digest_enabled),
        **_email_flags(user),
    )


@router.get("/preferences", response_model=NotificationPreferencesOut)
def get_my_notification_preferences(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return the signed-in maker's notification preferences."""
    return _prefs_out(db, user)


@router.put("/preferences", response_model=TokenPreferencesOut)
def update_my_notification_preferences(
    update: NotificationPreferencesUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    _: None = Depends(require_csrf),
    __: None = Depends(rate_limit("notification_preferences")),
):
    """Update preferences for the signed-in maker and rotate email links."""
    pref = get_or_create_preferences(db, user.id)
    pref.feedback_emails_enabled = update.feedback_emails_enabled
    pref.digest_enabled = update.digest_enabled
    canceled = 0
    if not update.feedback_emails_enabled:
        canceled += cancel_pending_notifications_for_user(db, user.id)
    elif not update.digest_enabled:
        canceled += cancel_pending_notifications_for_user(db, user.id, {"digest"})
    token = rotate_preference_token(db, user.id)
    if canceled:
        # rotate_preference_token committed the cancellation; now let a
        # sleeping dispatcher drop any stale due-time timer.
        wake_notification_dispatcher()
    return TokenPreferencesOut(
        feedback_emails_enabled=bool(pref.feedback_emails_enabled),
        digest_enabled=bool(pref.digest_enabled),
        **_email_flags(user),
        token=token,
    )


@router.get("/preferences/token", response_model=NotificationPreferencesOut)
def get_token_notification_preferences(
    token: str,
    db: Session = Depends(get_db),
    _: None = Depends(rate_limit("notification_token")),
):
    """Read preferences using only the opaque token from an email link."""
    pref, reason = get_preferences_by_token(db, token)
    if reason == "expired":
        raise HTTPException(status_code=410, detail="This preference link has expired")
    if pref is None:
        raise HTTPException(status_code=404, detail="Invalid preference link")
    user = db.get(User, pref.user_id)
    return NotificationPreferencesOut(
        feedback_emails_enabled=bool(pref.feedback_emails_enabled),
        digest_enabled=bool(pref.digest_enabled),
        **_email_flags(user),
    )


@router.post("/preferences/token", response_model=TokenPreferencesOut)
def update_token_notification_preferences(
    update: TokenPreferencesUpdate,
    db: Session = Depends(get_db),
    _: None = Depends(rate_limit("notification_token")),
):
    """Explicitly change preferences through the emailed capability link."""
    pref, reason = get_preferences_by_token(db, update.token)
    if reason == "expired":
        raise HTTPException(status_code=410, detail="This preference link has expired")
    if pref is None:
        raise HTTPException(status_code=404, detail="Invalid preference link")

    pref.feedback_emails_enabled = update.feedback_emails_enabled
    pref.digest_enabled = update.digest_enabled
    canceled = 0
    if not update.feedback_emails_enabled:
        canceled = cancel_pending_notifications_for_user(db, pref.user_id)
    elif not update.digest_enabled:
        canceled = cancel_pending_notifications_for_user(db, pref.user_id, {"digest"})
    token = rotate_preference_token(db, pref.user_id)
    if canceled:
        wake_notification_dispatcher()
    user = db.get(User, pref.user_id)
    return TokenPreferencesOut(
        feedback_emails_enabled=bool(pref.feedback_emails_enabled),
        digest_enabled=bool(pref.digest_enabled),
        **_email_flags(user),
        token=token,
    )
