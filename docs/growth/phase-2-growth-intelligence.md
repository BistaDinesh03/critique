# Critique — Phase 2 Growth & Retention Intelligence

**Date:** 2026-11-29  
**Scope:** Research, analysis, validation, and planning only. No product features, infrastructure, production settings, DNS, notification configuration, user data, emails, DMs, or marketing posts were changed.  
**Production:** https://critique.page  
**Repository:** https://github.com/BistaDinesh03/critique

---

## 1. Executive summary

Critique is live and healthy. The merged maker-retention release is deployed, public pages render correctly on desktop and at 375 px, and private feedback remains owner-only. Feedback supply is already surprisingly healthy for the current size: **all 20 public projects have at least one response**, with a **median time to first feedback of about 3.6 hours**.

The real constraint is on the maker side. There are only **18 registered users** and **11 distinct project owners**; repeat project submission is concentrated in **2 owners**, one of whom owns 8 projects. That looks more like founder/test concentration than a repeat-user habit. At the same time, the newly deployed retention loop **cannot be measured**: there is no authoritative signup event, no server-side “first feedback received” event, no results-view event, no repeat-project flag, and no usable maker-return cohort through the existing dashboard.

**Primary bottleneck selected:** maker activation and repeat participation are too thin, and we cannot yet tell whether makers return to read feedback. Because feedback supply is not the current constraint, the first growth work should focus on getting a small number of *real* makers to submit a project and observing whether they come back — not on adding more reviewer supply or building new features.

The recommended first experiment is a **single, rule-compliant Show HN post** with a clear “submit one real project and ask one question” CTA, paired with a manual 7-day baseline comparison. It is free, reversible, and directly tests maker acquisition. A second, lower-effort test is a single `r/SideProject` post. Neither should be published without your explicit approval; this report only prepares them.

Email notifications remain **disabled**. No live notification email was sent, and sender verification plus one controlled recipient test remain prerequisites.

---

## 2. Production verification

All checks below were read-only. No fake users, projects, feedback, or test emails were created.

| Check | Method | Result |
|---|---|---|
| Health | `GET /health` | **200** `{"status":"ok"}` |
| Latest deployed commit | Render dashboard, service `critique` | **689ff24**, merge of PR #919, status **Live** / deploy succeeded |
| Homepage | Browser + HTTP | 200; title and submission form fields (`project-title`, `question-text`, submit button) present. No submission performed. |
| Discover | Browser + `GET /api/projects/` | 200; 20 projects listed, ranked feed renders, `total=20` |
| Project detail | Browser + public API for a sampled public project | 200; title, question, and feedback form controls present. No feedback submitted. |
| Project results | Browser + `GET /api/projects/{id}/results` | 200; aggregate `stats` present; signed-out visitor gets `is_owner=false`, `responses=[]`, `unread_count=0` |
| Maker dashboard | Browser at `/my-projects` | 200; signed-out visitor correctly sees the sign-in prompt. Authenticated unread badges were **not** tested because that would require a session/user. |
| Feedback privacy | `GET /api/projects/{id}/responses` | Public item fields are only `id`, `clarity`, `would_use`, `question_id`, `created_at`. No written suggestion, user ID, IP hash, or reviewer identity. Owner-only CSV/results remain gated in code. |
| Email preferences page | Browser | 200; page renders disclosure, toggles, and “Loading preferences…” state. Unauthenticated API calls produce expected 401s. |
| Notification endpoints | `GET /openapi.json` + unauth probes | `/api/notifications/preferences` exists and returns **401** without a session; token endpoint returns **404** for an invalid token; mark-read route exists (GET returns 405; POST is auth+CSRF protected in code). No POST was made. |
| Feature flag state | Repository config + provider evidence | `render.yaml` sets `FEEDBACK_NOTIFICATIONS_ENABLED=false`; no live notification email found in Resend. Runtime env is not exposed publicly, so this is treated as **disabled** until you explicitly approve the controlled test. |
| Mobile responsiveness | Playwright at 375×812 across six key pages | `scrollWidth == innerWidth == 375` on every page; viewport meta present; zero page errors. CI visual suite also passes at 375/496/511/768/1024/1280/1440 px. |
| New errors/regressions | Browser console on six pages | Only expected signed-out 401 responses from `/auth/check` and `/api/projects/my/list`. No unexpected JavaScript errors. Render “Build not found” in the logs UI prevented a server-log audit without selecting a build; no regression evidence from public checks. |

**Conclusion:** the release is operationally sound. The only caveat is that authenticated maker flows and live notification delivery are intentionally untested against production data.

---

## 3. Retention loop verification

The deployed retention loop consists of unread feedback state, dashboard/results badges, a mark-read endpoint, preference APIs, and a database-backed notification outbox with a dispatcher.

Verification performed without touching user data:

- The new preference page renders at `/email-preferences` with a noindex/no-referrer policy, disclosure copy, and toggles.
- The new API routes are present in the deployed OpenAPI schema.
- Unauthenticated access to session-scoped preferences is rejected (401).
- Invalid opaque preference links are rejected (404), so the capability-link path is not exposing preference state.
- Public project results return `unread_count=0` to non-owners, matching the privacy contract.
- Historical feedback was not backfilled into `maker_feedback_events`; therefore historical feedback is treated as read and cannot trigger email.
- The outbox feature flag is staged off; unread tracking still works while sending is off, so no backlog of real-recipient emails accumulates.
- No notification email was sent. Resend’s email list was searched for “feedback” and returned **No results found**.

**Owner-gated items still unverified:** actual `unread_count > 0` after new feedback, mark-read behavior, preference save/token rotation, and delivery status rows. These require an authenticated maker session and/or controlled test, neither of which was created for this audit.

---

## 4. Analytics audit

### 4.1 Event definitions and consistency

- The backend allowlist in `backend/app/routes_analytics.py` contains **27 event names**.
- The client mirror in `static/analytics_events.js` contains the same 27 names.
- `backend/tests/test_analytics_event_allowlists.py` enforces client/server parity and checks call sites, so basic definition drift is covered.
- The owner dashboard currently surfaces only the older **22** events; the five retention events added in Phase 1 are stored but not shown.

### 4.2 Funnel coverage

| Funnel step | Current signal | Assessment |
|---|---|---|
| 1. Visitor → signup | `page_view`, `login_prompt_shown`, `auth_method_selected_*`, `login_started`, `email_verification_sent`; narrow `login_success` / `email_verification_success` | **Not measurable.** No authoritative `signup`/`account_created` event. `login_success` fires only in draft-resume paths, not ordinary navbar sign-ins. New vs returning user cannot be distinguished. |
| 2. Signup → first project | `project_submit` after HTTP 201 | **Weak.** No server-side create event, no `project_id`, no first/repeat flag. Cannot pair the submitting user reliably across anonymous → authenticated states. |
| 3. Project → first feedback | `feedback_submit`, `feedback_form_viewed`, `feedback_start`, `feedback_notification_queued/sent/failed` | **Weak.** No server event at response creation. Notification-queued is conditional on eligibility and email enablement, so it is not a pure “first feedback received” signal. |
| 4. First feedback → maker returns | `maker_feedback_viewed` | **Partial.** Fires only when an owner successfully loads results with unread feedback and mark-read succeeds. Not a generic return event. |
| 5. Maker returns → views feedback/results | Same mark-read events | **Weak.** Results page emits only generic `page_view` without `project_id`; `ProjectView` rows track project detail views, not results views. |
| 6. Repeat project / repeat cycle | Repeated `project_submit`, `maker_returned_to_feedback` | **Not measurable.** No first/repeat dimension, no cycle ID, no cohort query. `maker_returned_to_feedback` requires new unread feedback. |
| 7. Reviewer → feedback on multiple projects | `feedback_submit` with optional `project_id` and `user_id` | **Not measurable through reporting.** Guest reviewers are server-deduplicated by HMAC IP hash, but analytics stores neither IP nor hash. Cross-device identity is lost; no repeat-reviewer metric exists. |

### 4.3 Reliability and identity

- Visitor ID is a 1-year `HttpOnly`, `SameSite=Lax` cookie, set only when `/api/analytics/track` receives an event. Clearing cookies, private browsing, or cross-device use creates a new identity.
- Client events may carry `visitor_id` and `user_id` together, but there is no alias table proving “this cookie became this user” at login.
- Server-side retention events deliberately use a fresh random visitor ID per event, so `unique_visitors` in the dashboard mixes cookie IDs with one-off random IDs and overcounts people.
- Client analytics uses fire-and-forget `fetch` with `keepalive: true`; failures and 429s are swallowed. There is no retry queue, `sendBeacon` fallback, idempotency key, or dedup.
- `/api/analytics/track` is CSRF-exempt, allowlisted, and IP-rate-limited to 60 requests/minute. Shared IPs can silently lose events.
- Project deletion back-deletes project-linked analytics rows, so historical event counts can change retroactively.
- `maker_notifications.queued_event_recorded` exists but is never read or updated; there is no durable marker that a queued analytics event was actually recorded.

### 4.4 Privacy posture

The analytics schema is fixed: `event_name`, `visitor_id`, `user_id`, `project_id`, `created_at`. No email, IP, free text, URL, token, or reviewer identity is stored. The dashboard is owner-allowlisted and aggregate-only. Tests explicitly assert that retention analytics contain no email or feedback text. Residual risks are the persistent pseudonymous visitor cookie and unvalidated extra query parameters being ignored rather than rejected.

### 4.5 Can the new retention loop be measured today?

**Not reliably.** The two maker events (`maker_feedback_viewed`, `maker_returned_to_feedback`) are stored in `analytics_events` and are strong signals that an owner actually cleared unread feedback. But they are excluded from the dashboard, use random visitor IDs, cannot be joined to browser funnels, and fire only when unread feedback exists. There is no way today to answer “what percentage of makers returned within 7 days?” through the existing reporting surface.

### 4.6 Minimum analytics work needed later (not done in this phase)

If you later authorize engineering work, the minimum useful changes are:

1. Server-side authoritative events: `signup`, `project_created(project_id, is_first)`, `first_response_received(project_id)`, and `results_viewed(project_id)`.
2. A durable user ↔ visitor alias written at login/verification so anonymous and authenticated funnels can be joined.
3. Expose the five retention events in the owner dashboard and replace event-count “ratios” with unique-user conversion.
4. Add first/repeat and reviewer-cross-project dimensions without storing private content.
5. Add client retry/backoff or server-side event dedup, and stop deleting historical funnel rows on project deletion.

---

## 5. Current growth baseline

### VERIFIED DATA

Source: public read-only API on 2026-11-29. Aggregates only; no usernames, project titles, private feedback, or identities are reproduced here.

| Metric | Value | Source / note |
|---|---:|---|
| Total registered users | **18** | `/api/stats.total_builders` |
| Total projects | **20** | `/api/stats.total_projects`; public list total = 20 |
| Total questions | **20** | `/api/stats.total_questions` — one active question per project |
| Total feedback responses | **64** | `/api/stats.total_responses`; also equals sum of public per-project counts |
| Projects with ≥1 response | **20 / 20** | Public per-project `response_count` |
| Responses per project | mean **3.2**, median **3.0** | Distribution: 1 response ×1, 2 ×1, 3 ×11, 4 ×7 |
| Distinct project owners | **11** | Derived from public `owner_id` field; aggregate only |
| Owners with >1 project | **2** | One owner has 8 projects; likely founder/test concentration rather than organic repeat behavior |
| Time to first feedback | **20 samples**; mean **8.53 h**, median **3.59 h**, range **0.01–72.95 h** | Derived from public project `created_at` and earliest public response `created_at`; accurate here because each project has one question |

### ESTIMATED DATA

- **Active makers:** no `last_seen`, login timestamp, or activity field exists. A rough proxy is 11 distinct project owners, but this is not “active users”.
- **Feedback supply health:** 3.2 responses per project and a 3.6 h median first response suggest supply is adequate at current volume. This is an interpretation, not a measured satisfaction score.
- **Repeat participation:** 2 owners with multiple projects is verified, but whether those are genuine repeat makers or test/founder activity is uncertain.

### DATA WE CANNOT CURRENTLY MEASURE

| Metric | Why not |
|---|---|
| Visitor → signup conversion | No authoritative signup event; dashboard ratios are event counts, not users |
| Signup → first project | No identity stitching, first-project flag, or project ID on `project_submit` |
| Maker returns to feedback | `maker_feedback_viewed` exists but is not exposed, joins poorly, and only fires on unread-clearing mark-read |
| Results views per project | Results page emits generic `page_view` without project ID |
| 7-day maker retention | No cohort table, `last_seen`, or reliable user-level visit series |
| Repeat project submissions as a rate | Raw owner counts exist, but no denominator/cohort or first/repeat flag |
| Reviewer participation and repeat reviewers | Public responses omit identity; analytics has no repeat-reviewer metric |
| Notification delivery | Flag is off, no approved live test, no outbox health endpoint |
| Feedback quality | Requires reading private suggestions with owner consent; not done |

### Historical artifact warning

`docs/analytics-snapshot.html` contains older event counts (for example, page views and feedback starts) but explicitly states that the reporting period is unspecified and that it is **not live data**. It is not used as a baseline here and must not be mixed with live DB counts.

---

## 6. Data limitations

1. **No authenticated production session was used.** Authenticated maker flows, unread badges with `unread_count > 0`, preference saves, and CSV export remain unverified against production.
2. **Analytics data is not publicly accessible.** `/api/analytics/dashboard` returns 401 without an allowlisted session; no credentials were requested.
3. **Identity is weak.** Anonymous and authenticated funnels cannot be reliably stitched; server retention events use random visitor IDs.
4. **Dashboard ratios are not conversions.** They are event-count-to-event-count percentages and can exceed 100%.
5. **Event loss is silent.** Client beacon failures, IP rate limits, and retried renders can undercount or duplicate events.
6. **No private feedback was inspected.** Feedback quality and reviewer satisfaction are unknown.
7. **The maker-retention cohort is brand new.** `maker_feedback_events` starts at deployment; historical feedback is treated as read.
8. **Outlier concentration.** One owner holds 8 of 20 projects, so maker-count and repeat-submission interpretations are fragile.

---

## 7. Growth bottlenecks ranked

Scoring is 1–5, where 5 means highest impact/evidence/confidence/difficulty/cost.

| Rank | Bottleneck | Impact | Evidence | Confidence | Difficulty | Cost | Why |
|---:|---|---:|---:|---:|---:|---:|---|
| 1 | **Too few real makers activate and repeat** | 5 | 5 | 4 | 2 | 1 | 18 users, 11 owners, 20 projects; only 2 owners have more than one project and one holds 8. Feedback supply is already adequate, so maker supply is the limiting side. |
| 2 | **Maker return/read-feedback loop is unmeasured and probably leaky** | 4 | 3 | 3 | 3 | 2 | Retention events exist but are not surfaced or joinable; no results-view event; no 7-day cohort. We cannot tell whether feedback changes behavior. |
| 3 | **Reviewer repeat and quality are unknown** | 3 | 2 | 2 | 3 | 1 | 64 responses across 20 projects is healthy volume, but no repeat-reviewer metric and no consented quality assessment exist. Do not invent a quality problem without evidence. |

### Two-sided platform reading

- **Makers** get feedback quickly (median 3.6 h), so the core promise appears to work at current scale. What is missing is more genuine makers and evidence that they return.
- **Reviewers** currently supply enough responses for every public project. There is no evidence that more reviewers are needed yet.
- **Reviewer motivation** should be treated as a secondary risk: the product gives a clear, small task (two structured questions plus optional suggestion), which is easy to complete, but we do not know whether reviewers come back.

## 8. Primary bottleneck selected

**Maker activation and repeat participation** — specifically, getting a small number of real makers to submit a real project and verifying whether they return for the next cycle.

Rationale: reviewer supply is not the constraint; the maker base is very small and concentrated; the return loop is unmeasured, so scaling acquisition before validating return would waste effort. The first experiment should therefore test acquisition while manually observing the return behavior of a tiny cohort.

---

## 9. 30-day growth plan

Solo-founder constraints: approximately 15–30 minutes per day, near-zero budget, no spam, no paid ads, no mass DMs, no fake social proof, no artificial urgency, no new infrastructure, no product changes during this phase.

### Week 1 — Establish the habit and prepare

- Record the verified baseline in a private note: date, 18 users, 20 projects, 64 responses, 20 projects with feedback, median 3.6 h.
- Repeat the public snapshot every 2–3 days using only aggregate API fields.
- Draft one Show HN post and one `r/SideProject` post. Do not publish.
- Verify live community rules in a logged-in browser where third-party sources were unverified.
- Prepare a list of *consenting* existing makers for later follow-up; do not contact anyone yet.

### Week 2 — One launch test, not a campaign

- Publish **one** rule-compliant Show HN post **only after your explicit approval**.
- Stay in the thread and answer questions honestly for the first few hours.
- Do not ask for upvotes, do not ask friends to comment, and do not repost.
- If Show HN is not appropriate or approved, use the prepared `r/SideProject` post instead — one channel, not both on the same day.

### Week 3 — Observe the loop manually

- With explicit consent, ask up to 5 existing makers to walk through their results page while thinking aloud. Never ask them to share private feedback text with you unless they volunteer it.
- Record only: did they find the results, did they read feedback, did they say they would submit again.
- Compare project/response counts against the Week 1 baseline.
- Continue genuine GitHub Discussion/DEV participation in 10-minute slots; no link drops unless directly relevant and disclosed.

### Week 4 — Decide and compound

- If the launch test produced real projects, write one short build-in-public retrospective using aggregate numbers only (for example, “what 64 responses taught us about project questions”). Do not expose private feedback.
- Decide whether to repeat, change, or stop each experiment using the table below.
- If maker return is still unobserved, keep acquisition paused and prioritize the analytics minimum in section 4.6 before further distribution.

---

## 10. Experiment table

| ID | Hypothesis | Target audience | Exact action | Channel | Time | Cost | Success metric | Target | Continue / change / stop |
|---|---|---|---|---|---:|---:|---|---|---|
| E1 | A public baseline habit will reveal whether growth is happening without new analytics. | Founder only | Snapshot `/api/stats` plus public per-project counts every 2–3 days; log date and aggregates only. | Private note | 10 min, twice weekly | $0 | Project and response deltas over 7 days | ≥5 new projects in 7 days after a distribution event | Continue if deltas are visible; change to weekly if flat; stop if it becomes busywork. |
| E2 | Real makers will submit a project when they see a concrete question-first promise. | HN builders trying side projects | Publish one hand-written Show HN post with problem, what was learned, and an explicit “submit one real project” CTA. Stay in thread. | Hacker News | 3–4 h prep + 2 h day-of | $0 | New projects within 72 h; first feedback received | ≥5 new projects and ≥3 receiving feedback | Continue if ≥5; change copy/CTA if 1–4; stop if 0 and no substantive comments. Never ask for upvotes. |
| E3 | A side-project community will give sharper feedback on the rubric itself. | Side-project builders | One post asking specifically: “What would make these feedback prompts more useful?” Disclose that you built it. | r/SideProject (after verifying live rules) | 45–60 min | $0 | New projects and substantive comments in 72 h | ≥3 new projects and ≥5 useful critique comments | Continue if real projects appear; change the ask if comments are only praise; stop if removed by moderators or no projects. |
| E4 | Consented observation will show whether makers actually return to feedback. | Up to 5 existing project owners who explicitly agree | Ask them to open their results page and describe what they do next. Record binary: found results / read feedback / would submit again. | Direct, consented conversation only — not mass outreach | 5 × 20 min | $0 | Makers who read feedback and say they would submit again | ≥3/5 read feedback, ≥2/5 would submit again | Continue if ≥2 would return; change onboarding/CTA if feedback found but not read; stop if no one consents. No private text collected. |
| E5 | Genuine technical participation builds trust and occasional qualified interest. | OSS/developer communities | 2 thoughtful replies per weekday in relevant threads; mention Critique only when directly relevant and disclosed. | GitHub Discussions, DEV, Indie Hackers if available | 10–15 min/day | $0 | Qualified visits/projects correlated with activity period | ≥2 projects during the 4-week window | Continue if any qualified project appears; change communities if no response after 2 weeks; stop if it displaces E2/E4. Attribution is correlation only. |
| E6 | A data-led write-up will create durable credibility. | Founders/developers who read build-in-public content | One article using only aggregate numbers and a public demo; no private feedback or user stories without written consent. | DEV Community or Indie Hackers | 2–3 h | $0 | Projects created within 7 days of publication | ≥2 projects or ≥3 substantive replies | Continue if it sparks qualified discussion; change angle if clicks but no projects; stop if no meaningful response after one article. |

**Decision principle:** one experiment at a time gets a real CTA and a measured outcome. Do not run E2 and E3 simultaneously; one launch spike plus one follow-up retrospective is enough for a solo founder.

---

## 11. Outreach opportunity research

No posts were made and no one was contacted. Rules below are from primary pages where available; unverified items are marked.

| Channel | Why relevant | Rules / limitations | Genuine contribution | Natural angle | Worth time? |
|---|---|---|---|---|---|
| [Hacker News — Show HN](https://news.ycombinator.com/showhn.html) | Free, open-source tool builders can try directly. | “Something you’ve made that other people can play with”; non-trivial; no signup/email barrier ideally; no asking for upvotes or comments; don’t use HN primarily for promotion ([guidelines](https://news.ycombinator.com/newsguidelines.html)). New-account restriction is third-party only, **unverified** on official pages. | Answer feedback/validation threads; discuss what the rubric taught you. | `Show HN: Critique — structured feedback for side projects (free, open source)`; ask for blunt critique. | **High** — once, if tryable without gate. |
| [r/SideProject](https://www.reddit.com/r/SideProject/about/sidebar/) | Purpose-built for sharing and receiving project feedback. | Direct rule page returned 403; indexed sidebar asks for `[Project name] - [Short description]`. Verify live sidebar before posting. Promotion is the sub’s purpose, but quality and reciprocity still matter. | Give detailed feedback to other builders first. | “Critique — free open-source tool for structured startup feedback. What would make the prompts more useful?” | **High** — cheap, very on-topic after live rule check. |
| [r/indiehackers](https://www.reddit.com/r/indiehackers/about/rules/) | Bootstrapped founders giving/receiving critique. | Direct rules 403; third-party sources report a `SHOW IH` flair and one-time self-promotion for feedback, not advertising. **Unverified primary.** | Share a build-in-public lesson, not a signup push. | “What structured founder feedback taught us about asking better questions.” | **Medium** — on-topic but one-shot and rule details need live confirmation. |
| [Indie Hackers](https://www.indiehackers.com/about) | Audience explicitly shares experiences and gives/receives feedback. | Community purpose confirmed; terms prohibit spam/auto-responders. Current invite-only enforcement and any promo ratio are **unverified**; no dedicated public guideline found. | A retrospective with aggregate data; tool link secondary. | “What 64 structured responses taught us about project questions.” | **Medium-high if you already have access; low if not.** |
| [DEV Community](https://dev.to/terms) | Developer audience; good for the engineering story. | Content must be on-topic, substantial, and not primarily promotional; link-only posts are disallowed; disclose AI assistance per [Code of Conduct](https://dev.to/code-of-conduct). | Technical article about rubric design or open-source lessons. | “How we designed a structured feedback rubric for side projects.” | **Medium** — content/SEO value, not a launch spike. |
| [GitHub Discussions](https://docs.github.com/en/discussions/collaborating-with-your-community-using-discussions/about-discussions) | Critique is OSS; trust comes from helping builders. | GitHub says discussions are for collaboration, questions, and announcements; per-repo rules apply ([community guidelines](https://docs.github.com/en/site-policy/github-terms/github-community-guidelines)). No platform-wide promo quota found. | Answer real questions; contribute issues/PRs; mention your OSS tool only when relevant and disclosed. | “I maintain an OSS feedback tool — here’s what we learned.” | **High for trust, low for immediate traffic.** Good daily habit. |
| [Product Hunt](https://help.producthunt.com/en/articles/3615694-community-guidelines) | Early adopters who give feedback. | No mass messaging, no upvote asking/incentivizing/bots, no self-promotion in comments; profiles must be personal. Spend time participating before launching ([how it works](https://help.producthunt.com/en/articles/17734306-1-how-product-hunt-works)). | Try and critique others’ launches first. | Ask people to “try it and leave feedback”, never to upvote. | **Medium** — one-day spike, needs account history and prep. |
| [MicroLaunch](https://microlaunch.net) | Low-friction launch listing aimed at makers. | Site is a launch platform; only generic terms found. Specific promotion limits **unverified**. | List once; give roasts to other launches. | “Free OSS tool for structured startup feedback — what’s missing?” | **Low-medium** — cheap secondary listing, smaller audience. |
| [Hashnode](https://hashnode.com/code-of-conduct) | Technical blog audience. | Code of Conduct effective 2026 forbids bulk posting, engagement farming, and using the platform primarily for self-promotion; technical posts and relevant links are welcome. | Original tutorial; repurpose DEV article rather than double-post. | Rubric design or OSS architecture case study. | **Low-medium** — writing cost; only if repurposed. |
| [Lobsters](https://lobste.rs/about) | Sophisticated OSS audience. | Entrepreneurship is off-topic; self-promo under 25% of recent activity and no self-promo for first 70 days; invite tree. | Technical writeup only, after genuine participation. | Rubric engine design, not a launch. | **Low** — poor ROI for a student founder right now. |
| r/webdev | Large developer audience. | Official rules not verifiable from primary fetch (403); third-party sources report a 9:1 participation norm, **unverified**. | Answer technical questions; disclose and mention only when relevant. | No launch post. | **Low for launch, medium for genuine help.** |

---

## 12. Weekly founder routine

### Daily — 15–30 minutes maximum

| Time | Task |
|---:|---|
| 5 min | Private metrics note: date, users, projects, responses, projects with feedback. Aggregate numbers only. |
| 10 min | One genuine reply in a relevant GitHub Discussion, DEV thread, or Indie Hackers thread. No link unless directly relevant and disclosed. |
| 10 min | One experiment task: draft/refine Show HN copy, prepare r/SideProject version, or plan a consented maker walkthrough. |
| 5 min | Log what was done and any observed response. Do not check social metrics repeatedly. |

### Weekly review — 30–45 minutes

1. Compare this week’s public aggregates with last week: users, projects, responses, projects with feedback.
2. Record any distribution event and the 72-hour delta. Attribution is correlation only; do not overclaim.
3. Review each active experiment against its target and decision rule.
4. Pick exactly one experiment for the next week; pause the rest.
5. If a maker consented to a walkthrough, record only three booleans: found results, read feedback, would submit again. No private text.
6. Write a one-paragraph decision: continue, change, or stop.

### Metrics to monitor with existing data

- Total registered users (`/api/stats.total_builders`)
- Total projects (`/api/stats.total_projects`)
- Total responses (`/api/stats.total_responses`)
- Projects with ≥1 response (public per-project counts)
- Responses per project distribution
- Time to first feedback (public timestamps, sampled monthly)
- Distinct owners and owners with >1 project (aggregate `owner_id` counts)
- Notification flag state: **off** until explicit approval
- Raw retention event counts only if/when you have an authorized owner session

### What NOT to spend time on

- Mass unsolicited DMs or asking friends to upvote/comment
- Paid ads, fake testimonials, fake engagement, artificial urgency
- Building new features or redesigning the app during this phase
- Changing Render settings, DNS, notification config, or user data
- Reading private feedback without the owner’s explicit consent
- Chasing every directory/launch site; E2 and E3 are enough
- Gaming analytics with test accounts or fake projects

---

## 13. Metrics dashboard specification using existing data

This is a **manual spec**, not a new dashboard. It can be kept as a private spreadsheet or note.

| Column | Source | Privacy | Cadence |
|---|---|---|---|
| Date | Manual | None | Every 2–3 days |
| `total_builders` | `GET /api/stats` | Aggregate count only | Every 2–3 days |
| `total_projects` | `GET /api/stats` | Aggregate count only | Every 2–3 days |
| `total_responses` | `GET /api/stats` | Aggregate count only | Every 2–3 days |
| `projects_with_feedback` | Public project list `response_count > 0` | Aggregate count only | Weekly |
| `mean_responses_per_project` | Public per-project counts | Aggregate only | Weekly |
| `median_time_to_first_feedback_h` | Public project and response timestamps | Aggregate only; no feedback text | Monthly |
| `distinct_project_owners` | Public `owner_id` values, counted | Count only; never store IDs in growth notes | Weekly |
| `owners_with_multiple_projects` | Same, counted | Count only | Weekly |
| Distribution event | Manual note | None | When it happens |
| 72h project delta | Difference of `total_projects` | Aggregate only | After each distribution event |
| Notification flag | Operational note | No secrets | Weekly; expected `off` |

**Do not include:** usernames, emails, project titles, private suggestions, reviewer identities, IP hashes, auth tokens, preference tokens, or raw analytics rows.

**Not available in this dashboard:** visitor→signup conversion, maker return rate, 7-day retention, repeat-reviewer rate, notification delivery. Those require the analytics work in section 4.6.

---

## 14. Immediate next 3 actions

1. **Record the baseline today** in a private note: date, **18 users / 20 projects / 64 responses / 20 projects with feedback / median 3.59 h to first feedback**. Repeat the same aggregate snapshot in 7 days and after any distribution event.
2. **Prepare — do not publish — two drafts:** one Show HN post and one shorter `r/SideProject` version. Verify the live rules in a logged-in browser, especially the Reddit sidebar and any HN account restriction. Wait for your explicit go-ahead before posting either one.
3. **Keep email notifications off and complete prerequisites in order:** verify the dedicated sender in Resend, set `NOTIFICATIONS_EMAIL_FROM`, approve exactly one recipient test, inspect the email for privacy, and only then set `FEEDBACK_NOTIFICATIONS_ENABLED=true`. If any step is not approved, leave it disabled.

---

## Appendix — evidence boundaries

- All production numbers in this report came from public, read-only endpoints on 2026-11-29 or from the repository at merge commit `689ff24`.
- No test users, projects, feedback, emails, DMs, posts, DNS changes, or production setting changes were made.
- Where data could not be verified, the report says so. No missing number was invented.
- Community rules marked “unverified” were not confirmed from a primary source; check them live before any future posting.
