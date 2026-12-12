"""Email delivery for Critique via Resend.

One function: send_login_link. Called only by the email-auth routes.

Design notes:
- Never logs the token, the API key, or the recipient address.
- Returns True on success, False on any failure.
- Builds the magic link from settings.APP_URL, never from a hardcoded URL.
- The Resend client is created per call via _build_client() so tests can
  monkeypatch the seam without touching the network.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import html
import logging
from urllib.parse import quote, urlparse

from app.config import settings

logger = logging.getLogger(__name__)

EMAIL_SEND_TIMEOUT_SECONDS: float = 10.0


def _build_client():
    """Return a configured Resend client.

    Kept as a separate function so tests can monkeypatch it to inject a
    fake client without importing the resend package or making any
    network call.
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
    """Construct the magic-link URL from the configured APP_URL."""
    base = _app_base_url()
    return f"{base}/auth/email/verify?token={raw_token}"


# ===== blue header band + text wordmark email template =====
def _render_email_html(login_url: str) -> str:
    """Render the email body. No user-controlled content interpolated.

    Absolute URLs (logo, footer) are derived from settings.APP_URL.
    APP_URL is operator configuration and is therefore trusted, but we
    still HTML-escape it on interpolation to be defensive.
    """
    base = _app_base_url()
    logo_src = f"{base}/static/logo.png" if base else "/static/logo.png"
    footer_href = html.escape(base or "#", quote=True)
    footer_text = html.escape(_app_display_host())
    return (
        '<!DOCTYPE html>'
        '<html lang="en"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light only">'
        '<title>Your Critique sign-in link</title>'
        '</head>'
        '<body style="margin:0;padding:0;background:#f5f5f7;">'

        # Hidden preheader
        '<div style="display:none;max-height:0;overflow:hidden;'
        'font-size:1px;color:#f5f5f7;line-height:1px;">'
        'Your secure sign-in link for Critique. Expires in 15 minutes.'
        '</div>'

        # Outer wrapper
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="background:#f5f5f7;padding:32px 16px;">'
        '<tr><td align="center">'

        # Card
        '<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" '
        'style="max-width:600px;width:100%;background:#ffffff;'
        'border:1px solid #e5e7eb;border-radius:12px;overflow:hidden;">'

        # Blue header band with wordmark
        '<tr><td bgcolor="#2563eb" '
        'style="background:#2563eb;padding:20px 32px;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0">'
        '<tr>'
        '<td style="vertical-align:middle;padding-right:12px;">'
        '<img src="' + html.escape(logo_src, quote=True) + '" alt="Critique" '
        'width="28" height="28" '
        'style="display:block;border:0;outline:none;text-decoration:none;">'
        '</td>'
        '<td style="vertical-align:middle;">'
        '<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,'
        'Helvetica,Arial,sans-serif;font-size:18px;line-height:1.3;'
        'font-weight:700;color:#ffffff;letter-spacing:-0.01em;">'
        'Critique'
        '</div>'
        '</td>'
        '</tr>'
        '</table>'
        '</td></tr>'

        # Body
        '<tr><td style="padding:32px 32px 8px 32px;'
        'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
        'font-size:16px;line-height:24px;color:#111111;">'

        '<h1 style="margin:0 0 12px 0;font-size:24px;line-height:32px;'
        'font-weight:700;color:#111111;letter-spacing:-0.01em;">'
        'Your Critique sign-in link'
        '</h1>'

        '<p style="margin:0 0 28px 0;color:#374151;font-size:16px;line-height:24px;">'
        'You requested a sign-in link for Critique. Click the button below to continue.'
        '</p>'

        # Full-width CTA button
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        '<tr><td bgcolor="#2563eb" align="center" '
        'style="background:#2563eb;border-radius:8px;">'
        '<a href="' + login_url + '" '
        'style="display:block;padding:14px 24px;'
        'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
        'font-size:16px;font-weight:600;color:#ffffff;text-decoration:none;'
        'border-radius:8px;background:#2563eb;">'
        'Continue to Critique'
        '</a>'
        '</td></tr></table>'

        '<p style="margin:28px 0 8px 0;color:#6b7280;font-size:14px;line-height:20px;">'
        'This link expires in 15 minutes and can only be used once.'
        '</p>'

        '<p style="margin:0 0 8px 0;color:#6b7280;font-size:14px;line-height:20px;">'
        'If the button doesn\'t work, copy and paste this URL into your browser:'
        '</p>'

        '<p style="margin:0 0 32px 0;word-break:break-all;'
        'font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;'
        'font-size:13px;line-height:20px;">'
        '<a href="' + login_url + '" '
        'style="color:#2563eb;text-decoration:underline;">' + login_url + '</a>'
        '</p>'

        '</td></tr>'

        # Divider
        '<tr><td style="padding:0 32px;">'
        '<div style="height:1px;background:#e5e7eb;line-height:1px;font-size:1px;">&nbsp;</div>'
        '</td></tr>'

        # Footer
        '<tr><td style="padding:20px 32px 28px 32px;'
        'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
        'font-size:13px;line-height:20px;color:#9ca3af;">'
        'You received this email because someone requested a sign-in link for this address. '
        'If it wasn\'t you, you can safely ignore this message.'
        '<br><br>'
        'Critique &middot; '
        '<a href="' + footer_href + '" style="color:#9ca3af;text-decoration:underline;">'
        + footer_text +
        '</a>'
        '</td></tr>'

        '</table>'
        '</td></tr></table>'
        '</body></html>'
    )


def _render_email_text(login_url: str) -> str:
    """Plain-text fallback. No user-controlled content interpolated.

    The footer URL is derived from settings.APP_URL.
    """
    base = _app_base_url()
    footer = base or "Critique"
    return (
        "Critique\n"
        "========\n\n"
        "Your Critique sign-in link\n\n"
        "You requested a sign-in link for Critique. Open the link below to continue:\n\n"
        f"{login_url}\n\n"
        "This link expires in 15 minutes and can only be used once.\n\n"
        "You received this email because someone requested a sign-in link for this\n"
        "address. If it wasn't you, you can safely ignore this message.\n\n"
        "---\n"
        f"Critique \u00b7 {footer}\n"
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

        import threading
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


def _render_digest_html(digests: list[dict], preferences_url: str) -> str:
    """Render minimal HTML summary for weekly project digests."""
    items = []
    for digest in digests:
        title = html.escape(str(digest.get("project_title") or "Untitled project"), quote=True)
        total = int(digest.get("total") or 0)
        noun = "response" if total == 1 else "responses"
        clarity = digest.get("clarity") or {}
        very_clear = clarity.get("very_clear", 0)
        mostly_clear = clarity.get("mostly_clear", 0)
        confusing = clarity.get("confusing", 0)
        results_url = html.escape(
            _notification_results_url(int(digest["project_id"])),
            quote=True,
        )
        items.append(
            f"<li><strong>{title}</strong> &mdash; {total} new {noun} "
            f"(very clear {very_clear}%, mostly clear {mostly_clear}%, confusing {confusing}%) "
            f"&middot; <a href=\"{results_url}\">View results</a></li>"
        )
    body_list = "".join(items)
    safe_preferences = html.escape(preferences_url, quote=True)
    return (
        "<!DOCTYPE html><html><body style=\"font-family:sans-serif;color:#16181a;\">"
        "<h2>Your weekly Critique digest</h2>"
        f"<ul>{body_list}</ul>"
        "<p style=\"margin-top:24px;font-size:12px;color:#6b6b66;\">"
        "You received this because weekly digests are on for your Critique account. "
        "No marketing, ever.</p>"
        "<p style=\"font-size:12px;color:#6b6b66;\">"
        f"<a href=\"{safe_preferences}\" style=\"color:#6b6b66;\">"
        "Notification preferences</a> &middot; "
        f"<a href=\"{safe_preferences}\" style=\"color:#6b6b66;\">"
        "Turn off digest emails</a></p>"
        "</body></html>"
    )


def _render_digest_text(digests: list[dict], preferences_url: str) -> str:
    """Render plain-text summary for weekly project digests."""
    lines = ["Your weekly Critique digest", ""]
    for digest in digests:
        title = str(digest.get("project_title") or "Untitled project")
        total = int(digest.get("total") or 0)
        noun = "response" if total == 1 else "responses"
        clarity = digest.get("clarity") or {}
        results_url = _notification_results_url(int(digest["project_id"]))
        lines.append(
            f"- {title}: {total} new {noun} "
            f"(very clear {clarity.get('very_clear', 0)}%, "
            f"mostly clear {clarity.get('mostly_clear', 0)}%, "
            f"confusing {clarity.get('confusing', 0)}%)"
        )
        lines.append(f"  View results: {results_url}")
    lines.extend(
        [
            "",
            "You received this because weekly digests are on for your Critique "
            "account. No marketing, ever.",
            f"Notification preferences: {preferences_url}",
            f"Turn off digest emails: {preferences_url}",
        ]
    )
    return "\n".join(lines) + "\n"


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
    import threading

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

NOTIFICATION_SEND_TIMEOUT_SECONDS: float = 10.0


def _build_notification_client():
    """Return a configured Resend client for maker notifications.

    Kept separate from ``_build_client`` so login-email tests and notification
    tests can mock the two paths independently. No network call happens here.
    """
    import resend
    resend.api_key = settings.RESEND_API_KEY
    return resend.Emails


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


_FONT = (
    "font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,"
    "Helvetica,Arial,sans-serif;"
)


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
            headline = (
                "One more response since your last update."
                if count == 1
                else "New responses since your last update."
            )
        else:
            label = "NEW FEEDBACK"
            headline = (
                "Your project has a new response."
                if count == 1
                else "Your project has new responses."
            )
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
    """Render the editorial feedback notification.

    Only the project title and URLs are interpolated, and all are escaped for
    text and attribute contexts. No reviewer data or written feedback is ever
    passed to this function. The markup stays table-based with inline styles
    so it degrades safely in Gmail, Outlook and Apple Mail.
    """
    safe_title = html.escape(project_title, quote=True)
    safe_results = html.escape(results_url, quote=True)
    safe_preferences = html.escape(preferences_url, quote=True)
    label, headline, supporting, count_label = _notification_copy(
        response_count=response_count, kind=kind
    )
    safe_label = html.escape(label, quote=True)
    safe_headline = html.escape(headline, quote=True)
    safe_supporting = html.escape(supporting, quote=True)
    safe_count = html.escape(count_label, quote=True)
    safe_preheader = html.escape(
        f"{count_label} on your project. Written feedback stays private.", quote=True
    )
    base = _app_base_url()
    logo_src = html.escape(f"{base}/static/logo.png" if base else "/static/logo.png", quote=True)
    brand_href = html.escape(base or "#", quote=True)
    footer_text = html.escape(_app_display_host())
    font = _FONT

    return (
        '<!DOCTYPE html>'
        '<html lang="en"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light only">'
        '<title>New feedback on Critique</title>'
        '<style>'
        '@media only screen and (max-width:620px){'
        '.critique-card{width:100%!important;border-radius:0!important;}'
        '.critique-head{padding:24px 24px 18px 24px!important;}'
        '.critique-pad{padding:28px 24px 4px 24px!important;}'
        '.critique-foot{padding:22px 24px 26px 24px!important;}'
        '.critique-title{font-size:23px!important;line-height:31px!important;}'
        '.critique-rule{padding:0 24px!important;}'
        '.critique-button-inner{width:100%!important;}'
        '.critique-button-inner a{display:block!important;width:auto!important;'
        'text-align:center!important;}'
        '}'
        '</style>'
        '</head>'
        '<body style="margin:0;padding:0;background:#f6f6f3;'
        '-webkit-text-size-adjust:100%;color-scheme:light only;">'
        '<div style="display:none;max-height:0;overflow:hidden;font-size:1px;'
        'color:#f6f6f3;line-height:1px;mso-hide:all;">' + safe_preheader + '</div>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="background:#f6f6f3;padding:28px 16px;">'
        '<tr><td align="center">'
        '<table role="presentation" class="critique-card" width="600" cellpadding="0" '
        'cellspacing="0" border="0" style="max-width:600px;width:100%;background:#ffffff;'
        'border:1px solid #ecece8;border-radius:10px;overflow:hidden;">'

        # Brand header: light, left aligned, deliberately low visual weight.
        '<tr><td class="critique-head" style="padding:28px 40px 22px 40px;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        '<td style="vertical-align:middle;padding-right:11px;">'
        '<img src="' + logo_src + '" alt="" width="30" height="30" '
        'style="display:block;border:0;text-decoration:none;">'
        '</td><td style="vertical-align:middle;' + font + 'font-size:17px;'
        'font-weight:600;letter-spacing:-0.01em;color:#16181a;">Critique</td>'
        '</tr></table>'
        '</td></tr>'
        '<tr><td class="critique-rule" style="padding:0 40px;">'
        '<div style="height:1px;background:#eeeeec;line-height:1px;font-size:1px;">'
        '&nbsp;</div>'
        '</td></tr>'

        # Editorial body: label, headline, supporting line, then project facts.
        '<tr><td class="critique-pad" style="padding:36px 40px 4px 40px;' + font + '">'
        '<p style="margin:0 0 14px 0;font-size:11px;line-height:16px;font-weight:700;'
        'letter-spacing:1.6px;color:#166534;">'
        '<span style="color:#56e83f;font-size:12px;line-height:16px;">&#9679;</span>'
        '&nbsp;&nbsp;' + safe_label + '</p>'
        '<h1 class="critique-title" style="margin:0 0 12px 0;font-size:28px;'
        'line-height:36px;font-weight:600;letter-spacing:-0.02em;color:#111111;">'
        + safe_headline + '</h1>'
        '<p style="margin:0 0 30px 0;font-size:16px;line-height:26px;color:#555555;">'
        + safe_supporting + '</p>'
        '<p style="margin:0 0 6px 0;font-size:10px;line-height:14px;font-weight:700;'
        'letter-spacing:1.5px;color:#6b6b66;">PROJECT</p>'
        '<p style="margin:0 0 8px 0;font-size:19px;line-height:27px;font-weight:600;'
        'letter-spacing:-0.01em;color:#16181a;word-wrap:break-word;">'
        + safe_title + '</p>'
        '<p style="margin:0 0 30px 0;font-size:15px;line-height:23px;color:#555555;">'
        '<strong style="color:#16181a;font-weight:600;">' + safe_count + '</strong></p>'

        # Primary action: brand blue used once, sized for a comfortable tap.
        '<table role="presentation" class="critique-button" width="100%" '
        'cellpadding="0" cellspacing="0" border="0"><tr><td align="center">'
        '<table role="presentation" class="critique-button-inner" cellpadding="0" '
        'cellspacing="0" border="0"><tr>'
        '<td bgcolor="#2563eb" style="background:#2563eb;border-radius:6px;">'
        '<a href="' + safe_results + '" style="display:inline-block;padding:15px 28px;' + font +
        'font-size:15px;font-weight:600;line-height:20px;color:#ffffff;'
        'text-decoration:none;">Read your feedback</a>'
        '</td></tr></table>'
        '</td></tr></table>'
        '<p style="margin:16px 0 0 0;font-size:13px;line-height:20px;color:#6b6b66;">'
        'Your written feedback is private &mdash; only you can read it on your results page.'
        '</p>'
        '</td></tr>'

        # Quiet, separated footer with preferences and opt-out on the same token URL.
        '<tr><td class="critique-rule" style="padding:0 40px;">'
        '<div style="height:1px;background:#eeeeec;line-height:1px;font-size:1px;">'
        '&nbsp;</div>'
        '</td></tr>'
        '<tr><td class="critique-foot" bgcolor="#fbfbf9" '
        'style="background:#fbfbf9;padding:24px 40px 28px 40px;' + font + '">'
        '<p style="margin:0 0 10px 0;font-size:13px;line-height:20px;color:#6b6b66;">'
        'You received this because feedback notifications are on for your Critique account. '
        'No marketing, ever.</p>'
        '<p style="margin:0;font-size:13px;line-height:20px;color:#6b6b66;">'
        '<a href="' + safe_preferences + '" style="color:#6b6b66;text-decoration:underline;">'
        'Notification preferences</a>'
        '&nbsp;&nbsp;&middot;&nbsp;&nbsp;'
        '<a href="' + safe_preferences + '" style="color:#6b6b66;text-decoration:underline;">'
        'Turn off notifications</a>'
        '</p>'
        '<p style="margin:18px 0 0 0;font-size:12px;line-height:18px;color:#6b6b66;">'
        '<img src="' + logo_src + '" alt="" width="14" height="14" '
        'style="display:inline-block;vertical-align:middle;border:0;text-decoration:none;">'
        '&nbsp;<a href="' + brand_href + '" '
        'style="color:#6b6b66;text-decoration:none;">Critique &middot; ' + footer_text + '</a>'
        '</p>'
        '</td></tr>'
        '</table></td></tr></table>'
        '</body></html>'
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
    label, headline, supporting, count_label = _notification_copy(
        response_count=response_count, kind=kind
    )
    return (
        "Critique\n\n"
        f"{label}\n\n"
        f"{headline}\n\n"
        f"{supporting}\n\n"
        f"{project_title}\n"
        f"{count_label}\n\n"
        "Your written feedback is private — only you can read it on your results page.\n\n"
        f"Read your feedback: {results_url}\n\n"
        "You received this because feedback notifications are on for your "
        "Critique account. No marketing, ever.\n"
        f"Notification preferences: {preferences_url}\n"
        f"Turn off notifications: {preferences_url}\n"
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
