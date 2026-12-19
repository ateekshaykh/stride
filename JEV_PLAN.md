# Stride: plan for the remaining Jev use cases

Written 19 December 2026, at commit `1b46da9`. It is meant to be read by a new session that knows nothing about the work so far.

**To start a session, paste:** "Read JEV_PLAN.md. Plan item N in detail, check it against the current code, and wait for my go-ahead before building."

Do one item per session. Line numbers drift, so trust the function names.

---

## 1. The project

Stride is a Flask app that audits a web page (speed, Core Web Vitals, SEO, AI-search readiness, accessibility), writes AI recommendations, compares sites, tracks URLs with alerts, tracks whether AI answers name a brand, and answers questions about past analyses.

Two AI services:
- **OpenAI** (`agent.py`, `visibility_ai.py`; default model `gpt-4o-mini`) writes text: recommendations, comparison, Ask AI, visibility answers.
- **Jev** by TypeSafe (`jev.py`) makes judgments: a probability that something is true, or a pick from named options. It writes no text.

## 2. Working rules

- Work on `main`. No branches.
- Commit or push only when asked. **No `Co-Authored-By` trailer** or any attribution line.
- The GitHub repository is **public**. Never commit keys, and check new files before pushing.
- Keys live in `.env`. Never print them.
- Run Python with plain `python` (the miniconda base interpreter).
- Checks: `python -m pytest -q` (about 1,450 tests), `python -m pytest -q -m browser` (about 166), `ruff check .`, `python -m mypy`, `npm run lint`.
- There is no `pytest-xdist`. To save time, start several pytest processes on separate file groups, keeping alphabetical order inside a group: `test_server_settings.py` leaves debug mode on and breaks `test_error_responses.py` if that runs after it.
- A browser test that locks the app (creates a user) after the page fixture has loaded must call `let_the_page_finish_loading(request)` first, or it fails now and then in CI.
- A script that runs the app on a temporary `DATABASE_URL` must call `schema.prepare_database()` first.
- New database columns need an Alembic migration in `migrations/versions/`. The current head is `a1c3e5b7d9f2`.

## 3. How Jev is used now

| Job | Code | Calls |
|---|---|---|
| Does the opening say what the page is about? (scored GEO check) | `content_checks.direct_answer_probability`, `geo_checks._judged_direct_answer` | 1 per page |
| Content quality and page type (advice, unscored) | `content_checks.py` | 1 per page |
| Does your own site answer a buyer question? | `page_answers.py` | 1 to pick pages, 1 per picked page |
| How an AI answer names your brand | `brand_role.py` | 1 per answer that names you |

Client: `jev.py` (`ask`, `noul`, `choice`, `probability`, `picked`, `label`, `is_judgment`). Model pinned to `jev-1.16.0`, supported until at least December 2028. It costs $0.021 per million input tokens until 31 December 2026, then $0.042. Limits are 64k tokens per request and 32k per question. It also has `score` and `box` question types that the client does not wrap yet.

## 4. Lessons learned (apply these to every new item)

1. **Label cases before looking at Jev's answers.** Keep a labels file and a `scripts/calibrate_*.py` next to it, with some cases held out. Leave a case out when a reasonable reader could answer either way.
2. **Thresholds:** yes at 0.7 or more, no at 0.3 or less, otherwise say "unclear" or leave it out.
3. **What else is in the request changes answers.** Several questions over the same text is fine. Different text needs its own request.
4. **Tell Jev what is meant.** It confused same-named companies until given a line saying what the brand does.
5. **Don't rely on telling the chat model to behave.** Instructions were often ignored. Label the data, and let code do labelling and arithmetic (`agent.label_opinions`, `agent._standings`).
6. **Say what is opinion.** A check detail that starts `AI judgment (` is picked up automatically: its recommendations are marked, and Ask AI shows "(AI opinion)".
7. **Never fail or alert on wobble.** New advice goes in an unscored group. A scored check judged by Jev needs the protection that `tracking._direct_answer_really_fell` gives the direct-answer check.
8. **Every new kind of data sent out** needs `templates/privacy.html`, `LEGAL_UPDATED` in `legal.py`, `README.md` and `.env.example`.
9. **Fetching a new address** goes through `url_safety` (see `page_answers._fetch`), with a size limit.
10. **A failed or unconfigured Jev leaves the feature out** and never breaks the run.

## 5. Already built

- Title and meta description quality: done.
- Content quality (concrete details, unbacked claims, audience): done.
- Buyer-question coverage ("does your own site answer?"): done.
- How your brand is named: done.
- Page type: **partly**. It is detected and shown, but changes nothing (item 2 below).
- Also: AI opinion labels, fewer false alerts, and a fixed Compare summary.

---

## 6. Remaining work, in the order I suggest

### Item 1. "Recommended in these answers" may list companies the answer warns against

Small. Improves a list that is already on screen.

- **Today:** `visibility_ai.NAMES_PROMPT` asks OpenAI for names an answer "recommends or presents as options". `visibility._others` stores them in `others_json`, `visibility._run_detail` counts them, and `static/js/visibility.js` shows them under "Recommended in these answers". One real answer put two companies under "Approach with caution".
- **First step:** reproduce it with a "which should I avoid?" question. It has not been confirmed that those names reach the list.
- **Design:** one Jev request per answer, one `choice` question per name over the same answer text: recommended, mentioned, or criticised. Show only recommended under that heading, and the others under their own.
- **Storage:** keep `others_json` readable for old runs, and add a column for the roles.
- **Calibration:** extend `scripts/brand_role_labels.json`. On its real cases Jev was never wrong, and was unsure 3 times in 38.
- **Also seen:** "Matomo" and "Matomo Analytics" were counted as two.
- **Done when:** a warned-against company never appears as recommended on the labelled cases, old runs still display, and the export includes the roles.

### Item 2. Let page type decide which checks apply

Probably the biggest gain. It **changes GEO scores**.

- **Today:** `geo_checks.run_geo_checks` asks every page for an author, dates and freshness, homepages and product pages included. `fixes._structured_data` suggests `Organization`, plus `Article` if the page looks like one.
- **Design:** `performance_analyzer._analyze_directly` already calls `judge_page` before `run_geo_checks`, so pass the page type in. Skip checks that do not fit the type, and suggest `Product`, `LocalBusiness` or `Article` to match.
- **Decide first (ask the user):** leave an inapplicable check out, or show it as "not expected here"? Which checks for which types?
- **Risk:** a page type that flips between runs moves the score. Extend the alert protection in `tracking._geo_score_without_wobble`.
- **Watch:** `tests/test_landing.py` counts the check ids in the source and expects 10 SEO and 10 AI-search.
- **Evidence so far:** page type was never wrong on 49 labelled pages, and was unsure on 5 (`scripts/content_labels.json`).
- **Done when:** an unsure page type gives exactly today's checks, and no alert comes from a type change alone.

### Item 3. Alt text and link text quality

- **Today:** `seo_checks._check_image_alts` only counts whether `alt` exists. Link wording is not checked.
- **Alt text:** ask Jev whether the `alt` describes the image. TypeSafe's documentation says it reads PNG and JPEG images. **This has never been tried here:** check the request format at docs.typesafe.ai and measure token cost first. Cap the images per page, skip decorative ones (`alt=""`), and fetch safely.
- **Link text:** do the obvious part in code ("click here", "read more", bare addresses). Add Jev only if code proves too weak.
- **Placement:** the unscored content group, so no score changes.
- **Disclosure:** images would be sent to TypeSafe.
- **Done when:** calibrated on about 40 labelled image and alt pairs, and a page with no usable images shows nothing.

### Item 4. Blocked pages and soft 404s

- **Today:** `performance_analyzer._blocked_reason` uses the status code, captcha words on a thin page, and empty pages. A "page not found" that returns 200 is audited as a real page.
- **Design:** simple code signals first (title or main heading says not found), then a Jev `choice` over the title and first 1,500 characters: real content, not-found page, bot check or sign-in wall, parked or under construction.
- **Behaviour:** show a warning banner. Do not refuse the analysis on Jev's word alone.
- **Decide first:** should such a run be saved to history?
- **Calibration:** real soft 404s as positives; the pages in `content_labels.json` as negatives.
- **Done when:** none of the ordinary pages is flagged.

### Item 5. Q&A structure

- **Today:** `geo_checks._check_qa_structure` counts `h2` to `h4` headings that end in "?" or start like a question, so "How we work" counts, and nothing checks for an answer.
- **Design:** one request per page: for up to 10 headings with the text under each, ask whether it is a real reader question and whether the text answers it.
- **This is a scored check:** it needs the model name in the detail, the alert protection from lesson 7, and today's code as the fallback without a key.
- **Done when:** calibrated on labelled headings, and scores are unchanged without a key.

### Item 6. External references

- **Today:** `geo_checks._check_citations` passes on any two outside links, social icons included.
- **First, without AI:** ignore social and share links and the site's own other domains. This alone may be enough.
- **Then, if needed:** ask Jev whether each link is a source that supports the sentence around it.
- **Scored check:** same care as item 5.

### Item 7. Check the AI's own answers against the data

- **Today:** `agent.normalize_recommendations` drops made-up evidence ids, and Ask AI labels opinions. Nothing checks that the text follows from the report.
- **First step:** measure how often it goes wrong, over many real runs, before building anything.
- **Design:** numbers checked in code (Jev is weak at them). For the rest, ask Jev whether each recommendation is supported by the checks it cites, sending only those checks. Flag or drop unsupported ones.
- **Cost:** adds time to every answer, so consider recommendations only.

### Item 8. Compare your page with the pages the AI cited

- **Today:** each visibility answer stores its cited pages (`sources_json`), and `page_answers` says whether your page answers.
- **Design:** for questions your page does not answer, fetch one or two cited pages and ask whether they do. Reuse the fetch and check in `page_answers.py`.
- **Care:** these are other people's pages. Report what they cover in a few words and never reproduce their text.

---

## 7. Weak spots in what is already built

- The "Says who it is for" check caught none of the 4 labelled problem pages. Reword it or drop it (`content_checks.CHECKS`).
- "Meta description fits the page" has never been tested on a real mismatch.
- "Does your own site answer?" can miss the right page on sites with very large menus or no sitemap, and cannot read pages built by JavaScript. "Not answered" means not on the page it checked.
- Ask AI's "(AI opinion)" label depends on the chat model citing the check id.
- Every labels file was drafted by an AI assistant. A person has not checked them.

## 8. Not possible with today's data

| Use case | What it would need first |
|---|---|
| Keyword classification and clustering | Keyword or Search Console data |
| Internal linking, cannibalization, content pruning, migration mapping | An audit of a whole site, not one page (`page_answers._sitemap` could be a start) |
| Writing content | Jev does not write. That stays with OpenAI |
