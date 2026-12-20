# Critique API Reference

All endpoints served by the Critique application. The HTML pages are rendered
by FastAPI from `frontend/`; everything below returns JSON unless noted.

- **Base URL (production):** `https://critique.page`
- **Local development:** `http://127.0.0.1:8000`
- **Interactive docs:** `/docs` (Swagger UI) and `/redoc` while the app runs

## Conventions

- **Authentication** is cookie-based: a signed `critique_session` cookie (salt
  `session_v2`) is set when you sign in. Its payload contains only a random
  session ID (`{"sid": "..."}`); the server stores only the SHA-256 digest of
  that ID in a revocable `user_sessions` row and checks it on every
  authenticated request. Sessions have a 7-day absolute lifetime. Endpoints
  marked *Optional* work signed-out with reduced data; endpoints marked
  *Required* return `401` without a valid, unrevoked, unexpired session.
- **CSRF:** state-changing mutation requests (`POST /api/projects/`, `PATCH /api/projects/{id}`, `DELETE /api/projects/{id}`, `POST .../responses`, `POST /auth/email/start`, `POST /auth/email/verification/start`, `POST /auth/email/verify`, `POST /auth/email/verify-notification`, `POST /auth/logout`, `POST /auth/logout-all`, `PUT /api/notifications/preferences`, `POST /api/projects/{id}/feedback/mark-read`) must include the header `X-CSRF-Token` whose value matches the `critique_csrf` cookie (set with `httponly=False` so JavaScript can read it). Missing or mismatched tokens return `403 {"detail": "Invalid or missing CSRF token"}`. Lightweight analytics telemetry (`POST /api/analytics/track`) is exempt from CSRF tokens to support browser beacons and unauthenticated event tracking; it is guarded by IP rate limiting (`analytics`) and an allowlist of client-trackable event names. Server-authoritative outcome names are rejected with `400` and are recorded only by trusted server-side code.
- **Rate limiting** is per client IP and endpoint; exceeding a limit returns
  `429 {"detail": "Too many requests. Please slow down."}`.
- **Validation errors** return `422` (FastAPI/Pydantic) or `400` with a
  `detail` field. Unknown server errors return
  `500 {"detail": "Internal server error"}` without stack traces.
- **404 responses** depend on the request path and `Accept` header. For
  non-`/api/` paths, an `Accept` header containing `text/html` receives the
  branded HTML page with status `404`. JSON clients and the default `*/*`
  receive JSON instead. Every `/api/*` path returns its JSON `{"detail": ...}`
  error even with `Accept: text/html`, including missing API resources.
  Other error statuses (`400`, `401`, `403`, `409`, `422`, `429`, `500`)
  retain their JSON responses for all clients.

### Request IDs

Every HTTP response returned by Critique includes an `X-Request-ID` header.

- **Client-supplied IDs:** Clients may provide an inbound `X-Request-ID` request header to correlate requests across systems. The incoming value must match `^[A-Za-z0-9-]{1,64}$` (alphanumeric characters and hyphens, up to 64 characters).
- **Server-generated fallback:** If the incoming header is missing, empty, contains invalid characters, or exceeds 64 characters, the server automatically generates a 32-character UUID4 hex string.
- **Bug reports:** When filing a bug report or asking for troubleshooting support, include the `X-Request-ID` value from the response headers so maintainers can correlate and inspect server logs for that specific request.

### Rate limits

The limits below are per client IP. Magic-link requests also have a separate
per-email cooldown described after the table.

| Key | Limit |
|---|---|
| `auth` (OAuth login/callback) | 10 requests / 60 s |
| `logout` | 10 requests / 60 s |
| `logout_all` | 5 requests / 5 min |
| `email_login_start` | 3 requests / 15 min |
| `email_login_verify` | 10 requests / 60 s |
| `project_create` | 5 requests / 5 min |
| `project_delete` | 20 requests / 5 min |
| `project_update` (title edit) | 30 requests / 5 min |
| `response_submit` | 10 requests / 5 min |
| `analytics` (track) | 60 requests / 60 s |
| `notification_preferences` | 20 requests / 5 min |
| `notification_token` | 20 requests / 5 min |
| `feedback_mark_read` | 60 requests / 5 min |
| `digest_auth` | 30 requests / 5 min |
| `digest_run` | 5 requests / 60 min |

**Rate-limit headers:** once the limiter has checked a request, its response
carries three headers so clients can slow down before they hit the limit. That
includes redirects, errors such as `404` and `422`, and the `429`. Endpoints
without a limit, requests rejected before the limiter runs (such as a failed
CSRF check) and unexpected `500` errors send none of them.

| Header | Meaning |
|---|---|
| `RateLimit-Limit` | The bucket's maximum requests per window (the table above). |
| `RateLimit-Remaining` | Requests left in the window after this one. Decreases by one per request; `0` on a `429`. |
| `RateLimit-Reset` | Whole seconds, rounded up and at least `1`, until the oldest request in the window expires and a slot frees up. On a `429` it equals `Retry-After`. |

Limits use a sliding window, so slots free up one at a time as each request
ages out, rather than all at once. A `429` still carries `Retry-After`.

Existing deployments must complete one-time legacy invalidation at cutover:
tokens signed with the old `session` salt (which carried a `user_id` and had
no database row) are rejected, so every signed-in visitor signs in once again
after the upgrade. There is no dual-read grace period.

### Session lifecycle and revocation

Each successful sign-in creates a `UserSession` row and commits it before the
browser receives a `critique_session` cookie. The table stores an auto-increment
`id`, non-null `user_id` foreign key (`ON DELETE CASCADE`), unique 64-character
`session_id_hash`, timezone-aware `created_at` and `expires_at`, and nullable
`revoked_at`. Raw session IDs, IP addresses, user agents, and device
fingerprints are never stored. Indexes are the unique index on
`session_id_hash`, a composite `(user_id, revoked_at)` index, and an index on
`expires_at`.

The browser cookie keeps its existing flags (`HttpOnly`, `Secure` in
production, `SameSite=Lax`, host-only, `Path=/`) and its 7-day absolute
lifetime (`SESSION_COOKIE_MAX_AGE`). Validation requires a valid signature and
configured age, a structurally valid SID, a matching database row joined to its
user, `revoked_at IS NULL`, and `expires_at > UTC now`. Missing, malformed,
tampered, legacy, expired, revoked, or unknown sessions return `401`; database
errors fail closed rather than authenticating anyone. `session_cookie_is_valid`
is a signature-and-age-only early-paint hint (it may cosmetically stamp a
revoked or unknown cookie before `/auth/check` resolves) and is never used for
authorization.

**Per-session logout** revokes only the currently presented session. **Logout
all** revokes every active session belonging to the authenticated user,
including the current one, so all devices must sign in again. Both endpoints
only clear the browser's session and CSRF cookies after the revocation has been
committed; if the query or commit fails they return
`503 {"detail": "Unable to log out. Please try again."}` and leave cookies
intact.

Expired or revoked rows are retained for 7 days, then removed opportunistically
during successful logins (GitHub callback or magic-link verification) in
bounded batches of at most 500 rows. Cleanup runs in its own committed
transaction after the new session is committed; active unexpired rows are never
deleted, and cleanup failures are logged and swallowed so sign-in still
succeeds. There is no scheduled cleanup job.

Rate limits are tracked in process memory per client IP (not shared across
workers or backed by Redis), so each running process enforces its own counters.

**Per-email cooldown:** a repeat `/auth/email/start` request for the same
normalized email address within 60 seconds intentionally returns `{"ok": true, "sent": false}`
without sending another email. This is separate from the IP-based
`email_login_start` limit; that limit still applies and can return `429`.
The cooldown is tracked in process memory, not as a durable delivery limit.
Clients must only confirm delivery when `sent` is `true`; on `sent: false` they
should show a neutral "request received" state with retry guidance rather than
claiming a link was sent.
Reporting send failures is separately tracked in [#81](https://github.com/BistaDinesh03/critique/issues/81).

## Authentication — `/auth`

| Method | Path | Auth | CSRF | Notes |
|---|---|---|---|---|
| GET | `/auth/login` | — | — | Starts GitHub OAuth with scopes `read:user user:email`; rate-limited (`auth`). Redirects to GitHub. The extra `user:email` scope is the minimum needed for `GET /user/emails`; the OAuth app registration itself needs no change, and existing users grant it on their next GitHub sign-in consent. |
| GET | `/auth/callback` | — | — | OAuth callback; validates single-use state; rate-limited (`auth`). With a valid state and `code`, sets the session and redirects to `return_to` or `/`. When GitHub reports cancellation via `error` (such as `error=access_denied`) or when `code` is omitted, consumes the state, clears `critique_return_to`, and redirects to `/?auth=cancelled` (where the homepage displays a neutral banner). A missing, expired, forged, or replayed state returns `400 {"detail": "Invalid or missing OAuth state"}`. |
| GET | `/auth/logout-confirm` | — | — | Safe JavaScript-required explanation linked by the visible Logout anchors; a GET never changes session state. |
| POST | `/auth/logout` | Optional (idempotent) | Required | Revokes only the matching active server-side session row (validity signature checked without normal max-age so an expired cookie can still revoke). Missing, malformed, legacy, expired, revoked, or unknown sessions are idempotent success. On success (`303` to `/`) clears the session and CSRF cookies; query/commit failure returns `503 {"detail": "Unable to log out. Please try again."}` with cookies intact. Rate-limited (`logout`). |
| POST | `/auth/logout-all` | Required | Required | Revokes every active server-side session belonging to the authenticated user, including the current one. On success (`303` to `/`) clears the session and CSRF cookies; query/commit failure returns `503 {"detail": "Unable to log out. Please try again."}` with cookies intact. Rate-limited (`logout_all`). |
| GET | `/auth/check` | Required | — | `{"authenticated": true, "username": "...", "id": <int>}` or `401`. |
| GET | `/auth/csrf-token` | — | — | `{"csrf_token": "..."}`; also sets the `critique_csrf` cookie if absent. |
| POST | `/auth/email/start` | — | Required | Body `{"email": "...", "return_to"?: "/path"}`. Requests a magic link (24-hour, single-use). Always returns generic `{"ok": true, "sent": <bool>}` where `sent` indicates whether dispatch succeeded, without revealing account existence. Within the intentional 60-second per-email cooldown, repeat requests return `{"ok": true, "sent": false}`. Separately rate-limited per IP (`email_login_start`). |
| GET | `/auth/email/verify?token=...` | — | — | **Read-only confirmation page.** Validates the token without consuming it (mail scanners/previews opening the link cannot burn it) and renders a minimal same-origin form (`Cache-Control: no-store`, `Referrer-Policy: no-referrer`, no third-party assets). Missing, empty, invalid, wrong-purpose, expired, or used tokens redirect to `/?error=email_link`. Rate-limited (`email_login_verify`). |
| POST | `/auth/email/verify` | — | Form CSRF | Form fields `token` + `csrf_token` (must match the `critique_csrf` cookie set by the GET page). Atomically consumes the token (single-use), sets the session, and redirects as before. Only this POST can establish a session; CSRF failure consumes nothing. Consuming a magic link also marks that address verified for notification delivery on the account it signs into. |
| POST | `/auth/email/verification/start` | Required | Required | Body `{"email": "..."}`. Requests a notification-email verification link (24-hour, single-use, stored hashed, purpose-bound to the signed-in user; it never signs anyone in, creates an account, or overwrites another account's address). Always returns generic `{"ok": true}` — including when the address belongs to another account, is already verified here, is malformed, or is on the 60-second per-email cooldown — so it reveals nothing about other accounts. Rate-limited per IP (`email_login_start`). |
| GET | `/auth/email/verify-notification?token=...` | — | — | **Read-only confirmation page** (same properties as the sign-in page). Invalid, expired, reused, or cross-purpose tokens redirect to `/?error=email_link`. Rate-limited (`email_login_verify`). |
| POST | `/auth/email/verify-notification` | — | Form CSRF | Form fields `token` + `csrf_token` (cookie-matched, as above). Atomically consumes the notification-purpose token, rechecks other-account ownership in the same transaction, marks the address verified on the user it was issued to, and redirects to `/email-preferences`. No session is issued and no account is created. |

`return_to` is validated against an allowlist of safe local paths; anything
else is ignored.

## Projects — `/api/projects`

| Method | Path | Auth | CSRF | Rate limit | Notes |
|---|---|---|---|---|---|
| POST | `/api/projects/` | Required | Required | `project_create` | Creates a project and its first question. Returns `201` with `{project, question}`. |
| GET | `/api/projects/` | — | — | — | Discover feed. Query: `page` (≥1, default 1), `page_size` (1–50, default 10), `hide_answered` (boolean, signed-in only), `search` (optional keyword, max 100 chars, case-insensitive match on title, description, and question), `track_impression` (optional boolean, default false; the Discover page sends true). Deterministically ranked. |
| GET | `/api/projects/my/list` | Required | — | — | All projects owned by the session user. Each item includes `unread_count`, the number of post-deployment responses not yet marked read, and `last_feedback_at`, an ISO 8601 timestamp for the most recent feedback or `null` when none is recorded. |

`GET /api/projects/my/list` returns a JSON array of the signed-in maker's own projects. Existing item fields are preserved (`id`, `title`, `description`, `url`, `image_url`, `owner_id`, `created_at`, `question_text`, `response_count`, `has_responded`, and `unread_count`). The additive `last_feedback_at` field is serialized as an ISO 8601 datetime when the project has a recorded feedback timestamp, including projects with responses. It is `null` for projects without feedback and for legacy projects that have responses but no stored timestamp; clients must not invent or estimate a date for those rows. The list never includes private feedback suggestion text.
| GET | `/api/projects/{project_id}` | — | — | — | One project with its active question; `404` if not found. |
| PATCH | `/api/projects/{project_id}` | Required | Required | `project_update` | Owner-only. Body: `title` (trimmed, non-empty, max 200 characters) and/or `description` (trimmed, max 5000 characters; whitespace-only is stored as `null`), with at least one field set. Returns `200` with the updated project (`ProjectOut`). Only the display title and/or description change: the id-based URL, question, ownership, and responses are untouched. `401` anonymous; `403` non-owner (`You cannot edit this project`); `403` missing/invalid CSRF token; `404` unknown or out-of-range id (`Project not found`); `422` invalid title or description (empty/whitespace title, over 200 characters, explicit `null` title, wrong type, or no fields). |
| DELETE | `/api/projects/{project_id}` | Required | Required | `project_delete` | Owner-only. `204` on success; `404` if the project does not exist; `403` if you are signed in but not the owner. |

`track_impression=true` is an explicit opt-in sent by the Discover page on every list request, including pagination, search, and `hide_answered`. When it is set, each project actually returned on the page gets one `discover_impressions` increment in a single SQL statement, unless the `User-Agent` matches a conservative automated-client marker list. Ordinary reads — the homepage preview, project-detail recommendations, and API clients — do not increment impressions; the existing `feedback_count` self-heal may still write when stale data is detected. The counter is a best-effort maker-facing reach metric, not billing: reloads and retried requests can count more than once.

#### Paginated Project Feed Response

`GET /api/projects/` returns a JSON envelope:

```json
{
  "items": [...],
  "total": 42,
  "page": 1,
  "page_size": 10,
  "total_pages": 5
}
```

| Field | Type | Description |
|---|---|---|
| `items` | array | List of project objects for the current page, deterministically ranked. |
| `total` | integer | Global count: total number of matching visible projects across all pages. |
| `page` | integer | Current 1-based page number. |
| `page_size` | integer | Maximum number of items per page. |
| `total_pages` | integer | Total available pages (`ceil(total / page_size)`). |

#### Project Detail Response

`GET /api/projects/{project_id}` returns the project along with its currently active question:

```json
{
  "project": {
    "id": 1,
    "title": "Akiya Scout",
    "description": "Find vacant and abandoned homes across Japan.",
    "url": "https://example.com",
    "image_url": "https://example.com/screenshot.webp",
    "owner_id": 42,
    "created_at": "2026-11-01T12:00:00Z"
  },
  "question": {
    "id": 10,
    "text": "Can you understand what this website does within 10 seconds?",
    "is_active": true,
    "project_id": 1,
    "created_at": "2026-11-01T12:00:00Z"
  }
}
```

If no active question is associated with the project, `"question"` is `null`.

If the project does not exist, the endpoint returns `404 Not Found`:

```json
{
  "detail": "Project not found"
}
```

## Feedback — `/api/projects/{project_id}/responses`

| Method | Path | Auth | CSRF | Rate limit | Notes |
|---|---|---|---|---|---|
| POST | `.../responses` | Optional (guests allowed) | Required | `response_submit` | Body: `clarity` (enum), `would_use` (enum), optional `suggestion` text. Returns `201`. Signed-in users may answer a question once (`409` on a second submission); guest submissions are deduplicated by a keyed IP hash within one hour. The client IP is stored only as a keyed HMAC-SHA-256 digest, stable while `SECRET_KEY` remains unchanged; raw IP addresses are not stored. See [feedback-reliability.md](feedback-reliability.md) for the full outcome taxonomy. |
| GET | `.../responses` | Optional | — | — | Owner receives written `suggestion` text; everyone else receives scores only (`id`, `clarity`, `would_use`, `question_id`, `created_at`). `404` if the project does not exist. |

## Results — `/api/projects/{project_id}/results`

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `.../results` | Optional | `{project_id, project_title, question_text, stats, responses, is_owner, discover_impressions, views_count, unread_count}`. `stats` (clarity/would-use aggregates) is public; `responses` (including written suggestions) as well as `discover_impressions`, `views_count`, and `unread_count` are populated only for the owner — determined server-side from the session. `404` for unknown projects. |
| GET | `.../results.csv` | Required (Owner) | Returns feedback as `text/csv; charset=utf-8` attachment (`Content-Disposition: attachment; filename="project-{id}-feedback.csv"`). Columns: `created_at,clarity,would_use,suggestion`. Cells starting with formula triggers (`=`, `+`, `-`, `@`, `\t`, `\r`) are escaped with a leading single quote to neutralize spreadsheet injection. `401` for anonymous, `403` for non-owners, `404` for unknown projects. |
| POST | `.../feedback/mark-read` | Required (Owner) | CSRF required; rate limit `feedback_mark_read`. Marks this owner's unread post-deployment feedback as read after a successful results render. Returns `{"marked_read": n, "unread_count": 0}`. `401` for anonymous, `403` for non-owners, `404` for unknown projects. |

## Maker notifications — `/api/notifications`

| Method | Path | Auth | CSRF | Rate limit | Notes |
|---|---|---|---|---|---|
| GET | `/api/notifications/preferences` | Required | - | - | Returns `feedback_emails_enabled`, `digest_enabled`, `has_usable_email` (a verified address is connected), `has_email`, and `email_verified` (additive). Never returns an email address or raw token. Email delivery requires a verified address plus the relevant preference and the global notifications switch. |
| PUT | `/api/notifications/preferences` | Required | Required | `notification_preferences` | Body: `feedback_emails_enabled` (bool), `digest_enabled` (bool, default `true`). Saves preferences, immediately cancels pending disallowed work, rotates the preference link, and returns the new opaque `token`. |
| GET | `/api/notifications/preferences/token?token=...` | Opaque token | — | `notification_token` | Reads preference state from the emailed capability link. `404` for invalid links and `410` for expired links. A GET never changes preferences. |
| POST | `/api/notifications/preferences/token` | Opaque token | — | `notification_token` | Body: `token`, `feedback_emails_enabled`, `digest_enabled`. Explicitly saves preferences from the emailed link, cancels pending disallowed work, and returns a fresh rotated `token`. |

See [maker-notifications.md](maker-notifications.md) for delivery behavior,
privacy guarantees, configuration, and the GitHub-only-no-email limitation.

## Badge — `/badge`

| Method | Path | Notes |
|---|---|---|
| GET | `/badge/{project_id}.svg` | SVG image showing the live response count (exact below 1,000, then `1.2k` / `12k` / `1.2m` style abbreviations). `Cache-Control: no-cache`. `404` for unknown projects. |

## Stats — `/api`

| Method | Path | Notes |
|---|---|---|
| GET | `/api/stats` | Public aggregate site statistics (`total_builders`, `total_projects`, `total_questions`, `total_responses`, and recent builders). |

## Analytics — `/api/analytics`

| Method | Path | Auth | Rate limit | Notes |
|---|---|---|---|---|
| POST | `/api/analytics/track?event_name=...&project_id=...&event_key=...` | Optional | `analytics` | Parameters are passed in the query string (no request body). `event_name` must be in the server-side `CLIENT_TRACKABLE_EVENTS` allowlist (`backend/app/routes_analytics.py`, mirrored in `static/analytics_events.js`); unknown names and server-authoritative outcome names are both rejected with `400 {"detail": "Invalid event name"}`. Returns `{"ok": bool}` and sets/refreshes the visitor cookie: `200 {"ok": true}` when the event is stored, `200 {"ok": false}` for a `project_id` that doesn't exist, and `503 {"ok": false}` when the write failed, which the client may retry. The optional `event_key` (32 to 36 lowercase hex digits and hyphens, such as a `crypto.randomUUID()`; `400 {"detail": "Invalid event key"}` otherwise) makes retries safe: a second request with a key that is already stored returns `200 {"ok": true}` without adding a row. Only a SHA-256 digest of the key is stored. `static/analytics.js` sends a new key with each event and retries a 503 or an unanswered request at most twice, after 1 s and 4 s. Stores only the
  event name, an anonymous visitor ID, optional user/project IDs, and a
  timestamp — no IP addresses, free-form text, or third-party scripts. |
| GET | `/api/analytics/dashboard` | Required (owner allowlist) | — | Aggregated totals for the site owner; `403` for other signed-in users. Supports optional `start` (inclusive) and `end` (exclusive) ISO 8601 UTC query parameters. With neither parameter the response is labeled **All time**, never silently weekly or monthly. `start >= end` or an invalid date returns `400`. Read-only: dashboard requests never create, change, or delete analytics rows. |

### Analytics event trust boundary

The public endpoint accepts only **client-trackable** events: page/UI views and
client-observed request outcomes such as `page_view`, `feedback_submit*`,
`project_create*`, `login_prompt_shown`, `login_started`, `login_success`,
`share_*`, `maker_my_projects_viewed`, and `maker_results_page_viewed`. These
events describe something the browser itself did or observed and are the only
names in `CLIENT_TRACKABLE_EVENTS` (mirrored byte-for-byte in
`static/analytics_events.js`).

**Server-authoritative** outcomes are recorded only by trusted backend code via
the internal `track_event()` path: `project_published`,
`first_feedback_received`, `login_succeeded`, `account_created`,
`email_link_opened`, `email_link_expired`, `email_link_invalid`,
`email_link_failed`, `feedback_notification_queued`,
`feedback_notification_sent`, `feedback_notification_failed`,
`maker_feedback_viewed`, and `maker_returned_to_feedback`. Posting any of these
names to the public endpoint returns `400 {"detail": "Invalid event name"}` and
stores nothing; internal emitters in `auth.py`, `analytics.py` (called after
feedback commits), `routes_projects.py`, and `notifications.py` are unaffected.
`maker_my_projects_viewed` and `maker_results_page_viewed` remain
client-trackable because their real emitters are frontend pages, unlike the
server-recorded `maker_feedback_viewed` / `maker_returned_to_feedback`
mark-read outcomes.

Existing analytics rows are never deleted or rewritten by this boundary.
Rows recorded before this distinction existed carry no provenance marker, so
historical values cannot be retroactively verified or reclassified as
server-confirmed; preserve them and treat pre-fix counts as unverified
historical data rather than equivalent to post-fix authoritative outcomes.

### Dashboard response

Returns `totals`, `event_ratios`, `range`, and `labels`. Counts are raw event totals in the selected window; `labels` explains legacy versus authoritative instrumentation and each ratio.

`range` is `{"start": <ISO UTC string or null>, "end": <ISO UTC string or null>, "label": <string>, "is_all_time": <bool>, "timezone": "UTC"}`. Null/omitted bounds produce `label: "All time"` and `is_all_time: true`; explicit bounds produce a UTC label noting start-inclusive, end-exclusive semantics.

**Correction to the `unique_visitors` total:** that key was renamed to `distinct_visitor_ids`. It counts distinct raw visitor IDs on events in range, including random server-generated IDs and cookie resets; it is **not a count of verified unique people**. Existing response top-level keys (`totals`, `event_ratios`, `range`, `labels`) and all 43 `event_ratios` keys are preserved.

`event_ratios` are **event-count ratios within the same window**, not unique-user conversion rates. A value is a percentage string only when the denominator is non-empty and both events are comparable. Otherwise it is `null` (unavailable), including zero denominators and these deliberately unsupported pairs:

- unrelated actions (`project_submits_per_feedback_submit`);
- mixes of legacy client instrumentation and authoritative server instrumentation (`project_published_per_project_create_attempt`, `login_success_legacy_per_login_started`, `login_succeeded_per_login_started`, `email_verification_success_per_email_verification_sent`, `email_link_*_per_email_verification_sent`);
- reason-specific feedback failure events over older submit-attempt history (`feedback_*_per_feedback_submit_attempt`, `feedback_rate_limited_per_feedback_submit_error`);
- attempt-era mixes: `feedback_submit_attempt`/`feedback_submit_error` began 2026-09-23, after `feedback_start`/`feedback_submit` (2026-09-08), so `feedback_submit_attempts_per_feedback_start`, `feedback_submits_per_feedback_submit_attempt`, and `feedback_attempts_with_recorded_outcome_per_feedback_submit_attempt` are unavailable (reconciliation totals remain in `totals`); `feedback_submit_errors_per_feedback_submit_attempt` is retained because both events began together;
- non-share page classes: `page_view`, `discover_view`, and `project_view` are mutually exclusive classes from `trackPageView`, so `project_views_per_page_view` is unavailable;
- non-paired lifecycle/transition counts (`maker_*`, `feedback_notification_*`).

Notification lifecycle counts use these exact meanings (Phase 2): **queued** = an outbox row was accepted for delivery, counted once at creation — never a send; **sent** = the email provider accepted the delivery request, counted once per notification at its terminal transition — provider acceptance is *not* proof the recipient received or read the email, and nothing counts recipient-delivered mail; **failed** = a notification whose attempts were exhausted (dead-lettered), counted once — individual retryable attempt failures live on the outbox attempt ledger and never inflate these counts; **cancelled** notifications end as skipped and are never counted as sends. Retries reuse the notification's provider idempotency key, and the atomic claim plus terminal-state guards prevent duplicate success counting.

Project cohort metrics restrict both numerator and denominator to published projects in range: `first_feedback_received_per_project_published`, `published_projects_with_any_share_per_project_published`, and `published_projects_with_first_feedback_per_project_published`. The share denominator/cohort uses recorded share UI/action events and does not prove a completed share. Time-to-first-feedback values are `null` when no published-in-range project has both timestamps.

Feedback totals include legacy `feedback_submit_errors` and reason-specific counts (`feedback_submit_validation_failed`, `feedback_submit_rate_limited`, `feedback_submit_unauthorized`, `feedback_submit_forbidden`, `feedback_submit_project_missing`, `feedback_submit_server_error`, `feedback_submit_network_error`). Reconciliation: `feedback_recorded_outcomes = feedback_submit + feedback_already_responded + feedback_submit_unauthorized + max(feedback_submit_errors, sum(reason error events))`.

Authentication totals include authoritative server-side `login_succeeded` and `account_created`, plus `email_link_opened/expired/invalid/failed`. Legacy client events `login_success` and `email_verification_success` remain for historical continuity and are not authoritative. Legacy `project_submit` (September 2026) is never combined with authoritative `project_published` (December 2026) or treated as equivalent; earlier and later instrumentation counts are not comparable without that caveat.

## SEO — `/`

| Method | Path | Notes |
|---|---|---|
| GET | `/robots.txt` | Allows public crawling; disallows `/my-projects`, `/api/`, `/auth/`, `/health`. |
| GET | `/sitemap.xml` | Homepage, `/discover`, and every project page (dynamic). |

Every absolute URL in both endpoints (the `Sitemap:` line in `/robots.txt`
and each `<loc>` in `/sitemap.xml`) is built from `settings.APP_URL`, read per
request. Surrounding whitespace and any trailing slash are stripped
(`https://critique.page/` becomes `https://critique.page`); if `APP_URL` is
unset or blank, the origin falls back to `http://127.0.0.1:8000`. An absolute
origin is required because crawlers cannot resolve a root-relative `<loc>`,
and the `Sitemap:` line is specified as an absolute URL. Self-hosted
deployments should set `APP_URL` to their public origin so crawlers are
pointed at the right site.

## Pages and misc

| Method | Path | Notes |
|---|---|---|
| GET | `/` `/discover` `/my-projects` `/project/{id}` `/project/{id}/results` | HTML pages. The CSRF cookie is reused across page loads and rotated only on login/logout. `/?auth=cancelled` renders a neutral notice banner and cleans up the URL query flag. |
| GET | `/google8ffd0ae5f931d1e6.html` | Google Search Console site-verification file. |
| GET | `/health` | `{"status": "ok"}` — uptime probe. |
| GET | `/docs`, `/redoc` | FastAPI-generated API documentation. |
| GET | `/static/*` | CSS/JS use `Cache-Control: no-cache` (revalidation); images use `Cache-Control: public, max-age=86400`. |

## Error responses

| Status | Shape | When |
|---|---|---|
| 400 | `{"detail": "Invalid event name"}` | Analytics allowlist rejection. |
| 400 | `{"detail": "Invalid or missing OAuth state"}` | Missing, expired, forged, or replayed state in `GET /auth/callback`. |
| 401 | `{"detail": "Not authenticated"}` | Auth required, no session. |
| 401 | `{"detail": "Invalid or expired session"}` | Session cookie is malformed, tampered, legacy, expired, revoked, or unknown. |
| 403 | `{"detail": "Invalid or missing CSRF token"}` | Missing/mismatched `X-CSRF-Token`. |
| 403 | `{"detail": "Not authorized"}` | Signed in but not allowed (e.g., dashboard). |
| 403 | `{"detail": "You cannot delete this project"}` | Delete attempted by a non-owner. |
| 403 | `{"detail": "You cannot edit this project"}` | Update attempted by a non-owner. |
| 404 | HTML page or `{"detail": "Not Found"}` (resource-specific `detail` where applicable) | Non-`/api/` paths return branded HTML when `Accept` contains `text/html`; JSON clients and default `*/*` get JSON. `/api/*` always gets JSON, including missing resources (for example `{"detail": "Project not found"}`). |
| 409 | `{"detail": "You have already responded to this question"}` | Second response to the same question. |
| 422 | `{"detail": [...]}` | Pydantic validation failure. |
| 429 | `{"detail": "Too many requests. Please slow down."}` | Rate limit exceeded. |
| 500 | `{"detail": "Internal server error"}` | Unhandled error; never leaks stack traces. |
| 503 | `{"detail": "Unable to log out. Please try again."}` | Logout session revocation could not be committed; auth cookies remain intact. |

## Client Examples

### 1. Fetch Platform Stats and Discover Feed

**curl:**
```bash
# Public stats
curl -s https://critique.page/api/stats

# Paginated projects
curl -s "https://critique.page/api/projects/?page=1&page_size=10"
```

**Python (`httpx` or `requests`):**
```python
import requests

BASE_URL = "https://critique.page"

# Get stats
stats = requests.get(f"{BASE_URL}/api/stats").json()
print("Total builders:", stats["total_builders"])

# List discover projects
feed = requests.get(f"{BASE_URL}/api/projects/?page=1&page_size=10").json()
for project in feed["items"]:
    print(project["title"], project["url"])
```

### 2. State-Changing Requests (CSRF & Cookies)

Every `POST` or `DELETE` request requires an active session (for protected endpoints) and matching CSRF headers:

**curl:**
```bash
# 1. Fetch CSRF token and store session cookie
curl -c cookies.txt -s https://critique.page/auth/csrf-token -o csrf.json
CSRF_TOKEN=$(grep -o '"csrf_token":"[^"]*' csrf.json | cut -d'"' -f4)

# 2. Submit feedback response to project 42
curl -b cookies.txt \
  -H "Content-Type: application/json" \
  -H "X-CSRF-Token: $CSRF_TOKEN" \
  -d '{"clarity":"very_clear","would_use":"yes","suggestion":"Great interface!"}' \
  https://critique.page/api/projects/42/responses
```

**Python:**
```python
import requests

session = requests.Session()
BASE_URL = "https://critique.page"

# Fetch CSRF token (automatically sets critique_csrf cookie in session)
csrf_resp = session.get(f"{BASE_URL}/auth/csrf-token")
csrf_token = csrf_resp.json()["csrf_token"]
session.headers["X-CSRF-Token"] = csrf_token

# Submit feedback
payload = {
    "clarity": "very_clear",
    "would_use": "yes",
    "suggestion": "Great tool, very intuitive flow.",
}
response = session.post(f"{BASE_URL}/api/projects/42/responses", json=payload)
print(response.status_code, response.json())
```

---

## Internal — `/internal`

| Method | Path | Auth | CSRF | Rate Limit | Notes |
|---|---|---|---|---|---|
| POST | `/internal/digests/run` | Bearer (`DIGEST_RUN_SECRET`) | - | `digest_auth`, then `digest_run` | Runs one weekly digest pass across opted-in owners with new feedback. Returns `404` when `DIGEST_RUN_SECRET` is unset or empty, and `401` on invalid bearer token. Invalid tokens consume only `digest_auth`; only authenticated calls consume `digest_run`. The first run for an owner records existing responses as a baseline and sends nothing; later runs include only undelivered responses. A timed-out provider call is reported as `unknown`, keeps the week claimed, and is not retried until a later ISO week. Delivery is at-least-once, not exactly-once. This internal route is excluded from the generated OpenAPI schema. |
