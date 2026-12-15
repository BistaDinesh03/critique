"""Email delivery for Critique via Resend.

This module renders and sends Critique transactional/notification emails.
It keeps delivery behavior unchanged while centralizing shared branding/layout.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import html
import logging
import threading
from urllib.parse import quote, urlparse

from app.config import settings

logger = logging.getLogger(__name__)

EMAIL_SEND_TIMEOUT_SECONDS: float = 10.0
NOTIFICATION_SEND_TIMEOUT_SECONDS: float = 10.0

_FONT = "font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;"
_BRAND_BLUE = "#2563eb"
_BG = "#f6f6f3"
_CARD_BORDER = "#ecece8"
_TEXT = "#16181a"
_MUTED = "#6b6b66"
_BODY_TEXT = "#555555"


def _build_client():
    """Return a configured Resend client.

    Kept as a separate function so tests can monkeypatch it to inject a
    fake client without importing the resend package or making any
    network call.
    """
    import resend

    resend.api_key = settings.RESEND_API_KEY
    return resend.Emails


def _build_notification_client():
    """Return a configured Resend client for maker notifications.

    Kept separate from ``_build_client`` so login-email tests and notification
    tests can mock the two paths independently. No network call happens here.
    """
    import resend

    resend.api_key = settings.RESEND_API_KEY
    return resend.Emails


def _app_base_url() -> str:
    """Normalized APP_URL with trailing slash stripped.

    Empty string if APP_URL is unset. Operator configuration is trusted;
    callers that interpolate it into HTML must escape.
    """
    return (settings.APP_URL or "").rstrip("/")


def _app_display_host() -> str:
    """Host portion of APP_URL for human-readable display (e.g. footer text).

    Falls back to the full base if no netloc can be parsed.
    """
    base = _app_base_url()
    if not base:
        return "Critique"
    parsed = urlparse(base)
    return parsed.netloc or base


def _build_login_url(raw_token: str) -> str:
    """Build the magic-link URL from configured APP_URL and a raw token."""
    return f"{_app_base_url()}/auth/email/verify?token={quote(raw_token, safe='')}"


def _build_verification_url(raw_token: str) -> str:
    """Build the notification-email verification URL from APP_URL and a token."""
    return f"{_app_base_url()}/auth/email/verify-notification?token={quote(raw_token, safe='')}"


def _notification_results_url(project_id: int) -> str:
    """Build the authenticated results link from configured APP_URL."""
    return f"{_app_base_url()}/project/{int(project_id)}/results"


def _notification_preferences_url(token: str) -> str:
    """Build the opaque-token preferences link from configured APP_URL."""
    return f"{_app_base_url()}/email-preferences?token={quote(token, safe='')}"


def _safe_subject_text(value: str, limit: int = 80) -> str:
    """Collapse whitespace and cap length so project titles stay header-safe."""
    collapsed = " ".join(str(value or "").split())
    if not collapsed:
        return "your project"
    return collapsed[:limit]


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _render_button(label: str, url: str, *, align: str = "center", compact: bool = False) -> str:
    safe_label = _esc(label)
    safe_url = _esc(url)
    padding = "11px 20px" if compact else "15px 28px"
    font_size = "14px" if compact else "15px"
    return (
        '<table role="presentation" class="critique-button" width="100%" '
        f'cellpadding="0" cellspacing="0" border="0"><tr><td align="{_esc(align)}">'
        '<table role="presentation" class="critique-button-inner" cellpadding="0" '
        'cellspacing="0" border="0"><tr>'
        f'<td bgcolor="{_BRAND_BLUE}" style="background:{_BRAND_BLUE};border-radius:6px;">'
        f'<a href="{safe_url}" style="display:inline-block;padding:{padding};{_FONT}'
        f'font-size:{font_size};font-weight:600;line-height:20px;color:#ffffff;'
        f'text-decoration:none;">{safe_label}</a>'
        "</td></tr></table></td></tr></table>"
    )


def _render_email_shell(
    *,
    title: str,
    preheader: str,
    eyebrow: str,
    heading: str,
    intro: str,
    body_html: str,
    cta_label: str | None = None,
    cta_url: str | None = None,
    cta_note: str | None = None,
    cta_note_html: str | None = None,
    footer_reason: str,
    footer_links_html: str = "",
) -> str:
    """Render a shared Critique email shell (email-client-safe, inline CSS).

    ``cta_note`` is plain text and is escaped by default. Use ``cta_note_html``
    only for trusted, already-safe internal HTML fragments.
    """
    base = _app_base_url()
    logo_src = _esc(f"{base}/static/logo.png" if base else "/static/logo.png")
    brand_href = _esc(base or "#")
    footer_text = _esc(_app_display_host())
    cta_html = _render_button(cta_label, cta_url) if cta_label and cta_url else ""
    if cta_note_html:
        cta_note_content = cta_note_html
    elif cta_note:
        cta_note_content = _esc(cta_note)
    else:
        cta_note_content = ""
    cta_note_block = (
        f'<p style="margin:16px 0 0 0;font-size:13px;line-height:20px;color:{_MUTED};">{cta_note_content}</p>'
        if cta_note_content
        else ""
    )
    footer_links_block = (
        f'<p style="margin:0;font-size:13px;line-height:20px;color:{_MUTED};">{footer_links_html}</p>'
        if footer_links_html
        else ""
    )
    return (
        "<!DOCTYPE html>"
        '<html lang="en"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light only">'
        f"<title>{_esc(title)}</title>"
        "<style>"
        "@media only screen and (max-width:620px){"
        ".critique-card{width:100%!important;border-radius:0!important;}"
        ".critique-head{padding:24px 24px 18px 24px!important;}"
        ".critique-pad{padding:28px 24px 4px 24px!important;}"
        ".critique-foot{padding:22px 24px 26px 24px!important;}"
        ".critique-title{font-size:24px!important;line-height:32px!important;}"
        ".critique-rule{padding:0 24px!important;}"
        ".critique-button-inner{width:100%!important;}"
        ".critique-button-inner a{display:block!important;width:auto!important;text-align:center!important;}"
        "}"
        "</style>"
        "</head>"
        f'<body style="margin:0;padding:0;background:{_BG};-webkit-text-size-adjust:100%;color-scheme:light only;">'
        f'<div style="display:none;max-height:0;overflow:hidden;font-size:1px;color:{_BG};line-height:1px;mso-hide:all;">{_esc(preheader)}</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{_BG};padding:28px 16px;">'
        "<tr><td align=\"center\">"
        f'<table role="presentation" class="critique-card" width="600" cellpadding="0" cellspacing="0" border="0" '
        f'style="max-width:600px;width:100%;background:#ffffff;border:1px solid {_CARD_BORDER};border-radius:10px;overflow:hidden;">'
        '<tr><td class="critique-head" style="padding:28px 40px 22px 40px;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td style="vertical-align:middle;padding-right:11px;"><img src="{logo_src}" alt="" width="30" height="30" style="display:block;border:0;text-decoration:none;"></td>'
        f'<td style="vertical-align:middle;{_FONT}font-size:17px;font-weight:600;letter-spacing:-0.01em;color:{_TEXT};">Critique</td>'
        "</tr></table></td></tr>"
        '<tr><td class="critique-rule" style="padding:0 40px;"><div style="height:1px;background:#eeeeec;line-height:1px;font-size:1px;">&nbsp;</div></td></tr>'
        f'<tr><td class="critique-pad" style="padding:36px 40px 8px 40px;{_FONT}">'
        f'<p style="margin:0 0 14px 0;font-size:11px;line-height:16px;font-weight:700;letter-spacing:1.6px;color:#166534;">'
        f'<span style="color:#56e83f;font-size:12px;line-height:16px;">&#9679;</span>&nbsp;&nbsp;{_esc(eyebrow)}</p>'
        f'<h1 class="critique-title" style="margin:0 0 12px 0;font-size:28px;line-height:36px;font-weight:600;letter-spacing:-0.02em;color:#111111;">{_esc(heading)}</h1>'
        f'<p style="margin:0 0 24px 0;font-size:16px;line-height:26px;color:{_BODY_TEXT};">{_esc(intro)}</p>'
        f"{body_html}"
        f"{cta_html}"
        f"{cta_note_html}"
        "</td></tr>"
        '<tr><td class="critique-rule" style="padding:0 40px;"><div style="height:1px;background:#eeeeec;line-height:1px;font-size:1px;">&nbsp;</div></td></tr>'
        f'<tr><td class="critique-foot" bgcolor="#fbfbf9" style="background:#fbfbf9;padding:24px 40px 28px 40px;{_FONT}">'
        f'<p style="margin:0 0 10px 0;font-size:13px;line-height:20px;color:{_MUTED};">{_esc(footer_reason)}</p>'
        f"{footer_links_block}"
        f'<p style="margin:18px 0 0 0;font-size:12px;line-height:18px;color:{_MUTED};">'
        f'<img src="{logo_src}" alt="" width="14" height="14" style="display:inline-block;vertical-align:middle;border:0;text-decoration:none;">'
        f'&nbsp;<a href="{brand_href}" style="color:{_MUTED};text-decoration:none;">Critique &middot; {footer_text}</a></p>'
        "</td></tr></table></td></tr></table></body></html>"
    )


def _render_text_email(
    *,
    eyebrow: str,
    heading: str,
    intro: str,
    body_lines: list[str],
    cta_label: str | None = None,
    cta_url: str | None = None,
    footer_reason: str,
    footer_links: list[tuple[str, str]] | None = None,
) -> str:
    base = _app_base_url() or "Critique"
    lines: list[str] = ["Critique", eyebrow, "", heading, "", intro, ""]
    lines.extend([line for line in body_lines if line is not None])
    if cta_label and cta_url:
        if lines and lines[-1] != "":
            lines.append("")
        lines.append(f"{cta_label}: {cta_url}")
    lines.extend(["", footer_reason])
    for label, url in footer_links or []:
        lines.append(f"{label}: {url}")
    lines.extend(["", f"Critique · {base}"])
    return "\n".join(lines).rstrip() + "\n"


# ===== sign-in magic link =====

def _render_email_html(login_url: str) -> str:
    """Render the magic-link sign-in email. No user-controlled content interpolated."""
    safe_url = _esc(login_url)
    body_html = (
        f'<p style="margin:0 0 8px 0;font-size:14px;line-height:22px;color:{_MUTED};">This link expires in 15 minutes and can only be used once.</p>'
        f'<p style="margin:0 0 8px 0;font-size:14px;line-height:22px;color:{_MUTED};">If the button doesn\'t work, copy and paste this URL into your browser:</p>'
        f'<p style="margin:0 0 24px 0;word-break:break-all;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;line-height:20px;">'
        f'<a href="{safe_url}" style="color:{_BRAND_BLUE};text-decoration:underline;">{safe_url}</a></p>'
    )
    return _render_email_shell(
        title="Your Critique sign-in link",
        preheader="Your secure sign-in link for Critique. Expires in 15 minutes.",
        eyebrow="SIGN IN",
        heading="Your Critique sign-in link",
        intro="You requested a secure sign-in link for Critique. Use the button below to continue.",
        body_html=body_html,
        cta_label="Continue to Critique",
        cta_url=login_url,
        cta_note="For your security, this link works once and expires in 15 minutes.",
        footer_reason="You received this email because someone requested a sign-in link for this address. If it wasn't you, you can safely ignore this message.",
    )


def _render_email_text(login_url: str) -> str:
    """Plain-text fallback. No user-controlled content interpolated."""
    return _render_text_email(
        eyebrow="SIGN IN",
        heading="Your Critique sign-in link",
        intro="You requested a secure sign-in link for Critique. Open the link below to continue:",
        body_lines=[
            "This link expires in 15 minutes and can only be used once.",
            "If you didn't request this, you can safely ignore this message.",
        ],
        cta_label="Continue to Critique",
        cta_url=login_url,
        footer_reason="You received this email because someone requested a sign-in link for this address. If it wasn't you, you can safely ignore this message.",
    )


def send_login_link(to_email: str, raw_token: str, timeout: float = EMAIL_SEND_TIMEOUT_SECONDS) -> bool:
    """Send the magic-link email with a bounded deadline.

    Returns True if the provider accepted the send, False otherwise.
    Never raises. Never logs the token or the recipient address.
    """
    if not settings.RESEND_API_KEY:
        logger.error("send_login_link: RESEND_API_KEY is not configured")
        return False
    if not settings.EMAIL_FROM:
        logger.error("send_login_link: EMAIL_FROM is not configured")
        return False

    login_url = _build_login_url(raw_token)

    try:
        client = _build_client()
        payload = {
            "from": settings.EMAIL_FROM,
            "to": [to_email],
            "subject": "Your Critique sign-in link",
            "reply_to": settings.EMAIL_FROM,
            "html": _render_email_html(login_url),
            "text": _render_email_text(login_url),
        }
        send_ok = False
        send_exc = None

        def _worker():
            nonlocal send_ok, send_exc
            try:
                client.send(payload)
                send_ok = True
            except Exception as e:
                send_exc = e

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        thread.join(timeout=timeout)

        if thread.is_alive():
            logger.error("send_login_link: provider call timed out after %s seconds", timeout)
            return False

        if send_exc is not None:
            raise send_exc

        return send_ok
    except Exception:
        # Log the failure without including the token or recipient.
        logger.exception("send_login_link: provider call failed")
        return False


# ===== notification email verification =====

def _render_verification_html(verify_url: str) -> str:
    """Render the notification-email verification message. No user content."""
    safe_url = _esc(verify_url)
    body_html = (
        f'<p style="margin:0 0 8px 0;font-size:14px;line-height:22px;color:{_MUTED};">This link expires in 15 minutes and can only be used once. It confirms this address for Critique feedback notifications on your account; it does not sign you in.</p>'
        f'<p style="margin:0 0 8px 0;font-size:14px;line-height:22px;color:{_MUTED};">If the button doesn\'t work, copy and paste this URL into your browser:</p>'
        f'<p style="margin:0 0 24px 0;word-break:break-all;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;line-height:20px;">'
        f'<a href="{safe_url}" style="color:{_BRAND_BLUE};text-decoration:underline;">{safe_url}</a></p>'
    )
    return _render_email_shell(
        title="Verify your email for Critique notifications",
        preheader="Verify this email address for Critique feedback notifications. Expires in 15 minutes.",
        eyebrow="EMAIL VERIFICATION",
        heading="Verify your email address",
        intro="You asked to use this address for Critique feedback notifications. Confirm it below.",
        body_html=body_html,
        cta_label="Verify email address",
        cta_url=verify_url,
        cta_note="For your security, this link works once and expires in 15 minutes.",
        footer_reason="You received this email because it was added to a Critique account. If it wasn't you, you can safely ignore this message — nothing will be connected.",
    )


def _render_verification_text(verify_url: str) -> str:
    """Plain-text fallback. No user-controlled content interpolated."""
    return _render_text_email(
        eyebrow="EMAIL VERIFICATION",
        heading="Verify your email address",
        intro="You asked to use this address for Critique feedback notifications. Open the link below to confirm it:",
        body_lines=[
            "This link expires in 15 minutes and can only be used once.",
            "If you didn't request this, you can safely ignore this message.",
        ],
        cta_label="Verify email address",
        cta_url=verify_url,
        footer_reason="You received this email because it was added to a Critique account. If it wasn't you, you can safely ignore this message — nothing will be connected.",
    )


def send_verification_link(to_email: str, raw_token: str, timeout: float = EMAIL_SEND_TIMEOUT_SECONDS) -> bool:
    """Send a notification-email verification message. Mirrors send_login_link.

    Returns True only if the provider accepted the send. Never raises and
    never logs the token or the recipient address.
    """
    if not settings.RESEND_API_KEY:
        logger.error("send_verification_link: RESEND_API_KEY is not configured")
        return False
    if not settings.EMAIL_FROM:
        logger.error("send_verification_link: EMAIL_FROM is not configured")
        return False

    verify_url = _build_verification_url(raw_token)

    try:
        client = _build_client()
        payload = {
            "from": settings.EMAIL_FROM,
            "to": [to_email],
            "subject": "Verify your email for Critique notifications",
            "reply_to": settings.EMAIL_FROM,
            "html": _render_verification_html(verify_url),
            "text": _render_verification_text(verify_url),
        }
        send_ok = False
        send_exc = None

        def _worker():
            nonlocal send_ok, send_exc
            try:
                client.send(payload)
                send_ok = True
            except Exception as e:
                send_exc = e

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        thread.join(timeout=timeout)

        if thread.is_alive():
            logger.error("send_verification_link: provider call timed out after %s seconds", timeout)
            return False

        if send_exc is not None:
            raise send_exc

        return send_ok
    except Exception:
        # Log the failure without including the token or recipient.
        logger.exception("send_verification_link: provider call failed")
        return False


# ===== weekly project digest =====

def _render_digest_html(digests: list[dict], preferences_url: str) -> str:
    """Render HTML summary for weekly project digests."""
    items = []
    for digest in digests:
        title = _esc(str(digest.get("project_title") or "Untitled project"))
        total = int(digest.get("total") or 0)
        noun = "response" if total == 1 else "responses"
        clarity = digest.get("clarity") or {}
        very_clear = clarity.get("very_clear", 0)
        mostly_clear = clarity.get("mostly_clear", 0)
        confusing = clarity.get("confusing", 0)
        results_url = _esc(_notification_results_url(int(digest["project_id"])))
        items.append(
            "<li style=\"margin:0 0 18px 0;padding:0 0 18px 0;border-bottom:1px solid #eeeeec;\">"
            f"<div style=\"font-size:16px;line-height:24px;color:{_TEXT};font-weight:600;\">{title}</div>"
            f"<div style=\"font-size:14px;line-height:22px;color:{_BODY_TEXT};margin-top:4px;margin-bottom:10px;\">{total} new {noun} "
            f"(very clear {very_clear}%, mostly clear {mostly_clear}%, confusing {confusing}%)</div>"
            f"{_render_button('View results', _notification_results_url(int(digest['project_id'])), align='left', compact=True)}"
            "</li>"
        )
    body_list = "".join(items) or f"<li style=\"color:{_MUTED};\">No new responses.</li>"
    safe_preferences = _esc(preferences_url)
    body_html = (
        f'<p style="margin:0 0 10px 0;font-size:10px;line-height:14px;font-weight:700;letter-spacing:1.5px;color:{_MUTED};">PROJECTS WITH NEW FEEDBACK</p>'
        f'<ul style="margin:0;padding:0;list-style:none;">{body_list}</ul>'
        f'<p style="margin:20px 0 0 0;font-size:13px;line-height:20px;color:{_MUTED};">Only aggregate counts and clarity percentages are included. Written feedback and reviewer identities are never included in email.</p>'
    )
    footer_links_html = (
        f'<a href="{safe_preferences}" style="color:{_MUTED};text-decoration:underline;">Notification preferences</a>'
        '&nbsp;&nbsp;&middot;&nbsp;&nbsp;'
        f'<a href="{safe_preferences}" style="color:{_MUTED};text-decoration:underline;">Turn off digest emails</a>'
    )
    return _render_email_shell(
        title="Your weekly Critique digest",
        preheader="Your latest summary of new feedback across your projects.",
        eyebrow="WEEKLY DIGEST",
        heading="Your latest feedback summary",
        intro="Here’s your latest summary of new feedback across your projects.",
        body_html=body_html,
        footer_reason="You received this because feedback digest emails are on for your Critique account. No marketing, ever.",
        footer_links_html=footer_links_html,
    )


def _render_digest_text(digests: list[dict], preferences_url: str) -> str:
    """Render plain-text summary for weekly project digests."""
    body_lines: list[str] = []
    for digest in digests:
        title = str(digest.get("project_title") or "Untitled project")
        total = int(digest.get("total") or 0)
        noun = "response" if total == 1 else "responses"
        clarity = digest.get("clarity") or {}
        results_url = _notification_results_url(int(digest["project_id"]))
        body_lines.append(
            f"- {title}: {total} new {noun} "
            f"(very clear {clarity.get('very_clear', 0)}%, "
            f"mostly clear {clarity.get('mostly_clear', 0)}%, "
            f"confusing {clarity.get('confusing', 0)}%)"
        )
        body_lines.append(f"  View results: {results_url}")
    body_lines.append("")
    body_lines.append("Only aggregate counts and clarity percentages are included. Written feedback and reviewer identities are never included in email.")
    return _render_text_email(
        eyebrow="WEEKLY DIGEST",
        heading="Your latest feedback summary",
        intro="Here’s your latest summary of new feedback across your projects.",
        body_lines=body_lines,
        footer_reason="You received this because feedback digest emails are on for your Critique account. No marketing, ever.",
        footer_links=[
            ("Notification preferences", preferences_url),
            ("Turn off digest emails", preferences_url),
        ],
    )


def _send_digest_payload(
    payload: dict,
    *,
    idempotency_key: str,
    timeout: float,
) -> tuple[str, str | None]:
    """Return ``(outcome, error_code)`` where outcome is sent/timeout/failed.

    The provider call runs on a bounded daemon thread. If the timeout expires,
    the thread is intentionally not cancelled: the request may still complete,
    so the caller must treat the outcome as ambiguous (``timeout``), not as a
    confirmed failure.
    """
    try:
        client = _build_client()
    except Exception as exc:
        logger.error(
            "send_weekly_digest: provider call failed error_type=%s",
            type(exc).__name__,
        )
        return "failed", "provider_error"

    send_ok = False
    send_exc: Exception | None = None

    def _worker() -> None:
        nonlocal send_ok, send_exc
        try:
            send_async = getattr(client, "send_async", None)
            if send_async is not None:
                asyncio.run(
                    send_async(payload, {"idempotency_key": idempotency_key[:256]})
                )
            else:
                client.send(payload)
            send_ok = True
        except Exception as exc:  # pragma: no cover - exercised via caller assertions
            send_exc = exc

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    thread.join(timeout=timeout)

    if thread.is_alive():
        logger.error("send_weekly_digest: provider call timed out after %s seconds", timeout)
        return "timeout", "timeout"

    if send_exc is not None:
        logger.error(
            "send_weekly_digest: provider call failed error_type=%s",
            type(send_exc).__name__,
        )
        return "failed", "provider_error"

    return ("sent", None) if send_ok else ("failed", "provider_error")


def send_weekly_digest(
    to_email: str,
    digests: list[dict],
    *,
    preferences_token: str,
    idempotency_key: str,
    timeout: float = EMAIL_SEND_TIMEOUT_SECONDS,
) -> tuple[str, str | None]:
    """Dispatch a weekly digest email via the configured Resend client seam.

    Returns ``(outcome, error_code)`` with outcome ``sent``, ``timeout``, or
    ``failed``. ``timeout`` is deliberately distinct from ``failed``: the
    provider request may still complete, so the caller must not release its
    week claim. Never raises and never logs recipient addresses or private
    feedback text.
    """
    if not digests:
        return "failed", "empty_digest"
    if not settings.RESEND_API_KEY:
        logger.error("send_weekly_digest: RESEND_API_KEY is not configured")
        return "failed", "provider_not_configured"

    sender = (settings.NOTIFICATIONS_EMAIL_FROM or settings.EMAIL_FROM or "").strip()
    if not sender:
        logger.error("send_weekly_digest: sender email is not configured")
        return "failed", "sender_not_configured"
    if not to_email or "@" not in to_email:
        return "failed", "missing_recipient"

    total_responses = sum(int(d.get("total") or 0) for d in digests)
    noun = "response" if total_responses == 1 else "responses"
    preferences_url = _notification_preferences_url(preferences_token)
    payload = {
        "from": sender,
        "to": [to_email],
        "subject": f"Weekly Critique digest: {total_responses} new {noun}",
        "html": _render_digest_html(digests, preferences_url),
        "text": _render_digest_text(digests, preferences_url),
    }
    return _send_digest_payload(
        payload,
        idempotency_key=idempotency_key,
        timeout=timeout,
    )


# ===== maker feedback notifications =====

def _notification_copy(*, response_count: int, kind: str) -> tuple[str, str, str, str]:
    """Return the editorial copy tuple: label, headline, supporting, count."""
    count = max(0, int(response_count))
    if count == 0:
        count_label = "No new responses"
        label = "FEEDBACK UPDATE"
        headline = "Nothing new on your project right now."
    else:
        count_label = "1 new response" if count == 1 else f"{count} new responses"
        if kind == "digest":
            label = "FEEDBACK DIGEST"
            headline = "One more response since your last update." if count == 1 else "New responses since your last update."
        else:
            label = "NEW FEEDBACK"
            headline = "Your project has a new response." if count == 1 else "Your project has new responses."
    supporting = "People have taken a look at your project. See what they thought."
    return label, headline, supporting, count_label


def _render_notification_html(
    *,
    project_title: str,
    response_count: int,
    results_url: str,
    preferences_url: str,
    kind: str,
) -> str:
    """Render the feedback notification email.

    Only the project title and URLs are interpolated, and all are escaped for
    text and attribute contexts. No reviewer data or written feedback is ever
    passed to this function.
    """
    safe_title = _esc(project_title)
    safe_results = _esc(results_url)
    safe_preferences = _esc(preferences_url)
    label, headline, supporting, count_label = _notification_copy(response_count=response_count, kind=kind)
    preheader = f"{count_label} on your project. Written feedback stays private."
    body_html = (
        f'<p style="margin:0 0 6px 0;font-size:10px;line-height:14px;font-weight:700;letter-spacing:1.5px;color:{_MUTED};">PROJECT</p>'
        f'<p style="margin:0 0 8px 0;font-size:19px;line-height:27px;font-weight:600;letter-spacing:-0.01em;color:{_TEXT};word-wrap:break-word;">{safe_title}</p>'
        f'<p style="margin:0 0 24px 0;font-size:15px;line-height:23px;color:{_BODY_TEXT};"><strong style="color:{_TEXT};font-weight:600;">{_esc(count_label)}</strong></p>'
    )
    footer_links_html = (
        f'<a href="{safe_preferences}" style="color:{_MUTED};text-decoration:underline;">Notification preferences</a>'
        '&nbsp;&nbsp;&middot;&nbsp;&nbsp;'
        f'<a href="{safe_preferences}" style="color:{_MUTED};text-decoration:underline;">Turn off notifications</a>'
    )
    return _render_email_shell(
        title="New feedback on Critique",
        preheader=preheader,
        eyebrow=label,
        heading=headline,
        intro=supporting,
        body_html=body_html,
        cta_label="Read your feedback",
        cta_url=results_url,
        cta_note_html="Your written feedback is private &mdash; only you can read it on your results page.",
        footer_reason="You received this because feedback notifications are on for your Critique account. No marketing, ever.",
        footer_links_html=footer_links_html,
    )


def _render_notification_text(
    *,
    project_title: str,
    response_count: int,
    results_url: str,
    preferences_url: str,
    kind: str,
) -> str:
    """Plain-text fallback with the same facts and no private content."""
    label, headline, supporting, count_label = _notification_copy(response_count=response_count, kind=kind)
    return _render_text_email(
        eyebrow=label,
        heading=headline,
        intro=supporting,
        body_lines=[
            project_title,
            count_label,
            "",
            "Your written feedback is private — only you can read it on your results page.",
        ],
        cta_label="Read your feedback",
        cta_url=results_url,
        footer_reason="You received this because feedback notifications are on for your Critique account. No marketing, ever.",
        footer_links=[
            ("Notification preferences", preferences_url),
            ("Turn off notifications", preferences_url),
        ],
    )


async def send_feedback_notification(
    *,
    to_email: str,
    project_id: int,
    project_title: str,
    response_count: int,
    preferences_token: str,
    kind: str,
    idempotency_key: str,
    timeout: float = NOTIFICATION_SEND_TIMEOUT_SECONDS,
) -> tuple[bool, str | None]:
    """Send one feedback notification through Resend. Never raises.

    Returns ``(delivered, error_code)``. The caller persists the error code,
    not the exception, and never puts recipient/content into logs.
    """
    if not settings.RESEND_API_KEY:
        logger.error("send_feedback_notification: RESEND_API_KEY is not configured")
        return False, "provider_not_configured"
    if not settings.NOTIFICATIONS_EMAIL_FROM:
        logger.error("send_feedback_notification: NOTIFICATIONS_EMAIL_FROM is not configured")
        return False, "sender_not_configured"
    if not to_email or "@" not in to_email:
        return False, "missing_recipient"

    results_url = _notification_results_url(project_id)
    preferences_url = _notification_preferences_url(preferences_token)
    subject = f"New feedback for {_safe_subject_text(project_title)} — Critique"
    payload = {
        "from": settings.NOTIFICATIONS_EMAIL_FROM,
        "to": [to_email],
        "subject": subject,
        "html": _render_notification_html(
            project_title=project_title,
            response_count=response_count,
            results_url=results_url,
            preferences_url=preferences_url,
            kind=kind,
        ),
        "text": _render_notification_text(
            project_title=project_title,
            response_count=response_count,
            results_url=results_url,
            preferences_url=preferences_url,
            kind=kind,
        ),
    }
    options = {"idempotency_key": idempotency_key[:256]}

    try:
        client = _build_notification_client()
        send_async = getattr(client, "send_async", None)
        if send_async is not None:
            await asyncio.wait_for(send_async(payload, options), timeout=timeout)
        else:
            # Local/legacy SDK fallback. Production pins a version with
            # send_async, so the request path never blocks on the provider.
            await asyncio.to_thread(client.send, payload)
        return True, None
    except asyncio.TimeoutError:
        logger.error("send_feedback_notification: provider call timed out")
        return False, "timeout"
    except Exception:
        logger.exception("send_feedback_notification: provider call failed")
        return False, "provider_error"
