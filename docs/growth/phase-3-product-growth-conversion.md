# Critique - Phase 3 Product Growth & Conversion

**Date:** 2026-12-16
**Scope:** Small, conversion-focused UX and copy changes across landing, Discover, project detail, and README accuracy. No backend API, database schema, analytics event definitions, notification behavior, production settings, user data, emails, or accounts were changed.
**Branch:** `feat/phase3-product-growth-conversion`
**Baseline:** `main` at `15f5c328f504c094ded66ffcd3ae56249d70228f` (Phase 2 deployed and verified)
**Product model preserved:** "Ask one question. Get real answers." Makers ask one focused question; visitors give two structured ratings plus an optional private written suggestion; written suggestions stay private to the maker, while visitors see ratings only.

---

## 1. Executive summary

Phase 3 made a deliberately small set of conversion improvements where the product was underselling or obscuring its existing value:

1. **Landing page states the real offer and guest path.** The hero, social proof, how-it-works, form reassurance, and final CTA now name the concrete output (quick structured ratings plus private written suggestions) and say that feedback does not require an account. The screenshot helper states the `https://` requirement up front.
2. **Discover states the task and guest path.** The page subtitle now says each project asks one question, the visitor gives two quick ratings and an optional private suggestion, and no account is needed.
3. **Project detail puts the question first.** The Maker's Question now appears after the project summary and visit link but before the screenshot, while the screenshot still precedes the feedback form. On a 375x812 viewport the question is visible without scrolling.
4. **Visitor feedback form explains effort and access.** A visible note before the form says no account is needed and describes the two ratings plus optional private suggestion. The existing privacy wording is unchanged.
5. **Visitor success step stops pitching the owner's badge.** After a visitor submits feedback, the confirmation no longer creates a README badge link for the project they just reviewed. The confirmation, dismiss control, Discover link, and next real project link remain.
6. **README matches actual behavior.** The README now says browsing and giving feedback work without an account, and sign-in is for submitting or managing projects.

No new analytics events were added and no funnel ratios were redefined. The honest measurement position from Phases 1-2 is unchanged: unique-person conversion funnels are still not measurable from the current events, and the UI changes are not claimed to have moved production metrics.

---

## 2. Audit evidence and opportunity scoring

### 2.1 Local audit setup

The live-app audit used a local seeded SQLite database (4 users, 4 projects, 8 responses) served on `127.0.0.1:8099`. Desktop (1280x900) and mobile (375x812) screenshots of landing, Discover, project detail, feedback form, owner states, results, and email preferences were captured before and after the changes. No production data, user accounts, or external services were touched.

### 2.2 What the audit found

- The product accepts guest feedback (`routes_responses.create_response` uses the optional current-user dependency and has explicit guest coverage), but the landing hero note only said "No account needed to browse", which implied feedback required sign-in. README also said sign-in was required to give feedback.
- Maker-facing copy described "focused feedback" or "responses" without naming what the maker actually receives: structured ratings and private written suggestions.
- On mobile, the Maker's Question appeared after a tall project screenshot, starting near or below the 812px fold. Visitors saw the image before knowing what the maker was asking.
- The active feedback form did not restate that no account is required or how short the task is.
- The visitor success confirmation included `Get a live feedback badge for your README` for the reviewed project, which is owner-oriented and off-task for a reviewer.

### 2.3 Scored shortlist

Scale 1-5; higher impact/evidence/confidence means stronger case, higher effort means more work. Effort of 1 is a small copy/markup change.

| Candidate | Impact | Evidence | Confidence | Effort | Decision |
|---|---:|---:|---:|---:|---|
| Landing: name maker value and guest feedback | 4 | 4 | 4 | 1 | Implemented |
| Project detail: show Maker's Question before screenshot | 4 | 4 | 4 | 1 | Implemented |
| Visitor form: state no account and short task | 3 | 3 | 4 | 1 | Implemented |
| Visitor success: remove owner badge link, keep next steps | 3 | 4 | 4 | 1 | Implemented |
| Discover: state one question, effort, and guest path | 3 | 3 | 4 | 1 | Implemented |
| README: correct guest feedback wording | 2 | 5 | 5 | 1 | Implemented |
| New analytics/signup gate/full redesign | - | - | - | - | Rejected: would change contracts or exceed scope without evidence |

---

## 3. Changes

| Area | File | Change |
|---|---|---|
| Landing | `frontend/index.html` | Hero supporting copy now names quick ratings plus private written suggestions. Hero note says feedback needs no account and sign-in is only when posting a project. Social-proof subtitle describes one focused question, two quick ratings, and an optional private suggestion. How-it-works step 03, form reassurance, and final CTA name structured ratings and private written suggestions. Screenshot helper asks for a direct `https://` image link. |
| Discover | `frontend/discover.html` | Subtitle now reads: each project asks one question from its builder; give two quick ratings and an optional private suggestion, no account needed. |
| Project detail | `frontend/project_detail.html` | Maker's Question renders after project summary/visit link and before the screenshot. Screenshot still renders before the feedback form. Active visitor form renders a styled `feedback-effort-note` before the form: no account needed, two quick ratings, optional private suggestion for the maker. Visitor success no longer creates `project-badge-link`. |
| README | `README.md` | Corrected guest feedback and sign-in wording to match actual behavior. |
| Regression tests | `backend/tests/test_phase3_growth_conversion.py` (new) | Covers landing value/guest copy, Discover copy, README accuracy, question/screenshot/form ordering, visitor no-account note and privacy, owner and already-responded views without visitor note/form, and success confirmation without badge and with next-project link. |
| Existing test contracts | `backend/tests/test_homepage_community.py`, `test_project_form.py`, `test_feedback_ux_sprint1.py`, `test_feedback_flow.py`, `test_discover_freshness.py` | Updated assertions that intentionally pinned the old copy, old ordering, or old visitor badge link. |
| Visual baselines | `backend/tests/visual_baselines/homepage_*.png` (7 widths) | Regenerated intentionally because landing copy changed at every width (mobile and desktop). All 49 auth baselines were unchanged and still pass. |

No changes were made to routes, schemas, models, migrations, notification code, analytics allowlists, analytics payloads, or dashboard ratios.

---

## 4. Growth funnel measurement status (honest reporting)

This phase made **no** analytics changes and did not query production data. The status below reflects the current event contract and dashboard definitions in `backend/app/routes_analytics_dashboard.py`; unavailable ratios stay unavailable rather than being filled with legacy events.

| Funnel step | Available signal | What can be reported | What cannot be claimed |
|---|---|---|---|
| Visitor -> maker account | Server-side `account_created`, `login_succeeded`; legacy client `login_started` | Raw event counts | Unique visitor-to-account conversion. Anonymous visitor IDs are cookie/random IDs, not verified people, and no alias table proves "this cookie became this user" at login. `login_succeeded_per_login_started` is unavailable because it mixes authoritative server events with legacy client instrumentation. |
| Account -> first project | Server-side `project_published` | Raw published project count and project cohort data | `project_published_per_project_create_attempt` (mixes server published with client attempts). Legacy `project_submit` is not combined with `project_published`. No first/repeat project dimension exists. |
| Project -> first feedback | Server-side `first_feedback_received`; in-range project cohort counts | Project-cohort ratio `published_projects_with_first_feedback_per_project_published` where both events are in range; median/average seconds to first feedback for paired projects | Unique-person or all-time conversion; project-level cohort ratio is not unique users. |
| Feedback -> maker reads | `maker_feedback_viewed` (mark-read transition) | Raw counts | `maker_feedback_viewed_per_first_feedback_received`: mark-read can repeat for later feedback and is not one view per first feedback. |
| Maker reads -> maker returns | `maker_returned_to_feedback`, `maker_results_page_viewed`, `maker_my_projects_viewed` | Raw counts for owner pages/returns | `maker_returned_to_feedback_per_maker_feedback_viewed`: repeated mark-read transitions are not a viewer cohort. No 7-day return cohort query exists. |
| Feedback submission | `feedback_form_viewed`, `feedback_start`, `feedback_submit`, `feedback_submit_attempt`, reason-specific failure events | Event-count ratios where definitions are comparable, e.g. `feedback_starts_per_project_view`, `feedback_submits_per_feedback_start`, `feedback_submit_errors_per_feedback_submit_attempt` | Unique-visitor conversion; `feedback_submit_attempts_per_feedback_start` and `feedback_submits_per_feedback_submit_attempt` are unavailable due to different instrumentation start dates. Guest feedback is intentional, so making sign-in a success metric would be wrong. |
| Sharing | `share_ui_shown`, `share_copy_link`, `share_copy_post`, `share_option_clicked` | Raw counts; `published_projects_with_any_share` as a project-level presence count | Proof that a share completed or drove a visit. |

Additional honesty rules preserved in the product and report:

- `distinct_visitor_ids` is not a count of unique people; it includes one-off server-generated IDs and cookie resets.
- `page_view` is not total page views: `page_view`, `discover_view`, and `project_view` are mutually exclusive page classes.
- Null ratios in `/api/analytics/dashboard` remain null with explanatory labels.
- The page-view, notification-lifecycle, email-link, and maker-view/return ratios remain unavailable (null) with explanatory labels.
- No synthetic/local audit activity is used as evidence of production growth.

**Current production funnel values are intentionally not reported here** because this phase did not run an authorized production analytics audit. The last verified aggregate baseline remains the Phase 2 report from 2026-11-29; it should not be presented as current without a new read-only snapshot.

---

## 5. Verification

### 5.1 Functional and regression tests

- New Phase 3 suite: `backend/tests/test_phase3_growth_conversion.py` - 8 passed.
- Focused affected suites (Phase 3, feedback UX, feedback flow, homepage community, project form, Discover freshness, project detail has-responded): 116 passed.
- Full backend suite with `GITHUB_CLIENT_ID=ci-test-client-id` from `backend/`: **1749 passed, 2 skipped, 0 failed** (271.63s). During development the only failure seen was an old Discover subtitle assertion in `test_discover_freshness.py`, updated intentionally and re-run.

**Final full-suite result:** 1749 passed, 2 skipped, 0 failed.

### 5.2 Browser and visual verification

- Local Playwright audit against the seeded local DB at desktop 1280x900 and mobile 375x812, before and after changes.
- After screenshots inspected: landing, Discover, project detail top, feedback form/note, and post-submit success on desktop and mobile.
- Geometry measured on the local app:
  - Desktop: Maker's Question top y=362.6, screenshot context y=521.3, form y=1080.7.
  - Mobile 375x812: Maker's Question top y=444.9 (inside first viewport), screenshot context y=608.5, form y=1040.1.
  - No horizontal overflow (`scrollWidth == innerWidth` at both sizes).
  - Only expected console noise: signed-out `/auth/check` 401 responses.
- Success confirmation text rendered: "Feedback submitted successfully..." with Dismiss, "Discover more projects", and "Help <next project> ->", and no `/badge/` link or `project-badge-link`.
- `backend/tests/test_visual_regression.py`: 54 passed. Homepage baselines at 375, 496, 511, 768, 1024, 1280, 1440 were regenerated intentionally against the empty local baseline state; all auth visual baselines remained unchanged. Regeneration used `GENERATE_VISUAL_BASELINES=1` for homepage only; subsequent run without that flag passed all 54 tests.

### 5.3 Privacy and reliability contracts

- Visitor feedback still accepts guests; no sign-in gate was introduced.
- Written suggestions still render with the existing private-to-maker disclosure; public response fields are unchanged.
- Analytics failure paths were untouched, so analytics failures still cannot block publication or feedback submission.
- Phase 2 notification lifecycle and email preference semantics were untouched.
- Owner view still has no visitor feedback form and no visitor account note; it still links to results.

---

## 6. Limitations and follow-ups

- **No causal lift claim.** These are UX/copy changes validated by tests and local browser checks, not an A/B test or production conversion measurement. Production impact is unmeasured until the existing funnel gaps are addressed and a read-only post-change snapshot is taken.
- **The maker acquisition bottleneck remains.** Phase 2 identified maker activation/repeat use as the primary constraint. This branch only removes friction and improves clarity for the existing promise; it does not solve distribution.
- **Analytics minimum still needed later (not in this phase):** server-side authoritative signup/first-project/results-view events, a visitor-to-user alias, a 7-day maker return cohort, and first/repeat project dimensions. Those require explicit authorization because they change analytics scope.
- **README and older launch preparation doc:** README was corrected. The historical `docs/growth/phase-3-launch-preparation.md` is left as a dated preparation artifact; it is not current product documentation.
- **Screenshots:** audit screenshots were local verification artifacts and were not committed to the repository.
