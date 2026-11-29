# Critique — Phase 3 Launch Preparation

**Date:** 2026-11-29  
**Scope:** Documentation only. No post was published, no account was accessed, no DM or email was sent, no vote or comment was requested, no automation was used, no production setting or notification configuration was changed, no fake user/project/feedback was created, and no money was spent.  
**Source of truth:** [Phase 2 growth report](phase-2-growth-intelligence.md), merged in `main` at `7b8ff95`. This document does not repeat that audit.  
**Production:** https://critique.page  
**Repository:** https://github.com/BistaDinesh03/critique

---

## 1. Approval gate — read this first

Every draft below is **preparation only**. Publishing remains your decision.

Do not publish, log in to your personal accounts, send DMs or emails, comment on your behalf, ask for votes, automate engagement, change notification settings, change production configuration, create fake data, or spend money.

**Important rule constraint:** Hacker News explicitly says not to put generated text in posts or comments — even text merely “spruced up” by an LLM ([guidelines](https://news.ycombinator.com/newsguidelines.html), [dang’s Show HN tips](https://news.ycombinator.com/item?id=22336638)). The drafts in this document were AI-assisted, so **rewrite them by hand in your own words before posting**. Treat them as a structure and checklist, not text to paste verbatim. Reddit generally allows AI-assisted content but requires transparency and forbids presenting it as human-written ([Reddit policy](https://support.reddithelp.com/hc/en-us/articles/41180423371156-Manipulated-Content-and-Misleading-Behavior)); again, rewrite by hand.

---

## 2. Current state used as the experiment baseline

Verified read-only while preparing this document:

| Check | Result |
|---|---|
| Current `main` | `7b8ff95` — merge of the Phase 2 report PR #920 |
| `GET /health` | **200** `{"status":"ok"}` |
| `GET /api/stats` | **18** registered users, **20** projects, **20** questions, **64** responses |
| Phase 2 baseline | **20/20** projects with feedback; **11** distinct owners; median time to first feedback **3.59 h** |
| Product facts | One project + one focused question; two ratings (clarity, would-use) plus optional written note; human feedback only, no AI-generated responses; ratings/counts public, written notes owner-only; browsing public, sign-in required to post or respond; MIT open source |
| Notification state | Remains **off**; no email was sent or setting changed |

The bottleneck being tested is unchanged: **too few real makers activate and repeat**, while reviewer supply is healthy at the current size.

---

## 3. Channel research and recommendation

Sources were fetched on 2026-11-29. Where a primary page was blocked, that is stated explicitly.

### 3.1 Hacker News — Show HN

Primary sources:
- [Show HN rules](https://news.ycombinator.com/showhn.html)
- [HN guidelines](https://news.ycombinator.com/newsguidelines.html)
- [HN FAQ](https://news.ycombinator.com/newsfaq.html)
- [dang’s tips on presenting your work](https://news.ycombinator.com/item?id=22336638) — edited 2026-03-28

| Requirement / expectation | What the source says | What we must do |
|---|---|---|
| Title format | “To post, submit a story whose title begins with ‘Show HN’.” | Start the title with `Show HN:`. |
| What belongs | “Something you’ve made that other people can play with.” Non-trivial, personally worked on, and you are around to discuss it. | Critique qualifies: a working, MIT-licensed tool. |
| What does not belong | “Blog posts, sign-up pages, newsletters, lists… don’t post landing pages or fundraisers.” | Link to the working app, not a marketing page. |
| Tryability | “Please make it easy for users to try your thing out, ideally without barriers such as signups or emails.” | Be honest that browsing is public but sign-in is needed to submit/answer. Do not hide this. |
| Early stage | “The community is comfortable with work that’s at an early stage.” | State the small numbers plainly; do not inflate. |
| No engagement solicitation | “Please don’t ask friends to upvote or comment”; FAQ: “Can I ask people to upvote my submission? No.” | No upvote/comment asks, no friend boosts, no reposts asking for a second chance. |
| Generated text / automation | Guidelines: “Please don’t put generated text in HN posts” and “don’t post generated text or AI-edited text” in comments. dang’s tips: “Write your text by hand. Don’t use an LLM to generate any of it (not even a tiny bit, including to edit or spruce it up).” | Rewrite every draft by hand. Do not paste these drafts verbatim. Do not automate posting. |
| Username | dang’s tips: don’t use your company/project name as your username; something that shows you are a person. | Use a personal HN account, not a brand-named account. |
| Site name in title | Guidelines: if the title includes the name of the site, take it out because the site name is displayed after the link. | Keep the product name out of the HN title; put it in the body. |
| Where the text goes | FAQ: a text submission cannot contain a link. dang’s tips: text normally appears at the top of a Show HN; if it does not, add it as a first comment. | Put `https://critique.page` in the URL field. Use the body text box if offered; otherwise use the first comment. Keep raw links out of the body text. |
| Reposts | FAQ: “Please don’t delete and repost.” | One post only. No second attempt with the same story. |
| Account limitations | No official account-age minimum was found on the Show HN page, guidelines, or FAQ. FAQ notes green usernames indicate new accounts. Third-party claims about a mandatory waiting period are **unverified**. | If your account is new, expect closer scrutiny; be extra careful about no vote/comment asks. |

### 3.2 Reddit — r/SideProject

Primary sources:
- [r/SideProject public sidebar](https://www.reddit.com/r/SideProject/about/sidebar) — fetched successfully 2026-11-29
- [Reddit Rules](https://redditinc.com/policies/reddit-rules)
- [Reddit spam guidance](https://support.reddithelp.com/hc/en-us/articles/28012014962580-How-do-I-keep-spam-out-of-my-community) — updated 2026-10-02
- [Reddit manipulated-content policy](https://support.reddithelp.com/hc/en-us/articles/41180423371156-Manipulated-Content-and-Misleading-Behavior) — updated 2026-10-30

Blocked/unverified:
- `https://www.reddit.com/r/SideProject/about/rules.json` and the rules page returned **403** to this environment. Recent third-party snapshots ([MediaFast, checked Sep 2026](https://www.mediafa.st/marketing-on-rsideproject), [Prowlo, Sep 2026](https://prowlo.com/blog/reddit-self-promotion-rules), [Rankhog, Nov 28 2026](https://rankhog.com/subreddits/sideproject), [Kasspian, Nov 17 2026](https://kasspian.com/rooms/sideproject)) report **no subreddit-specific rules**, but that is not primary confirmation. Verify the live rules page yourself while logged in before posting.

| Requirement / expectation | What the source says | What we must do |
|---|---|---|
| Community purpose | Sidebar: “a subreddit for sharing and receiving constructive feedback on side projects.” | Ask for constructive critique, not just clicks. |
| Title format | Sidebar: “When submitting a link to a project or startup, please use this format: [Project name] - [Short description].” | Use `Critique - <short description>` and disclose that you built it. |
| Self-promotion | Sharing your own side project is the point of the sub. Sitewide: participate authentically, do not spam. | One post, honest builder disclosure, no repeat posts without meaningful updates. |
| Vote manipulation | Sitewide rules and spam policy prohibit manipulation and repeated/unsolicited actions. | No upvote asks, no alt accounts, no DMs, no boosted comments. |
| AI-assisted text | Generally allowed, but must be transparent and must not present itself as human-generated. | Rewrite by hand; if you keep any AI-assisted phrasing, disclose it plainly. |
| Images / flair / account gates | Third-party snapshots say images are disabled, no post flair, and no published karma/age minimum; Reddit rate limits still apply to new/low-karma accounts. **Unverified primary.** | Check the live submit page and rules before posting; keep a text post with a link. |

### 3.3 Recommendation

**Primary channel: Hacker News — one Show HN post.** It puts the working product in front of builders who explicitly use Show HN to try things and give feedback, matches the “one project, one question, real human answers” story, is free, and is a single reversible action. The main tradeoff is the sign-in barrier, which we will disclose rather than hide.

**Fallback: one r/SideProject post.** It is purpose-built for receiving project feedback and cheaper to prepare, but it is noisier, its live rule page could not be read from this environment, and recent snapshots report very high removal rates. Use it only if Show HN is unsuitable or not approved.

**Never run both at once.** One experiment, one channel, one CTA.

### 3.4 Compliance verdict

- **HN:** compliant **only after you rewrite the draft by hand** and follow the checklist in §4E. Pasted AI-authored text, vote/comment solicitation, or a brand-named account would not comply.
- **r/SideProject:** compliant **after live rule verification, builder disclosure, and a hand-written final version**. No published subreddit-specific rule was readable here, so the compliance claim is conditional on your own live check.

---

## 4. Show HN post package

### A. Suggested title

**Primary:** `Show HN: Ask one question about your project, get human answers`

**Alternative:** `Show HN: A small tool for focused feedback on side projects`

Reason: HN guidelines ask you to remove the site name from the title, and both options avoid hype, numbers, and exclamation marks. Put “Critique” in the body instead.

**URL field:** `https://critique.page`

### B. Working draft body — rewrite by hand before posting

> I kept asking people “what do you think?” and getting “looks good.” That was polite, but useless when I was trying to decide what to fix next.
>
> So I built a small tool called Critique. You post something you made and ask one specific question about it. Other builders answer two quick ratings — is it clear, and would they use it — and can leave an optional written note. The question is the point: “Would you understand what this does in 10 seconds?” gets a much more useful answer than “what do you think?”
>
> The feedback comes from people. Critique does not generate responses with AI. The ratings and counts are public; written notes go only to the project owner. Browsing is public, but you sign in with GitHub or a passwordless email link to post a project or answer one.
>
> It is early: 18 registered users, 20 projects, and 64 responses so far. Every project has at least one reply, and the median time to the first reply is about 3.6 hours. Small sample, but real replies from real people. The code is MIT licensed and the repo is in the first comment.
>
> If you have something you are building, try it with one question you actually want answered. I would rather hear what is wrong with it than get polite praise, and I am here all day to answer questions.

Keep raw links out of the body text. If the submission form offers a text box, use this there; otherwise put it in the first comment.

### C. Short first comment, if appropriate

> Repo: https://github.com/BistaDinesh03/critique
>
> If the text did not show up above, that is my fault — I am still learning how HN submissions render. Happy to answer questions about the rubric, the privacy model, or why I kept it to one question.

Do not add a “would love feedback/upvotes” line. The main post already has a clear CTA.

### D. Potential questions and honest responses

| Question | Honest response |
|---|---|
| “Why not just use a survey or Typeform?” | A survey is fine, but the one-question constraint makes answers comparable across projects and forces the maker to decide what they actually want to learn. The public Discover feed also puts your question in front of people who answer other projects. It is not a replacement for user interviews. |
| “How is this different from AI feedback tools?” | There is no AI in the response path. The product does not generate answers; people submit the ratings and optional notes. A human could of course paste AI text into a note, but we do not generate or simulate feedback. |
| “Is feedback anonymous?” | Written notes and ratings are not attributed in the public feed or in the owner’s results/CSV. We store a hashed IP for guest duplicate prevention, not a public identity. Do not read this as a anonymity guarantee against a determined adversary; it is a small, honest product. |
| “Is signup really required? That is a barrier.” | Yes, to post or respond: GitHub or a passwordless email link. Browsing is public. HN asked for low friction, so I am disclosing it rather than pretending otherwise. Removing that friction is a product decision, not a change I am making during this experiment. |
| “How do you stop spam or duplicate feedback?” | Owners cannot respond to their own projects. Signed-in users can respond once per question; guest submissions are de-duplicated by hashed IP in a short window; routes are rate-limited. It is basic protection, not a perfect anti-spam system. |
| “What if feedback is low quality?” | The two fixed ratings plus one focused question reduce vague “looks good” replies, but they cannot guarantee insight. We do not yet measure feedback quality; I am not going to claim we do. |
| “How many users do you have?” | 18 registered users, 20 projects, 64 responses as of today. Every project has at least one response. That is small, and I am here to find out whether more makers actually want this. |
| “Is it free? What is the business model?” | Free and MIT licensed today. No monetization plan to announce. It is a side project maintained by one person. |
| “Can I try it without posting my own project?” | Yes. Browse Discover, open a project, and answer its question. You still sign in to submit your answer. |
| “What would you change next?” | I want to learn whether makers come back to read feedback. Right now I cannot measure that reliably, so this launch is partly a test of whether that loop is worth instrumenting next. |
| “Did AI write this post?” | I used AI while thinking through the draft, then rewrote it in my own words before posting, because HN asks for handwritten text. |

### E. Posting checklist

**Before publishing**
- [ ] Re-read the live [Show HN rules](https://news.ycombinator.com/showhn.html) and [guidelines](https://news.ycombinator.com/newsguidelines.html).
- [ ] **Rewrite the draft by hand.** Do not paste generated or AI-polished text.
- [ ] Use a personal HN account, not a brand-named account.
- [ ] Confirm the title starts with `Show HN:`, excludes the site name, and contains no hype/numbers/exclamation.
- [ ] Put `https://critique.page` in the URL field; keep raw links out of the body text.
- [ ] Confirm the app is usable right now (public browsing, public Discover) without creating fake data.
- [ ] Record the “Before” column of the tracker in §6.
- [ ] Confirm notification settings and production configuration remain untouched.
- [ ] Decide in advance: no upvote/comment asks, no friend boosts, no repost, no cross-post on the same day.

**During the first few hours**
- [ ] Stay present and answer questions directly, including the uncomfortable ones.
- [ ] Do not ask anyone to vote, comment, or share.
- [ ] Do not post the same story elsewhere under a different account.
- [ ] Note objections verbatim in a private note, but record no usernames or personal details.

**Afterwards**
- [ ] Fill the tracker at Day 1, Day 3, and Day 7 using aggregate public data only.
- [ ] Apply the decision framework in §8. Do not treat upvotes as the success metric.

---

## 5. Reddit fallback — r/SideProject version

Do not publish unless Show HN is unsuitable or not approved, and only after checking the live rules page while logged in.

### Title

`Critique - Ask one question about your side project and get human feedback (I built it)`

This follows the sidebar’s `[Project name] - [Short description]` format and discloses authorship in the title.

### Body — rewrite by hand before posting

> I built Critique because “what do you think?” kept getting me “looks good,” which did not help me decide what to fix.
>
> The idea is small: you post a side project and ask one specific question about it — for example, “Would someone understand what this does in 10 seconds?” People answer two quick ratings (is it clear, would you use it) and can add an optional written note. The notes go only to the project owner; the ratings and counts are public.
>
> Feedback is from humans. There is no AI generating responses in the product. Browsing is public; you sign in with GitHub or a passwordless email link to post or answer.
>
> It is very early: 18 registered users, 20 projects, 64 responses, and every project has at least one reply. Median time to first reply is about 3.6 hours, which is a small sample but encouraging.
>
> Link: https://critique.page — repo is MIT licensed: https://github.com/BistaDinesh03/critique
>
> I built it, so take the pitch with the right amount of salt. The thing I actually want feedback on is the question format: what would make the prompt more useful to you, and what would make you not bother answering? If you have a side project, you can also post it with one question you genuinely want answered.

### CTA

“Post one real project with one focused question, or tell me bluntly what would make the feedback prompts more useful.”

### Builder disclosure

“I built it” appears in the title and in the body. Do not post as a neutral user or fake customer.

### Rule compliance checklist

- [ ] Open the live [rules page](https://www.reddit.com/r/SideProject/about/rules) and [sidebar](https://www.reddit.com/r/SideProject/about/sidebar) while logged in; the rules JSON was 403 from this environment.
- [ ] Confirm there is no new karma/account-age minimum, image restriction, flair requirement, or posting limit.
- [ ] Title follows `[Project name] - [Short description]`.
- [ ] Disclose that you built it, in the post itself.
- [ ] Rewrite by hand; if any AI-assisted phrasing remains, disclose it plainly.
- [ ] No upvote/comment asks, no alt accounts, no friend boosts, no DMs.
- [ ] One post only; no repost without a meaningful update.
- [ ] Stay in the thread and reply substantively to every reasonable comment.
- [ ] Keep the tracker baseline before posting; do not change the tracker retroactively.

### Suggested comment responses

| Comment type | Response |
|---|---|
| “Looks cool, good luck.” | Thanks. The useful part for me would be: which of the two ratings feels least useful to you, and why? |
| “Why one question instead of a form?” | Because I kept getting vague “looks good” feedback. One question makes answers comparable and forces me to decide what I actually want to learn. It does not replace talking to users. |
| “This is just another feedback tool.” | Fair. The narrow part is one question per project, human-only responses, and private written notes. If that is not useful, I would like to know which bit feels redundant. |
| “Signup is a barrier.” | Agreed, it is a tradeoff. Browsing is public, but posting and answering need a GitHub or email sign-in. I am disclosing it rather than pretending it is frictionless. |
| “How do you stop fake feedback?” | Owners cannot answer their own projects, signed-in users get one answer per question, guests are de-duplicated by a hashed IP in a short window, and routes are rate-limited. Basic protection, not a perfect system. |
| “Is this AI-generated feedback?” | No. The product does not generate answers. A person could paste AI text into a note, but nothing is synthesized by the app. |
| “Would you use it for real products?” | That is what I am trying to find out. Right now there are 20 projects and every one has a reply, but the sample is small and one owner has several projects, so I would not overclaim. |

---

## 6. Five-minute aggregate tracker

**Rules:** public read-only data only. No usernames, emails, project titles, private feedback text, reviewer identities, tokens, or saved IDs. Record counts and durations only. Any project created after publishing is “in-window”; that is **not** the same as “caused by the post.” There is no control group, so report correlation only.

### Metric definitions

| Metric | How to get it | Privacy |
|---|---|---|
| Registered users | `GET /api/stats` → `total_builders` | Aggregate count |
| New users | `total_builders` at check minus “Before” | Aggregate delta |
| Projects | `GET /api/stats` → `total_projects` | Aggregate count |
| New projects | `total_projects` at check minus “Before” | Aggregate delta |
| Projects receiving feedback | Public `GET /api/projects/?page=1&page_size=50`; count items with `response_count > 0` | Aggregate count |
| Total responses | `GET /api/stats` → `total_responses` | Aggregate count |
| New project owners | Count distinct `owner_id` values among projects created after launch; do not write the IDs down | Count only |
| Returning makers | **Not verifiably measurable** with current analytics. Record `N/A`. A voluntary, consented comment may be logged as an anecdote, never as a rate. | No identity stored |
| Feedback response time | For projects created after launch, median hours from project `created_at` to earliest response `created_at` via public endpoints; compute, do not save IDs | Aggregate duration only |

### Manual table — copy into a private note

| Metric | Before launch (2026-11-29) | Day 1 | Day 3 | Day 7 | Notes |
|---|---:|---:|---:|---:|---|
| Registered users | 18 | | | | Aggregate only |
| New users (delta) | 0 | | | | Since Before |
| Projects | 20 | | | | Aggregate only |
| New projects (delta) | 0 | | | | In-window, not attributed |
| Projects receiving feedback | 20/20 | | | | Cumulative count with `response_count > 0` |
| New projects receiving feedback | 0 | | | | Subset of new projects |
| Total feedback responses | 64 | | | | Aggregate only |
| New responses (delta) | 0 | | | | Since Before |
| New project owners (delta) | 0 | | | | Count distinct owners of new projects |
| Returning makers | N/A | N/A | N/A | N/A | Not measurable; no rate |
| Median time to first feedback, new projects (h) | 3.59 baseline | | | | `N/A` if no new project has feedback |
| Distribution event | — | | | | Channel, date/time, post URL |
| Substantive comments/questions | — | | | | Count only; no usernames |
| Objections heard | — | | | | Themes only, no quotes with identities |

### Five-minute update procedure

1. Open `https://critique.page/api/stats` and fill the four aggregate rows.
2. Open `https://critique.page/api/projects/?page=1&page_size=50`; count projects with feedback and count distinct owners of projects created after launch. Write down only the counts.
3. If a new project has feedback, open its public response timestamps, compute the median first-response duration, and write down only the number.
4. Write the Day 1 / Day 3 / Day 7 value in the table. Do not edit earlier cells.
5. Add one line about what you heard in the thread, as themes rather than named quotes.

---

## 7. Response playbook

Short, human replies. Do not paste these verbatim if they do not sound like you; adapt them.

| Situation | Reply |
|---|---|
| Someone genuinely interested | “Thanks — if you try it, I would be most interested in whether the one question you picked was the right one. That part is still an experiment.” |
| Someone asks how it works | “You post a project and one specific question. Reviewers give two ratings — clarity and would-use — plus an optional written note. Ratings are public, notes go only to you. You can browse without an account; posting and answering need a GitHub or email sign-in.” |
| Someone reports a bug | “Thanks for the concrete report. Can you tell me what browser and what page you were on? Please do not paste any private feedback text here. I will take a look and reply here once I know more.” |
| Someone criticizes the concept | “That is a fair read. I am not trying to replace user interviews; this is a narrow tool for getting comparable answers to one question. If the narrow part is the problem, I would like to hear which part you would cut.” |
| Someone questions feedback quality | “Honest answer: I cannot measure quality yet. The two ratings and one focused question reduce vague replies, but they do not guarantee insight. I am not going to claim otherwise.” |
| Someone asks about privacy | “Ratings and counts are public. Written notes are owner-only and are not exposed to other visitors — the public response payload contains no suggestion text or reviewer identity. We keep a hashed IP for guest duplicate prevention, not a public identity. Small tool, no third-party analytics scripts.” |
| Someone offers a suggestion | “That is useful. Can you say a bit more about what you were trying to do when you hit that? I want to understand the case before deciding whether it belongs in this version.” |
| Someone asks about AI | “No AI generates feedback in the product. People write the notes. I used AI while thinking through the draft but rewrote it by hand before posting because HN asks for that.” |

Never promise a feature, a fix date, or a product change during this experiment. Never ask for a vote, a share, or a testimonial.

---

## 8. Seven-day decision framework

Decision window: Day 0 publish, Day 1 first read, Day 3 interim read, Day 7 decision. Use the tracker in §6. Upvotes are **not** a success metric; substantive engagement and real projects are.

### Thresholds

These are decision thresholds for a product with 18 registered users, not growth forecasts.

| Outcome | Show HN (primary) | r/SideProject (fallback) | What it means |
|---|---|---|---|
| **Success — continue** | ≥5 new real projects within 72h **and** ≥3 of them receive feedback by Day 7, plus ≥3 substantive comments/questions in the thread | ≥3 new projects and ≥5 specific critique comments in 72h (Phase 2 E3) | Makers will act on a concrete CTA. Keep the message; next question is whether they return. |
| **Weak — change** | 1–4 new projects, or projects arrive but comments show confusion about what Critique is, or feedback is mostly praise with no questions | 1–2 new projects, or comments are generic praise only | The channel is reachable but the promise or CTA is not crisp. Rewrite one element and use the fallback channel once, not a repost. |
| **Stop — different channel** | 0 new projects after 7 days **and** no substantive discussion; or the post is removed/flagged for a rule problem | 0 projects after 7 days, or removed by moderators | Stop this channel. Fix compliance first if removal was the cause; do not repost the same content. |
| **No signups, but real discussion** | 0 new projects but several specific objections or questions | Same | Not a wasted run. Treat it as messaging research, not a signup result. Log the top objections and change one thing before trying the other channel. |

### What we learn even with no signups

1. Whether the one-line description makes the product understandable to a technical audience.
2. Whether “human, not AI-generated feedback” is interesting or simply expected now.
3. Whether the sign-in requirement is the objection people raise most often.
4. Whether the one-question rubric sounds useful or gimmicky when described plainly.
5. Whether this audience is wrong for the product, or merely the wrong day/post style.

### Decision rules

- **Continue** only if real projects appear and feedback reaches them. Then keep acquisition paused for a short period and observe whether those makers read their results (consented observation only, never private text).
- **Change** exactly one element: title, first sentence, or CTA. Do not rewrite the whole story and do not repost on the same channel.
- **Stop** after one clean attempt per channel. Do not chase the same audience repeatedly.
- **Never** claim the post caused signups. Record “in-window deltas” and say that attribution is uncertain.
- **Never** use fake projects, friend boosts, or paid promotion to rescue a weak result.

---

## 9. Sources and verification notes

| Source | URL | Note |
|---|---|---|
| Phase 2 report (source of truth) | `docs/growth/phase-2-growth-intelligence.md` | Merged at `7b8ff95` |
| Hacker News Show HN rules | https://news.ycombinator.com/showhn.html | Fetched 2026-11-29 |
| Hacker News guidelines | https://news.ycombinator.com/newsguidelines.html | Fetched 2026-11-29; includes generated-text rule |
| Hacker News FAQ | https://news.ycombinator.com/newsfaq.html | Fetched 2026-11-29; no official account-age minimum found |
| dang’s Show HN presentation tips | https://news.ycombinator.com/item?id=22336638 | Edited 2026-03-28; handwritten-text instruction |
| r/SideProject public sidebar | https://www.reddit.com/r/SideProject/about/sidebar | Fetched 2026-11-29; title format confirmed |
| r/SideProject rules JSON / rules page | https://www.reddit.com/r/SideProject/about/rules.json | **403** from this environment; verify live while logged in |
| Reddit Rules | https://redditinc.com/policies/reddit-rules | Fetched 2026-11-29 |
| Reddit spam guidance | https://support.reddithelp.com/hc/en-us/articles/28012014962580-How-do-I-keep-spam-out-of-my-community | Updated 2026-10-02 |
| Reddit manipulated-content policy | https://support.reddithelp.com/hc/en-us/articles/41180423371156-Manipulated-Content-and-Misleading-Behavior | Updated 2026-10-30; AI transparency rule |
| Third-party r/SideProject snapshots | https://www.mediafa.st/marketing-on-rsideproject , https://prowlo.com/blog/reddit-self-promotion-rules , https://rankhog.com/subreddits/sideproject , https://kasspian.com/rooms/sideproject | Report no subreddit-specific rules; **unverified primary**, check live |

---

## 10. Final pre-publication reminder

Nothing in this document authorizes publication. The exact sequence is: rewrite the draft by hand → re-check the live rules → verify the tracker baseline → publish only if you decide to → answer honestly → measure aggregate deltas at Day 1, Day 3, and Day 7 → decide with §8. No emails, notification changes, DMs, votes, fake data, or product changes are part of this experiment.
