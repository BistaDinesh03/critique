# Feedback notification email — local visual preview

These artifacts show the **actual** production-intended renderer in
`backend/app/email.py::_render_notification_html`, using **fictional data only**:

- Project: **My Japanese Learning App**
- New feedback: **3 responses**
- CTA: **View Feedback**
- Results URL: `https://critique.page/project/4242/results` (invented id)
- Preferences URL: `https://critique.page/email-preferences?token=fictional-preview-token-only` (invented token)

No account, email address, project, reviewer, or private feedback from
production appears here. Nothing was sent through Resend or any other service,
no preview route was exposed, and notification flags were not changed.

## Files

| File | Purpose |
|---|---|
| `before-email.html` / `before-email.txt` | Exact renderer output before the design fixes |
| `before-desktop.png`, `before-mobile.png`, `before-desktop-dark.png` | Chromium screenshots of that HTML |
| `after-email.html` / `after-email.txt` | Exact renderer output after the design fixes |
| `after-desktop.png`, `after-mobile.png`, `after-desktop-dark.png` | Chromium screenshots of that HTML |
| `render_preview.py` | Reproduces the HTML and screenshots from the real renderer |
| `inspect_preview.py` | Measures layout, typography, overflow, and contrast from the rendered HTML |

Screenshots were captured at 1280×900 (desktop) and 375×812 (mobile) with a
2× device scale factor, plus a dark-color-scheme desktop pass. The logo image
request is fulfilled from the local `static/logo.png` through Playwright route
interception, so the saved HTML is byte-for-byte what the renderer emits and
no network request is made.

## What the review found

Before the fixes, measurements from the rendered HTML showed:

- Mobile CTA anchor was **357 px** wide inside a **309 px** cell because
  `width:100%!important` was combined with `padding:14px 24px` under
  `box-sizing:content-box`; the card's `overflow:hidden` clipped the excess.
- Footer text and domain link used `#9ca3af`, giving **2.54:1** contrast on
  white — below the WCAG AA 4.5:1 minimum.
- No hidden preheader, so inbox preview text was not controlled (the
  magic-link template already has one).
- CTA label was sentence case while the product UI uses title case.

After the fixes, measured at 375 px:

- CTA is **309 px** in a **309 px** cell; no horizontal overflow.
- Footer text and preference link are **4.83:1** on white.
- Hidden, privacy-safe preheader is present.
- `color-scheme:light only` and `-webkit-text-size-adjust:100%` are explicit.
- Dark-color-scheme rendering stays light; colors and contrast are unchanged.

## Email-client notes

The template remains table-based with `role="presentation"`, `bgcolor`
fallbacks, inline styles, absolute URLs, and a single supported `@media`
query — the approach used by Gmail, Apple Mail, and Outlook's Word renderer.
Outlook desktop ignores `border-radius` and media queries, so it shows square
corners and the fixed 600 px card; this degrades safely. Gmail and Apple Mail
apply the mobile media query. No JavaScript, external CSS, web fonts, or
background images are used.

Regenerate with:

```bash
python docs/growth/artifacts/email-notification-preview/render_preview.py after
python docs/growth/artifacts/email-notification-preview/inspect_preview.py after
```
