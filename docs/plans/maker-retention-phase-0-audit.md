# Maker Retention Loop — Phase 0 Audit & Implementation Plan

**Status:** Phase 0 audit complete. Implementation plan only; no application code, migrations, dependencies, secrets, DNS, or production data changed.  
**Branch:** `feat/maker-retention-loop` in the isolated worktree `C:\Users\dines\AppData\Local\Temp\opencode\critique-retention`.  
**Baseline:** `origin/main` / HEAD `bd36906` — `fix(a11y): use h2 for Discover project card titles (#918)`.  
**Production:** `https://critique.page`.  
**Artifact:** this report is the only file created for Phase 0.

---

## 1. Executive summary

The maker journey currently ends at a results page. A maker can submit a project, see a total response count in `/my-projects`, open `/project/{id}/results`, read private written feedback, and export CSV. There is no unread state, notification, preference, goal, update, improvement note, or follow-up loop.

The cleanest implementation reuses the existing Resend integration instead of adding a provider. Login email must keep its current identity and behavior; feedback email should use a dedicated sender identity, `Critique <notifications@critique.page>`, configured after the owner verifies it in Resend.

There is no queue, worker, cron service, Redis, or background job system today. The recommended architecture is a small **database-backed outbox** plus a lightweight dispatcher started in the existing FastAPI lifespan. It sends due emails through a mocked provider seam using Resend's async client/idempotency key. No new service, paid product, or persistent disk is required. Persistent database state remains the source of truth because Resend idempotency keys expire after 24 hours.

Schema changes should stay additive and use new tables where possible because Critique has no Alembic migration framework and applies inspected, fail-loud startup migrations from `backend/app/database.py`. SQLite is used locally/in tests; PostgreSQL is production. Both paths must be covered by tests.

The main external prerequisite is sender verification and one explicitly approved test recipient. Email must not be described as live until a real delivery has been verified.

---

## 2. Existing database schema and relationships

`backend/app/models.py` defines exactly seven mapped tables.

| Table | Model | Important fields | Relationships / notes |
|---|---|---|---|
| `users` | `User` | `id`, `github_id`, `username`, `avatar_url`, `email`, `created_at`, `feedback_given_count`, `feedback_helpful_count`, `feedback_score` | `projects`, `project_views`. `email` is unique/indexed and nullable. |
| `projects` | `Project` | `id`, `title`, `description`, `url`, `image_url`, `created_at`, `feedback_count`, `last_feedback_at`, `last_served_at`, `discover_impressions`, `owner_id` | `owner`, `questions`, `views`. `last_feedback_at` exists but is not exposed in My Projects and is not used for unread/recency. |
| `questions` | `Question` | `id`, `text`, `is_active`, `created_at`, `project_id` | `project`, `responses`. Results use the latest active question. |
| `responses` | `Response` | `id`, `clarity`, `would_use`, `suggestion`, `created_at`, `question_id`, `user_id`, `ip_hash` | `question`, `user`. `user_id` is nullable for guests. No `is_read`, `read_at`, `notified_at`, goal, update, or improvement field. |
| `project_views` | `ProjectView` | `id`, `user_id`, `project_id`, `viewed_at` | Tracks signed-in project-detail views with a 24h app-level cooldown; it is **not** a maker feedback-read receipt. |
| `analytics_events` | `AnalyticsEvent` | `id`, `event_name`, `visitor_id`, `user_id`, `project_id`, `created_at` | DB-backed analytics only; no forwarding to an external analytics platform. |
| `email_login_tokens` | `EmailLoginToken` | `id`, `email`, `token_hash`, `created_at`, `expires_at`, `used_at`, `requester_ip_hash`, `return_to` | Single-use magic-link tokens valid for 15 minutes. |

There is no `Notification`, `NotificationPreference`, `Goal`, `Update`, `Improvement`, `FeedbackRead`, or `Unread` table. There is no database unique constraint on `(question_id, user_id)`; duplicate prevention is application-level plus a PostgreSQL row lock, as documented in `docs/feedback-reliability.md`.

Foreign keys are enabled per SQLite connection and enforced in PostgreSQL. Project deletion manually removes dependent `Response`, `Question`, `AnalyticsEvent`, and `ProjectView` rows before deleting the project. Any new project-linked tables must be added to that cleanup path.

---

## 3. Feedback/response schema and ownership rules

### Submission

`POST /api/projects/{project_id}/responses` in `backend/app/routes_responses.py`:

- Allows guests and signed-in users.
- Requires CSRF token and applies the `response_submit` rate limit (`10 / 300s`).
- Rejects owners responding to their own projects with `403`.
- Locks the latest active question; authenticated users are limited to one response per question, guests by `ip_hash` within one hour.
- Stores `clarity`, `would_use`, optional `suggestion`, `question_id`, `user_id`, and `ip_hash`.
- Increments `project.feedback_count`, sets `project.last_feedback_at`, and updates signed-in user feedback counters.
- Returns `201` or a calm `409` for duplicates. CSRF/rate-limit failures are handled by the frontend without losing drafts.

### Privacy and ownership

- `ResponseOut` is public and omits `suggestion`.
- `ResponseOwnerOut` includes `suggestion` and is returned only when `project.owner_id == current_user.id`.
- `/api/projects/{id}/results` computes `is_owner` from the authenticated session, never from client headers.
- Owner-only reach metrics (`discover_impressions`, `views_count`) and written responses are gated by the same session check.
- `GET /api/projects/{id}/results.csv` requires `get_current_user`, checks owner or `403`, and sanitizes spreadsheet formula injection.
- Delete project checks owner or `403`.

The `/project/{id}/results` HTML shell is public, but owner data is only returned by the authenticated API call. Notification work must preserve this boundary.

---

## 4. Current maker journey, dashboard, and gaps

### Current journey

1. Maker submits a project from the home page.
2. Maker visits `/my-projects`.
3. The page calls authenticated `GET /api/projects/my/list`, which filters `Project.owner_id == user.id` and returns newest-first projects with a total response count.
4. Maker opens `/project/{id}/results`.
5. Results show aggregate stats publicly; the owner additionally sees written feedback, reach metrics, and a CSV download.
6. Nothing prompts the maker to return after feedback arrives.

### Existing My Projects functionality

- Server route: `GET /my-projects` renders `frontend/my_projects.html`; the page itself is not auth-gated, but its API call is.
- Empty state: "No projects yet" with a submit CTA.
- Error state: retry button.
- Populated cards show a response pill, View project, View Feedback, Share, and Delete.
- Response count is computed across all questions for a project.

### Results surface

- `frontend/project_results.html` calls `/api/projects/{id}/results` once.
- Owner actions: "Get more feedback", Download CSV, owner-only written feedback filtered by clarity, reach metrics.
- Written feedback copy already tells responders: "Your written feedback is shared privately with the maker. Other visitors see your ratings only, not your name or written feedback."

### Gaps

- No unread/new badge or "new since last visit" indication.
- No last-results-viewed timestamp for makers. `ProjectView` tracks project detail views, not results reads.
- No notification subscription, preference, unsubscribe, or email link flow.
- No notification state, retry state, or dedup persistence.
- No mark-as-read API.
- No improvement note, goal, update, acknowledgement, or maker-authored follow-up.
- No "return because someone responded" trigger.
- `/my-projects` counts responses across all questions, while results count only the latest active question; this difference must be explained or normalized before showing new-feedback counts.

---

## 5. Email/provider audit

- Existing provider is **Resend** (`resend==2.55.0` in `backend/requirements.txt`).
- Secrets are environment variables: `RESEND_API_KEY` and `EMAIL_FROM` (`backend/app/config.py`, `render.yaml`). No secret values were read or recorded.
- `backend/app/email.py` currently has one purpose: `send_login_link`.
- Login email behavior:
  - Token row is committed before the send.
  - `send_login_link` returns `True`/`False` and never raises.
  - It uses `_build_client()` as a mockable seam.
  - It builds URLs from `settings.APP_URL` and never logs the token, API key, or recipient.
  - It wraps `client.send()` in a daemon thread joined for at most 10 seconds; a timeout is treated as failure.
  - There are no retries.
  - Templates are inline HTML/text with a blue header, wordmark, and full-width CTA.
  - Auth routes follow this with a generic response to avoid email-address enumeration.
- `docs/github-oauth-setup.md` documents manual Resend setup and says an unset key means login emails are not delivered.
- Resend 2.55.0 supports async sending via `send_async` with the httpx extra; httpx is already in requirements. Resend supports `Idempotency-Key` with roughly 24h TTL, which is useful for short-window duplicate suppression but not a replacement for persistent DB state.
- No notification templates, outbox, preference table, retry table, or worker exists.
- Current `EMAIL_FROM` value is not hardcoded in code. The production value/display name was not inspected.

**Decision:** reuse Resend. Do **not** add a second provider. Preserve magic-link sending exactly as-is. Add a separate sender identity and template path for notifications.

---

## 6. Analytics, deployment, and background infrastructure audit

### Analytics

`backend/app/routes_analytics.py` has a strict allowlist of 22 events:

`page_view`, `discover_view`, `project_view`, `feedback_form_viewed`, `feedback_start`, `feedback_submit`, `feedback_submit_attempt`, `feedback_submit_error`, `feedback_already_responded`, `project_submit`, `login_prompt_shown`, `login_started`, `login_success`, `feedback_resume`, `auth_method_selected_github`, `auth_method_selected_email`, `email_verification_sent`, `email_verification_success`, `share_ui_shown`, `share_copy_link`, `share_copy_post`, `share_option_clicked`.

Architecture:

- `POST /api/analytics/track` accepts only allowlisted event names; unknown names return `400`.
- Stores `event_name`, anonymous `visitor_id` from an HttpOnly cookie, optional `user_id`, optional validated `project_id`, and `created_at` in `analytics_events`.
- Extra query/body payloads are ignored; no free-form properties are stored.
- `static/analytics_events.js` is generated from the backend allowlist, and `backend/tests/test_analytics_event_allowlists.py` enforces byte-for-byte parity plus call-site coverage.
- Analytics is rate-limited and DB-backed; no forwarding to another analytics platform.

### Render deployment

`render.yaml` defines one web service:

- Build: `pip install -r backend/requirements.txt`.
- Start: `cd backend && uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Health check: `/health`.
- Env vars declared by name only: `APP_ENV`, `SESSION_COOKIE_SECURE`, `DATABASE_URL`, GitHub OAuth values, `SECRET_KEY`, `APP_URL`, `RESEND_API_KEY`, `EMAIL_FROM`.
- `DATABASE_URL` is set manually in Render (Neon PostgreSQL, pooled string).
- No worker service, cron service, Redis, persistent disk, or queue is declared.

### Background infrastructure

- No `BackgroundTasks`, `asyncio.create_task`, Celery, Redis/RQ, Dramatiq, APScheduler, or cron-based job code exists.
- The only concurrency is the daemon thread inside `send_login_link`.
- FastAPI startup uses an async lifespan that calls `init_db()` and disposes the DB engine on shutdown; this is the natural place to start/stop a tiny dispatcher.
- CI jobs are `test`, `production-deps`, and `visual`. Branch protection requires the `test` check (strict) and conversation resolution.

**Conclusion:** any durable notification feature must own its retry/dedup state. The existing runtime can support a small in-process dispatcher, but it must be idempotent because Render may restart or run more than one web instance.

---

## 7. Migration compatibility considerations

- No Alembic; no migration version table; no down path.
- `init_db()` calls `Base.metadata.create_all()` then dialect-specific inspected migrations for PostgreSQL and SQLite.
- New tables are created automatically by `create_all` and need no hand-written migration.
- Changes to existing tables must be guarded by `inspect()`, additive, dialect-parity covered, fail loud, and tested for idempotency.
- No data backfills in startup; no destructive or type-changing migrations.
- SQLite and PostgreSQL behavior must both be tested; local tests passing does not prove production.

**Plan consequence:** use new tables for preferences, feedback events, notifications, and the optional improvement note. Avoid adding columns to `users`, `projects`, `questions`, or `responses` in this phase. No production backfill: historical responses are treated as already read and receive no retroactive emails.

---

## 8. Recommended notification architecture

### 8.1 New tables

1. `maker_notification_preferences`
   - `user_id` PK/FK → `users.id`
   - `feedback_emails_enabled` boolean
   - `digest_enabled` boolean
   - `unsubscribe_token_hash` unique (opaque token stored only as a hash)
   - `created_at`, `updated_at`

2. `maker_feedback_events`
   - `id` PK
   - `response_id` unique FK → `responses.id`
   - `project_id` FK → `projects.id`
   - `owner_id` FK → `users.id`
   - `created_at`
   - `read_at` nullable — source of truth for unread feedback
   - `notified_at` nullable
   - `notification_id` nullable FK → `maker_notifications.id`

3. `maker_notifications`
   - `id` PK
   - `owner_id`, `project_id`
   - `kind` (`first_response`, `response_digest`)
   - `response_count`, `window_start`
   - `dedup_key` unique, `idempotency_key` unique
   - `scheduled_for`, `status`, `attempts`, `next_attempt_at`
   - `last_error_code` (no content, no recipient/token)
   - `created_at`, `sent_at`

4. `project_improvement_notes` (optional feature)
   - `project_id` PK/FK → `projects.id`
   - `note` text, `url` nullable
   - `created_at`, `updated_at`

No feedback text, responder identity, email address, or preference token is copied into notification rows.

### 8.2 Delivery flow

1. `create_response` stores feedback as today.
2. In a nested savepoint after the response row is created, record a `maker_feedback_event` and the required notification row. Any failure here is logged and swallowed; it must never turn a successful feedback submission into an error.
3. If this is the project's first response ever, create exactly one immediate notification with `dedup_key = first:{project_id}`, scheduled now.
4. For later responses, ensure one digest notification per rolling 24h window per project, e.g. `dedup_key = digest:{project_id}:{window_start}`, scheduled about 24h after `window_start`. The digest reports a count only.
5. A dispatcher started in the FastAPI lifespan claims due notifications. PostgreSQL can use `FOR UPDATE SKIP LOCKED`; SQLite uses a guarded single-process claim. A deterministic idempotency key is derived from the notification ID.
6. Sending goes through a new `_build_async_client()` seam in `backend/app/email.py` using Resend's async API. Provider failures update `attempts`, `next_attempt_at`, and `last_error_code`; after a small cap, the row becomes `dead` and is visible for operator triage. No exception reaches the feedback endpoint.
7. On success, set `sent_at`, mark related events `notified_at`, and leave unread state untouched. Delivery and read state are separate concepts.
8. No reminder, urgency, streak, or "someone is waiting" email is ever generated.

### 8.3 Email content and links

- First email subject: something plain like `Your project got its first response`.
- Digest subject: something like `New feedback for {project title}`.
- Body contains only: project name, response count, and a results CTA.
- No `suggestion`, ratings, responder identity, IP hash, or private content.
- Results CTA points to `/project/{id}/results`. If the maker is not signed in, the existing safe `return_to` login flow applies. Email links must not grant auth or bypass sessions.
- Every email includes a plain-language footer: why it was sent and a link to preferences/unsubscribe.
- Preference links contain one opaque token; the server validates the SHA-256 hash against the stored token and requires an explicit POST to change settings. The link itself grants no access to results.

### 8.4 Provider identity and safety

- Keep `EMAIL_FROM` for magic links; do not change that flow.
- Add `NOTIFICATIONS_EMAIL_FROM`, expected value `Critique <notifications@critique.page>`, declared by name in `render.yaml` and set by the owner in Render after verification.
- If the dedicated sender is not configured, notification emails are skipped/failed in the outbox; they must not silently use the login sender in production.
- Automated tests always mock the provider. No real emails are sent in CI or tests.

---

## 9. Proposed notification preferences UX

- Add a compact "Feedback emails" card to `/my-projects`; no redesign.
  - If the account has an email: show current state and a link to `/email-preferences`.
  - If GitHub-only with no email: show an honest note that email notifications need a verified email address. Linking an email to an existing GitHub account is a small optional follow-up phase, not required for the first release.
- `/email-preferences` works two ways:
  - Signed-in users manage settings normally with CSRF-protected POST.
  - Email-link users present an opaque token; the server hashes and validates it before showing a minimal page with explicit "Turn off feedback emails" / "Turn off digest" buttons.
- Preferences are specific and boring:
  - "Email me when a project gets its first response" (on/off).
  - "Send a daily summary instead of individual alerts" (on/off).
  - No marketing, product news, or re-engagement spam.
- **Recommended default:** on for project owners who already have an email on file, with a visible notice and one-click off. Treat this as a product decision to confirm; opt-in default is safer but reduces the loop. GitHub-only owners receive nothing until an email is linked.

---

## 10. Proposed unread feedback tracking

- Unread = `maker_feedback_events` for owned projects where `read_at IS NULL`.
- Historical responses existing before deployment get no event rows; the dashboard says "No new feedback since you last checked" rather than inventing unread counts.
- Add `POST /api/projects/{id}/feedback/mark-read` with:
  - authenticated user,
  - ownership check,
  - CSRF,
  - optional event IDs; if omitted, mark that project's unread events read.
- `project_results.html` calls this only after the owner results payload loads successfully. If loading fails, nothing is marked read.
- My Projects shows a small "N new" pill next to the existing response count. No private feedback text appears in email or on the dashboard card.

---

## 11. Proposed maker dashboard improvements

- Extend `/api/projects/my/list` DTO with `unread_count` and `last_feedback_at`; keep existing fields.
- Show existing total `response_count`, plus `N new` when `unread_count > 0`.
- Keep current newest-created ordering initially to avoid a redesign; a later optional "recent feedback" sort can be added if clearly useful.
- Honest empty states:
  - no projects → existing submit CTA;
  - projects but no responses → existing "No responses yet";
  - responses but none new → "All caught up" rather than a fake badge.
- Results page: after successful owner load and mark-read, show a quiet "You're caught up" state. Preserve current owner actions and privacy.
- No social counts, streaks, leaderboards, public badges, or gamification.

---

## 12. Optional feedback-to-improvement feature

Keep this minimal and owner-only:

- A small collapsible "What changed" note on the owner's results page.
- API: `GET`, `PUT`, `DELETE /api/projects/{id}/improvement-note`, all authenticated and owner-checked; writes require CSRF.
- Fields: short note text and optional URL.
- Validation:
  - note length cap;
  - URL must parse as `http` or `https` with a host; reject `javascript:`, `data:`, and relative URLs;
  - escape all rendered content;
  - never include note text in email or analytics.
- Empty state: "No note yet. If you act on this feedback, you can leave yourself a short note."
- No public display, no notifications to responders, no threads, no social feed. If this cannot stay small, defer it.

---

## 13. Analytics plan and privacy

Add only these allowlisted, privacy-conscious events:

- `notification_preferences_opened`
- `notification_preferences_saved`
- `feedback_marked_read`
- `improvement_note_saved`

Rules:

- Reuse existing analytics infrastructure; no new platform.
- Store only event name, visitor ID, optional user/project IDs, and timestamp.
- Never send or store email addresses, feedback text, note text, URLs, tokens, dedup/idempotency keys, or recipient identifiers in analytics.
- Do not add open/tracking pixels or per-email click identities.
- Regenerate `static/analytics_events.js` from `VALID_EVENTS`; keep `test_analytics_event_allowlists.py` green.
- Delivery health comes from `maker_notifications.status/attempts`, not from analytics.

---

## 14. Exact implementation phases

### Phase 0 — Audit and plan (this document)

- Done: schema/UX audit, email audit, analytics/deployment/background audit, consolidated plan.
- No application code changed.

### Phase 1 — Schema and provider foundation

- Add new models/tables in `backend/app/models.py`; rely on `create_all`, with no changes to existing tables.
- Add config for `NOTIFICATIONS_EMAIL_FROM` and an enable/disable flag; declare names in `render.yaml` without secret values.
- Add notification templates and a mocked async send seam in `backend/app/email.py`; leave `send_login_link` untouched.
- Add the outbox dispatcher module and wire start/stop into `backend/app/main.py` lifespan.
- Add new-table/schema/idempotency tests. No live sends.

### Phase 2 — Event capture, preferences, and read state APIs

- Hook `routes_responses.py` with savepoint-protected event/outbox creation; email failures never affect `201`.
- Add notification preferences, tokenized preference page, and mark-read routes.
- Add ownership, CSRF, token validation, dedup, retry, and privacy tests with mocked provider.

### Phase 3 — Dashboard and results UX

- Extend `ProjectListItem` and My Projects query.
- Add unread pill, caught-up state, and preferences entry point in `frontend/my_projects.html`.
- Add mark-read call and caught-up state in `frontend/project_results.html`.
- Add UI/render tests and intentional visual baseline updates only if the visible change is approved.

### Phase 4 — Improvement note (only if still small)

- Add `project_improvement_notes`, owner-only API, minimal results-page UI, URL/XSS validation, and tests.
- Defer if it starts expanding scope.

### Phase 5 — Analytics

- Extend backend allowlist and regenerate `static/analytics_events.js`.
- Add the four UI events at their call sites.
- Keep parity/call-site tests green.

### Phase 6 — Verification and release

- Run focused → related → visual → full suite locally; provider mocked.
- Open PR against `main` on `feat/maker-retention-loop` with understandable commits.
- Required CI: `test`, `production-deps`, `visual`; no bypass or weakening. Resolve conversations. Merge normally only if clean.
- After code is ready, complete sender verification and delivery test with an explicitly approved recipient before enabling live notifications.
- Monitor outbox status after deploy; do not modify production data.

---

## 15. Tests required

- **Schema/migrations:** new tables exist after `init_db()` on SQLite and PostgreSQL-shaped config; second run is a no-op; no existing table altered; no backfill; project deletion cleans new rows.
- **First feedback:** exactly one immediate notification for the first response; project title/count/CTA present; no private feedback content.
- **Digest:** later responses create one rolling 24h digest per project; boundary at ~24h; no duplicate digests; count reflects only unnotified responses.
- **Dedup/retry:** stable idempotency key; provider failure does not fail response submission; attempts/backoff/dead state; dispatcher claim prevents double send with concurrent workers/instances.
- **Preferences:** off state suppresses sends; missing email suppresses sends; opaque token invalid/revoked/malformed values rejected; token does not grant results access; CSRF on signed-in writes; rate limits preserved.
- **Auth/privacy:** non-owner cannot mark read, read notes, or change another project's preferences; written feedback remains owner-only; email bodies contain no suggestion/ratings/user/IP/token.
- **Unread:** historical responses are not unread; mark-read clears only owned events; failed results load does not mark read; card count matches backend.
- **Improvement note:** owner-only; URL scheme validation; XSS escaping; empty state; delete path.
- **Analytics:** allowlist parity; fired events are allowlisted; no forbidden payload fields.
- **Regression:** existing auth/CSRF/rate-limit/IDOR/privacy/migration/ownership/results/feedback-flow tests remain green.
- **Visual:** run `visual`; update baselines only for approved intentional UI changes.

No test may call a live provider or send to a real user.

---

## 16. External setup and decisions needed from the owner

1. **Sender verification:** verify `notifications@critique.page` (or the domain `critique.page`) in Resend. If DNS verification is required, Resend will show the exact records. Provide those records to me and confirm before any DNS change; I will not guess records or modify DNS.
2. **Render config:** set `NOTIFICATIONS_EMAIL_FROM` to `Critique <notifications@critique.page>` after verification. I will not read, write, or record API keys or other secret values.
3. **Approved test recipient:** nominate one address you control for a live delivery check. No email will be sent to production users before that explicit approval.
4. **Provider limits:** confirm the current Resend plan allows the expected notification volume and that there is no budget constraint I should design around.
5. **Default preference policy:** confirm the recommended default — email notifications on for owners who already have a verified email, with clear disclosure and one-click off. Alternative: opt-in only.
6. **GitHub-only makers:** decide whether to include the small email-linking flow now or defer; plan assumes notifications only for accounts with an email address in phase 1.
7. **Improvement note:** confirm whether to include it in the first release or defer; plan includes it only if it remains minimal.

---

## 17. Guardrails for implementation

- No second email provider.
- No Redis, Celery, new paid services, or new Render services without explicit approval.
- No destructive migrations, no production data changes, no backfills.
- No fake urgency, streaks, marketing emails, social features, or public private feedback.
- No email links that bypass authentication for results.
- No secrets, DNS records, or production API keys handled by the assistant.
- No claim that email is live until sender verification and actual delivery are confirmed.
