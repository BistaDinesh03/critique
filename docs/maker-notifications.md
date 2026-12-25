# Maker feedback notifications

Critique can email project owners when their projects receive feedback. The
goal is a gentle return loop, not a marketing channel.

## What is sent

| Situation | Email | Timing |
|---|---|---|
| First tracked response on a project | One `first_response` email | About 2 seconds after the response is saved |
| Later responses on that project | One digest per project | About 24 hours after the first response in the window |

Every email contains only:

- the project name,
- the number of new responses,
- a link to the authenticated results page, and
- a link to change notification preferences.

Emails never contain written feedback, reviewer identity or answers, reviewer
email addresses, auth tokens, raw preference tokens, or internal identifiers.
The preferences link carries an opaque HMAC-derived token; only its SHA-256
hash is stored. Rotating a preference (including any preference save) revokes
older links, and links expire after
`NOTIFICATION_PREFERENCE_TOKEN_MAX_AGE_DAYS` (default: 365 days).

## Eligibility and defaults

- Feedback emails are **on by default** for project owners who already have a
  *verified* email address on file. "Usable" now means verified: an address
  counts only once its control is proven — a GitHub-verified address captured
  at sign-in (Phase 2, scope `user:email`, endpoint `/user/emails`), a
  consumed magic sign-in link for that address, or the notification-email
  verification flow on `/email-preferences`. A stored-but-unverified address
  never enables delivery.
- A signed-in maker sees a clear disclosure on `/my-projects` with a link to
  `/email-preferences`. The disclosure is hidden for signed-out visitors.
- Opting out is immediate: saving a preference cancels pending work in the
  same transaction and wakes a sleeping dispatcher, and a disabled type is
  never sent. Eligibility is also re-checked immediately before any provider
  call.
- **GitHub-only makers participate via verified-email capture or manual
  verification.** At GitHub sign-in a *verified* GitHub address (primary
  preferred) is attached for notifications — never a public-profile or
  unverified address, never an address owned by another account, and never
  overwriting an existing verified address. Makers without a suitable
  GitHub address can add and verify one on `/email-preferences`; the
  verification token is purpose-bound, hashed, single-use, and cannot sign
  anyone in or create/link accounts. Until an address is verified, such
  makers receive no notification emails (unread badges/results still work);
  that is a safe state, not a failure. Existing addresses stored before
  Phase 2 fail safe (no delivery) until a proof happens again — a magic-link
  sign-in or a one-click re-verification restores delivery; nothing is
  retroactively marked verified.
- Lifecycle counting: **queued** = outbox row accepted (once, at creation);
  **sent** = provider accepted the request (once per notification, terminal)
  — acceptance is not proof of recipient receipt or reading, and nothing is
  counted as recipient-delivered; **failed** = attempts exhausted
  (dead-lettered, once per notification), with individual retryable attempts
  kept on the outbox attempt ledger; cancelled notifications end as skipped
  and are never counted as sends.
- Feedback that existed before this feature shipped is not backfilled: it is
  treated as already read and never triggers email. Only responses submitted
  after deployment create `maker_feedback_events` rows.

## Unread feedback in the app

- `GET /api/projects/my/list` includes `unread_count` per owned project, which
  the dashboard renders as a small badge plus a "new responses" line.
- `GET /api/projects/{id}/results` includes `unread_count` for owners only.
  After a successful owner render, the page sends one CSRF-protected
  `POST /api/projects/{id}/feedback/mark-read`. Visitors and failed loads never
  call it.
- `maker_returned_to_feedback` and `maker_feedback_viewed` analytics events
  carry only an anonymous visitor ID and the maker's user/project IDs.
- Notification and maker lifecycle events (`feedback_notification_queued`,
  `feedback_notification_sent`, `feedback_notification_failed`,
  `maker_feedback_viewed`, `maker_returned_to_feedback`) are
  server-authoritative: trusted code in `backend/app/notifications.py` records
  them through the internal `track_event()` path, and the public
  `/api/analytics/track` endpoint rejects those names with `400` and stores
  nothing. Historical rows lack a provenance marker, are preserved unchanged,
  and cannot be retroactively verified as server-confirmed.

## Delivery architecture

The outbox is the database, not process memory. Four tables back it:

| Table | Purpose |
|---|---|
| `maker_notification_preferences` | One row per maker; default-on preferences and the hashed preference link |
| `maker_feedback_events` | One tracked response, its read state, and its notification link |
| `maker_notifications` | Durable pending/processing/sent/dead outbox row with a unique dedup key and Resend idempotency key |
| `maker_notification_attempts` | Append-only send outcome and error code; no recipient or content |

The feedback submission commits before scheduling is attempted. Scheduling
uses its own database session and is guarded again at the route boundary, so a
notification failure can never turn a successful `201` into an error for the
reviewer.

A single dispatcher runs in the FastAPI lifespan. It claims at most
`DISPATCH_BATCH_SIZE` due rows per pass using a conditional update: if two
instances see the same row, only the one that wins the five-minute lease
claims it. Failed sends retry with capped exponential backoff (default: 4
attempts, 60/120/240 seconds, cap 1 hour), and the final failure records a
`dead` row. A restart can safely re-claim expired leases. Resend's idempotency
key prevents a duplicate email if a row is somehow delivered twice. No Redis,
Celery, external queue, persistent disk, or new service is required.

The dispatcher is event-driven rather than a fixed poller. After a startup
dispatch pass it sleeps until the earliest `scheduled_for` /
`next_attempt_at` of any pending or processing row; when the outbox is empty it
waits indefinitely without querying PostgreSQL. Scheduling a new notification,
canceling pending work through preferences, or deleting a project wakes a
sleeping dispatcher after commit via a thread-safe in-process signal, so newly
due work is delivered without waiting for a poll. With no database activity the
Neon compute can reach its normal five-minute scale-to-zero window while the
Render process is idle. Only an unexpected dispatcher/database error retries
on the fixed interval; it is not an idle polling loop.

## Configuration

Add these environment variables through the existing Render service and local
`.env` workflow:

| Variable | Default | Purpose |
|---|---|---|
| `NOTIFICATIONS_EMAIL_FROM` | empty | Verified dedicated sender, e.g. `Critique <notifications@critique.page>`. Required before any send. |
| `FEEDBACK_NOTIFICATIONS_ENABLED` | `true` locally; `false` in `render.yaml` | Email/outbox switch. Unread tracking always stays active; disabled feedback is marked as not needing email so it cannot be digested later. |
| `NOTIFICATION_DISPATCH_INTERVAL_SECONDS` | `30` | Retry delay after an unexpected dispatcher/database error (minimum 5). It is not an idle poll interval; normal sleeps follow the next due time or wake signal. |
| `NOTIFICATION_MAX_ATTEMPTS` | `4` | Failed-send attempts before a row becomes `dead`. |
| `NOTIFICATION_PREFERENCE_TOKEN_MAX_AGE_DAYS` | `365` | Maximum age of an emailed preference link. |
| `DB_POOL_IDLE_TIMEOUT_SECONDS` | `240` | Release pooled PostgreSQL connections after this many seconds without pool activity (minimum useful value is above the reaper interval; `0` disables). The release uses no SQL queries and skips connections currently checked out. SQLite tests have no reaper. |

`RESEND_API_KEY` is reused. Magic-link sign-in continues to use `EMAIL_FROM`
and its existing template; `NOTIFICATIONS_EMAIL_FROM` is deliberately separate.

If the dedicated sender is not configured, due rows stay pending and are
retried rather than silently falling back to the login sender. Production
requirements pin a Resend SDK version with `send_async`; the request path does
not block on the provider.

## Rollout checklist

1. Verify the dedicated sender/domain in Resend. No DNS records are changed by
   this repository automatically.
2. Set `NOTIFICATIONS_EMAIL_FROM` in Render after verification. Leave
   `FEEDBACK_NOTIFICATIONS_ENABLED=false` for the initial deployment so no
   feedback can accumulate pending emails; the dashboard's unread state still
   works while the switch is off.
3. Test with one explicitly approved recipient and confirm the email contains
   no private feedback. Only after that approval, set
   `FEEDBACK_NOTIFICATIONS_ENABLED=true` for live delivery.
4. Monitor `maker_notifications.status/attempts` and the
   `feedback_notification_queued/sent/failed` allowlisted events for health.

See [api.md](api.md) for endpoint contracts.
