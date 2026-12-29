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
- New database columns need an Alembic migration in `migrations/versions/`. The current head is `c5e7a9b1d3f6`.

## 3. How Jev is used now

| Job | Code | Calls |
|---|---|---|
| Does the opening say what the page is about? (scored GEO check) | `content_checks.direct_answer_probability`, `geo_checks._judged_direct_answer` | 1 per page |
| Content quality and page type (advice, unscored) | `content_checks.py` | 1 per page |
| Does your own site answer a buyer question? | `page_answers.py` | 1 to pick pages, 1 per picked page |
| How an AI answer names your brand | `brand_role.py` | 1 per answer that names you |
| Which other names an answer recommends or advises against | `brand_role.judge_names` | 1 per answer that names others |
| Does alt text describe its image? | `alt_link_checks.py` | 1 per image, up to 6 a page |
| Is this the page asked for? | `page_problem.py` | 1 per page |
| Are question headings answered? (advice) | `qa_checks.py` | 1 per page that has them |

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
- Recommended, advised against or only named, for the other names (item 1): done.
- Page type deciding which checks apply (item 2): done.
- Alt text and link text quality (item 3): done.
- Blocked pages and soft 404s (item 4): done.
- Q&A structure (item 5): done as unscored advice.
- External references (item 6): done in code.
- Also: AI opinion labels, fewer false alerts, and a fixed Compare summary.

---

## 6. Remaining work, in the order I suggest

### Item 1. Built

Warned-against companies were listed as recommended (all 9 on the labelled cases). The lists are now split by `brand_role.judge_names`; check it with `python scripts/calibrate_name_roles.py`. Still open: "Matomo" and "Matomo Analytics" are counted as two, and a simple merge rule could also join different products.

### Item 2. Built

When Jev is at least 70% sure of the page type, a failing or warning check that the type need not pass is left out of the GEO score (`geo_checks.NOT_EXPECTED`), never lowering it. Score alerts and budgets compare only the checks both runs were scored on (`tracking._geo_scores_to_compare`). Check the judged types with `python scripts/calibrate_content.py`. Still open: the page labels were drafted by an AI assistant and no person has checked them.

### Item 3. Built

`alt_link_checks.py`: code flags generic link wording and stand-in alt text; Jev says whether alt text describes its picture, for up to six images that are not links or buttons, one request each. Check it with `python scripts/calibrate_alt.py` (on the held-out pairs no fitting alt was called wrong). Still open: images are a beta at TypeSafe; a video's still picture labelled with the video's title can be warned about; SVGs are not judged; and the labels were drafted by an AI assistant.

### Item 4. Built

`page_problem.py` flags a "page not found" that answers 200, a sign-in form or bot check, and a placeholder: code reads the title and heading, then Jev is asked. Flagged runs are saved and marked (`Website.problem_json`), get no AI recommendations, and a tracked page that turns into one alerts once. Check it with `python scripts/calibrate_page_problem.py`. Still open: a home page served at any address is not caught, and the labels were drafted by an AI assistant.

### Item 5. Built as advice

`qa_checks.py` adds the unscored "Questions are answered" item. The scored "Q&A structure" check still goes by wording alone (it counts FAQ fold-outs and definition lists as well as headings): two tests on new headings each let one sales heading count as an answered question ("Need a VPN solution for your business?", then "Which is the right fit for you?"), so it may not decide a score. Check it with `python scripts/calibrate_qa.py`. Still open: the labels were drafted by an AI assistant.

### Item 6. Built, without AI

`geo_checks.reference_links` counts only links in the page's own content to other sites: no social profiles, share buttons, app stores, menus, footers or the site's own addresses. Homepages and other non-articles are not expected to have references. Alerts and budgets do not compare results across the rule change (`tracking._rule_changed`). The Jev step ("is this link a source?") was not needed for now: what still passes on articles is mostly real sources. Still open: sister brands under another name count as other sites.

### Item 7. Check the AI's own answers against the data

- **Today:** `agent.normalize_recommendations` drops made-up evidence ids, and Ask AI labels opinions. Nothing checks that the text follows from the report.
- **First step:** measure how often it goes wrong, over many real runs, before building anything.
- **Design:** numbers checked in code (Jev is weak at them). For the rest, ask Jev whether each recommendation is supported by the checks it cites, sending only those checks. Flag or drop unsupported ones.
- **Cost:** adds time to every answer, so consider recommendations only.
- **Measured (December 2026):** 335 recommendations from 44 reports. 11 (3.3%) were wrong in ways code checks miss, under the 5% bar for building the Jev check; 7.2% counting the borderline ones.
- **Decision:** the Jev check is not built. The repeated mistakes are fixed in code (`agent.correct_recommendations`).
- **Measured again after the fixes:** 348 recommendations from 44 reports, as shown to the user. 4 (1.1%) wrong, none caught by code checks; 2.0% counting the borderline ones. Those 4 are since fixed in code too, and not measured again. Both sets of labels were drafted by an AI assistant (`scripts/recommendation_labels.json` holds the latest).
- **Measured a third time:** fresh runs, 349 recommendations from 44 reports. 1 (0.3%) wrong; 2.3% counting the borderline ones. Labelled by the same assistant that wrote the fixes.
- **Measured a fourth time:** 346 recommendations from 44 reports. 2 (0.6%) wrong; 1.7% counting the borderline ones. Same assistant labelling.
- **Measured a fifth time:** 356 recommendations from 45 reports. None found wrong; 0.8% borderline. Same assistant labelling.

### Item 8. Compare your page with the pages the AI cited

- **Today:** each visibility answer stores its cited pages (`sources_json`), and `page_answers` says whether your page answers.
- **Design:** for questions your page does not answer, fetch one or two cited pages and ask whether they do. Reuse the fetch and check in `page_answers.py`.
- **Care:** these are other people's pages. Report what they cover in a few words and never reproduce their text.
- **Built (December 2026):** `page_answers.check_cited`, for questions your page's verdict is "no" on. It says whether up to two cited pages answer, and whether they give prices or a side-by-side comparison that your page lacks. On 42 pairs no sure yes or no was wrong; "gives step-by-step instructions" was wrong 4 times in 16 on the held-back pages and was left out. Check it with `python scripts/calibrate_cited_pages.py`. Still open: the labels were drafted by an AI assistant from excerpts of each page.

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
