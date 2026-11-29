# Feedback notification email — editorial redesign

Visual QA artifacts for the premium feedback notification redesign. **Every value is fictional:** project "My Japanese Learning App", 3 responses, project id `4242`, and preference token `fictional-preview-token-only`. No real account, project, reviewer, written feedback, or live token is used. Nothing here sends anything.

## What these files are

| File | Purpose |
| --- | --- |
| `before-email.html` / `before-email.txt` | Baseline from PR #922 (`7487544`), rendered with the same fictional data. |
| `after-email.html` / `after-email.txt` | Exact HTML + plain-text fallback produced by the redesigned `app.email` renderer. |
| `before-desktop.png`, `before-mobile.png`, `before-desktop-dark.png` | Baseline screenshots (PR #922). |
| `after-desktop.png`, `after-mobile.png`, `after-desktop-dark.png` | Redesigned screenshots at 1280 px, 375 px, and 1280 px with a dark OS preference. |
| `render_preview.py` | Offline generator. Imports the real renderer, invents all data, fulfils `/static/logo.png` from the local file, and never constructs a Resend client. |
| `inspect_preview.py` | Read-only Playwright measurement of typography, contrast, overflow, and layout. |

Regenerate with:

```powershell
python docs/growth/artifacts/email-notification-redesign/render_preview.py after
python docs/growth/artifacts/email-notification-redesign/inspect_preview.py after
```

## Design changes

- Neutral `#f6f6f3` canvas around a single white 600 px card; the old full-bleed blue header is gone.
- Minimal header using the real `static/logo.png` (near-black `#16181A` + green `#56E83F`) and a 17 px wordmark on white.
- Editorial hierarchy: 11 px green `NEW FEEDBACK` eyebrow → 28 px headline → 16 px support line → labelled project block → count line.
- CTA `Read your feedback` uses the site's primary button blue `#2563eb` once, at 50 px tap height.
- Privacy reassurance sits directly beneath the CTA: "Your written feedback is private — only you can read it on your results page."
- Quiet `#fbfbf9` footer with the reason for the email, both preference/opt-out links, and Critique branding.

## Measured review (Chromium, device scale 2)

| Check | Desktop | Mobile | Desktop + dark OS |
| --- | --- | --- | --- |
| Horizontal overflow | none (1280/1280) | none (375/375) | none (1280/1280) |
| Card size | 600 × 611 | 343 × 683 | 600 × 611 |
| Headline | 28/36 px, 600 | 23/31 px, 600 | 28/36 px, 600 |
| CTA | 191 × 50 px, 5.17:1 | 293 × 50 px, 5.17:1 | 191 × 50 px, 5.17:1 |
| Eyebrow contrast | 7.13:1 | 7.13:1 | 7.13:1 |
| Project label contrast | 5.36:1 | 5.36:1 | 5.36:1 |
| Footer link contrast | 5.17:1 | 5.17:1 | 5.17:1 |
| Hidden preheader present | yes | yes | yes |
| Tables / presentation tables | 5 / 5 | 5 / 5 | 5 / 5 |

All measured text/background combinations meet WCAG AA (≥ 4.5:1); the small eyebrow and project label also meet the 4.5:1 bar.

## Email client notes

- Table-based layout with `role="presentation"`, `bgcolor` fallbacks, and inline styles; no JavaScript, no web fonts, no external CSS dependency for content.
- One `@media only screen and (max-width:620px)` query is progressive enhancement: the table column and inline styles carry the layout if it is ignored.
- Long project names use `word-wrap:break-word`; the mobile CTA cell and link expand to full width via the media query but stay a normal inline-block button without it.
- `color-scheme:light only` plus explicit light backgrounds keeps dark-mode clients from inverting text or hiding the light logo; dark OS rendering was measured and stays readable.
- Results URL and preferences URL are unchanged: `/project/4242/results` and `/email-preferences?token=...`; both footer options use the same preferences token URL.
- No written feedback, reviewer identity, or preview text with private content is included anywhere in the HTML or text parts.
