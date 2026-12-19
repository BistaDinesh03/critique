# Feedback submission reliability

This page describes how a feedback submission is expected to behave, what the
analytics events mean, and how to diagnose a production failure. It is the
reference for the reliability work tracked under Issue #86.

## Outcome taxonomy

A submission ends in exactly one of these states. Rows marked "Yes" are
failures; everything else is a completed or deliberately gated flow.

| Status | Meaning | What the visitor sees | Reason event | Legacy event | Failure? |
|---|---|---|---|---|---|
| `201` | Response stored (guest or signed in) | Confirmation plus a next project to review | `feedback_submit` | — | No |
| `409` | This person (or this guest IP within the last hour) already answered | Calm "you already gave feedback" state, form closed | `feedback_already_responded` | — | No |
| `401` | Not used by the current API (guest submissions are allowed). Reserved for a future sign-in gate | Inline sign-in prompt, draft kept | `feedback_submit_unauthorized` | — | No (deliberate gate) |
| `403` | CSRF token mismatch, or a project owner answering their own project | CSRF: one automatic retry, then "session expired, answers saved". Owner: the form is not offered | `feedback_submit_forbidden` | `feedback_submit_error` | Yes |
| `404` | Project or its active question disappeared | "This project is no longer accepting feedback", form closed | `feedback_submit_project_missing` | `feedback_submit_error` | Yes |
| `422` | Validation failed (bad enum, too long suggestion) | "Please check your answers and try again", draft kept | `feedback_submit_validation_failed` | `feedback_submit_error` | Yes |
| `429` | `response_submit` rate limit (10 per 5 minutes per IP) | "You have submitted several responses recently. Try again in about N seconds", draft kept | `feedback_submit_rate_limited` | `feedback_submit_error` | Throttling, not a defect |
| `5xx` | Server error | Generic "something went wrong on our side", draft kept | `feedback_submit_server_error` | `feedback_submit_error` | Yes |
| network | Request never reached the server | "Network error, answers saved", draft kept | `feedback_submit_network_error` | `feedback_submit_error` | Yes |

Reason events are additions: every existing error branch still emits `feedback_submit_error` so historical counts and dashboards remain comparable. Do not interpret the new events as a replacement for the legacy metric in already-recorded periods.

Raw backend `detail` strings are never rendered. A `500` detail is an internal,
and a `422` detail is a list of field errors; both are mapped to copy the
visitor can act on. The draft (answers plus suggestion) is saved on every
failure and on the sign-in gate, so a retry never starts from an empty form.

## Analytics event semantics

The public `POST /api/analytics/track` endpoint accepts only client-trackable
events. The events below are client-observed submission outcomes and remain
accepted there. Server-confirmed outcomes (`first_feedback_received`,
`project_published`, authentication outcomes, and notification/maker lifecycle
events) are server-authoritative: the public endpoint rejects them with `400`
and stores nothing, while trusted backend emitters record them through the
internal `track_event()` path.

* `feedback_submit_attempt` — one user-initiated submission. A `403` that is retried once with a fresh CSRF token is still **one** attempt.
* `feedback_submit` — the server returned `201`.
* `feedback_already_responded` — the server returned `409`. Completed state, not an error.
* `feedback_submit_error` — legacy failure event, kept for historical continuity. It still includes intentional `429` throttling.
* `feedback_submit_validation_failed` — server rejected request with `422`.
* `feedback_submit_rate_limited` — server returned `429`; intentional throttling, not an application defect.
* `feedback_submit_unauthorized` — defensive `401` gate; not counted as an error.
* `feedback_submit_forbidden` — `403` (CSRF/session or owner answering own project).
* `feedback_submit_project_missing` — `404`.
* `feedback_submit_server_error` — `5xx`.
* `feedback_submit_network_error` — request never reached the server.

### Reconciling attempts against outcomes

`feedback_recorded_outcomes = feedback_submit + feedback_already_responded + feedback_submit_unauthorized + max(feedback_submit_error, sum(reason error events))`

For a period after this change, legacy and reason events describe the same failures, so the larger count is used instead of summing both. Historical periods have only the legacy event. `feedback_unaccounted_attempts` is the non-negative remainder.

`feedback_application_defects` excludes intentional rate limiting and the defensive 401 gate.

## Authentication events

Authentication outcomes are recorded server-side so they do not depend on draft-resume flows. They are server-authoritative: the public `/api/analytics/track` endpoint rejects these names with `400` and records nothing, while the internal auth helpers write them through `track_event()`.

* `login_succeeded` — authoritative success for every GitHub and email login.
* `account_created` — new user row created, emitted separately from `login_succeeded`.
* `email_link_opened` — magic-link token consumed successfully.
* `email_link_expired` — token existed but expiry had passed.
* `email_link_invalid` — token unknown, already used, or malformed.
* `email_link_failed` — unexpected failure while finishing login.

Legacy client events `login_success` and `email_verification_success` remain for historical continuity and are not authoritative for ordinary sign-ins. Auth events carry only the anonymous visitor cookie and internal user id — never email, token, IP, or other auth material. Historical analytics rows were written before this trust boundary existed and have no provenance marker; they are preserved unchanged and cannot be retroactively verified as server-confirmed outcomes.

## Diagnosing production failures

Analytics can only say *that* a submission failed, not why. Every submission
now writes one line to the `app.feedback` logger:

```
feedback_submit status=<code> request_id=<id>
```

The request id is the same `X-Request-ID` returned to the browser, so a
`feedback_submit_error` event can be matched to the server's status. The line
never contains the request body, email address, IP address, or written
suggestion.

To classify failures in a deployment's logs:

```
# status distribution for feedback submissions
grep 'feedback_submit status=' <logs> | sed 's/.*status=\([0-9]*\).*/\1/' | sort | uniq -c
```

`403` points at CSRF/session handling, `429` at rate limiting, `422` at a
client sending an invalid enum or an over-long suggestion, and `5xx` at a
server-side fault. The 33 historical errors cannot be reclassified from the
existing analytics alone; this log line is what makes the next period
diagnosable.

## Causes addressed in this change

1. **CSRF token rotated on every page load.** Loading any page in a second tab
   replaced the cookie that the first tab's form had read, so a legitimate
   submission could be rejected with `403`. Pages now reuse the existing token;
   rotation happens only at the authentication boundary (login/logout), where
   it protects against session fixation.
2. **Technical error text shown to visitors.** The raw `detail` (including
   `500` internals and `422` lists) was rendered. Failures now map to
   actionable copy.
3. **`429` was unhandled.** It fell into the generic branch with no wait time
   and invited a retry loop. The client now reads `Retry-After`, tells the
   visitor how long to wait, and keeps the draft.
4. **Double submissions while a request was in flight.** A second submit
   (including the post-sign-in resume) could POST the same answer twice. An
   in-flight guard now allows only one request at a time.
5. **No failure diagnostics.** The new `app.feedback` line makes the status
   classes countable in production.
6. **Duplicate-check race.** Two concurrent submissions could both pass the
   duplicate check before either inserted. The active question is now locked
   with `SELECT ... FOR UPDATE` for the check and insert, which serialises
   submissions on PostgreSQL.

## Known limitations

* **Guest to signed-in identity.** A guest response is stored with a null
  `user_id`, keyed for duplicate detection by an HMAC of the IP for one hour.
  If the same person later signs in, the server treats that as a different
  identity and cannot link the two. This change does not add that linkage.
* **No database uniqueness constraint.** There is no unique index on
  `(question_id, user_id)`. The row lock closes the concurrent-submission race
  on PostgreSQL, but a unique partial index would be the durable guarantee and
  is left as a follow-up migration.
* **Rate limiting is per process.** The in-memory limiter does not share
  counters between instances. This is pre-existing and unchanged.
* **Historical errors.** The breakdown of the 33 recorded errors requires the
  deployment logs. The new log line only covers submissions after it ships.

## Tests

* `backend/tests/test_feedback_flow.py` runs the real page JavaScript in the
  Node rendering harness and covers success, `401`, `403` retry, `409`, `404`,
  `422`, `429`, `5xx`, network failure, draft retention, and double submit.
* `backend/tests/test_csrf.py` covers token reuse across page loads and token
  rotation on login.
* `backend/tests/test_responses.py` covers guest submission and the
  `app.feedback` outcome line (including that it contains no personal data).
