# Stride

Audits a web page for performance, Core Web Vitals, classic SEO and AI-search (GEO/AEO)
readiness, then has an AI write prioritized recommendations. It can also compare sites, track
URLs on a schedule with alerts, and answer questions about past analyses.

## Setup

Developed and tested on Python 3.12.

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium       # the headless browser used to measure Core Web Vitals
# copy .env.example to .env, then add your two API keys (see below)
python app.py                     # http://127.0.0.1:8000
```

| Key in `.env` | Used for | Without it |
|---|---|---|
| `PAGESPEED_API_KEY` | Google PageSpeed Insights score and real-user vitals | those fields show "not configured" |
| `OPENAI_API_KEY` | recommendations, comparison summaries, the Ask AI tab | analysis works, the AI parts are skipped |
| `TYPESAFE_API_KEY` (optional) | TypeSafe's Jev model judges the "Direct-answer content" check, writes the "Content quality" section (with up to six of a page's images, for their alt text), says whether your own site, or else the pages the AI cited, answers your AI visibility questions, how their answers name you and whom they recommend or advise against; page titles and text, and those answers, are sent to TypeSafe | the check counts words instead, and none of the others appears (the link and alt text counts still do) |

Every other setting is optional and documented in [.env.example](.env.example): rate limits,
data retention, the host and port, and whether private-network addresses may be analyzed.

## Using it

Visitors who are not signed in see a landing page at `/` (what the app does, an example report, what to expect, and
buttons to sign in or, when sign-up is on, create an account). It covers the performance, SEO, accessibility and AI-search checks,
comparing sites, performance budgets, competitors, tracking with alerts and digests, and sharing; AI visibility, recommendations
and Ask AI appear only when an `OPENAI_API_KEY` is set, and digests are described as coming by email only when `SMTP_HOST` is set. Signed-in people get the analyzer at the same address,
and so does the local single-user mode with no accounts. Shared report links (`/r/<id>`) are unaffected.

The landing page is self-contained, which the app's strict Content-Security-Policy requires: fonts, styles and the one script come from
`/static`, nothing from other sites. Its animated report is a replica of the analyzer filled with sample data, and below the features sits a screenshot of the real app (also sample data, labelled as such; `static/img/product-screenshot.png`). Run `python scripts/capture_landing_screenshot.py` to retake it after the analyzer's look changes (it was retaken on 15 December 2026, with the accessibility ring and a detected technology in its sample). The page says so; the check counts
it states (20, ten of them SEO and ten AI-search) and the check names it shows are tested against the code, so they cannot drift. It follows
the system's reduced-motion setting, and reads in full with scripts off.

- **Recommendations** are ranked quick wins first: each carries an impact (high/medium/low) and an effort, shown as tags with a
  Quick win mark, and a "Based on" line naming the failed checks or measurements it rests on. The model's evidence is checked
  against the real analysis (an id it made up, or a check that passed, is dropped) and the list is ordered by impact divided by
  effort, so a high-impact one-line fix comes before a high-impact rebuild. Reports from before this have no tags.
- **AI crawler access** checks 27 crawlers in three tiers: AI *search* bots (OAI-SearchBot, Claude-SearchBot, PerplexityBot,
  Googlebot, Bingbot, ...), *user-triggered* fetchers (ChatGPT-User, Claude-User, ...) and *training* bots (GPTBot, ClaudeBot,
  CCBot, Google-Extended, ...). Blocking search or user bots lowers the score, because it keeps the site out of AI answers. Blocking
  only training bots does not: it is a policy choice, so the check names those bots but leaves them unscored.
- **Accessibility audit.** While the page is open in the headless browser for Core Web Vitals, the open-source
  [axe-core](https://github.com/dequelabs/axe-core) engine (the same one this project's own tests use, installed with
  `axe-playwright-python`) checks it. Each rule that applied is a check: critical and serious problems are failures, moderate and
  minor ones warnings, each with how many elements break it, an example selector and a link on how to fix it. The score is the
  passing rules' points as a share of all points (a passed rule is worth 3; a failed one costs its impact: critical 10, serious 7,
  moderate 3, minor 1), and a rule counts once however many elements break it. It appears as a fourth ring and its own section,
  is stored with the analysis, is part of score-drop alerts, the digest and the data export, and can be cited by the AI
  recommendations. It is deliberately **not** part of the overall number at the top, which still averages SEO, GEO and PageSpeed.
  **Limits:** automated tests find only part of the real problems (they cannot judge, for example, whether alternative text is
  meaningful or whether a page works well with a keyboard and a screen reader), so a high score is not proof of accessibility; the
  page says so. A page the browser cannot audit has no accessibility score rather than a made-up one. Reports and tracked history
  from before this have none. Only the page's initial state is audited: nothing behind a click, a log-in or another URL.
- **llms.txt is scored lightly.** Every GEO check counts the same except `llms.txt`, which counts a quarter as much (see
  `CHECK_WEIGHTS` in `geo_checks.py`). A missing file is still a warning, but it costs about 1 point of the GEO score instead of
  5: studies of hundreds of thousands of sites found no measurable effect on AI citations, and Google does not use the file.
  Scores from before this change were worked out with equal weights, so a site without the file may see its GEO score rise by
  about 4 on its next run.
- **External references** passes when the page's own content links to at least two other sites' pages. Social profiles,
  share buttons, app stores, links in the menus, header, footer and sidebar, and the site's own other addresses
  (subdomains, the same name under another ending) do not count; a particular video, post or repository does. A sister
  brand under a different name cannot be told apart from another site. With a TypeSafe key, a homepage, product, service,
  list or local business page is not expected to have references. It used to count any outside link, so many pages that
  passed now warn; the first run under the new rule raises no alert for it.
- **Analyze:** a URL gives scores, Core Web Vitals, SEO and GEO checks, slow resources and
  recommendations. A full run takes one to two minutes.
- **Content quality:** advice that changes no score. With a `TYPESAFE_API_KEY`, each report says what code cannot measure: whether the
  title names what the page is about, whether the meta description matches it and gives a reason to click, whether the text
  is concrete, whether boasts ("the best", "guaranteed") are backed up, whether it says who it is for, and what kind of page
  it looks like. It is advice: each item passes or warns, a question the model is unsure about is left out, these items
  change no score, and tracked URLs never alert on them. AI recommendations and Ask AI can use it; a recommendation resting only on
  such judgments is titled "AI opinion:", and Ask AI's points are marked "(AI opinion)" from the checks they cite. It reads the HTML as the server
  sends it, so a page built by JavaScript may have too little text to judge. The questions are in `content_checks.py`;
  after rewording one, run `python scripts/calibrate_content.py` against the hand-labelled pages in
  `scripts/content_labels.json`.
- **Not the page you meant:** a "page not found" that answers 200, a sign-in form or bot check, and a parked or
  unfinished site are flagged with a warning on the report, on Compare and competitor rows, and in the history. Code reads
  the plain case from the title or main heading; with a `TYPESAFE_API_KEY`, Jev is asked about the rest (one call a page),
  and flags only when at least 70% sure. The scores are kept and shown, but no AI recommendations are written. A tracked
  URL that was fine and now shows one of these (at least 90% sure, or by code) sends one alert saying so instead of score
  alerts, and when it comes back it is compared with the last run of the real page. A site that shows its home page at any
  address looks like real content and is not caught. The code is in `page_problem.py`; after changing it, run
  `python scripts/calibrate_page_problem.py`.
- **Are your question headings answered?** also in "Content quality", with a `TYPESAFE_API_KEY`: for up to 10 headings
  shaped like questions, and FAQ fold-outs and definition lists, Jev says whether each is a question a reader would ask
  and whether the text under it answers it (one call a page). It changes no score: the scored "Q&A structure" check still only counts questions by their wording, in headings, FAQ
  fold-outs and definition lists, so the two can disagree. It was tried as that check and failed the test set for it,
  because a sales heading such as "Which is the right fit for you?" sometimes passes for an answered question. The code
  is in `qa_checks.py`; after changing it, run `python scripts/calibrate_qa.py`. Competitor crawls do not ask.
- **Link wording and alt text:** also in "Content quality", with or without a key, code flags links whose words say
  nothing about where they lead ("learn more", a bare address) and alt text that is a file name, a long number or a word
  like "image". With a key, Jev also says whether alt text describes its picture, for up to six images of a page (one call
  each); the check warns only when it is sure one does not. A page with no image it can be sent shows nothing: SVGs, icons
  under 100 px, empty `alt=""` and images inside a link or button (whose alt rightly says where it leads) are skipped, and
  others are converted, and enlarged or shrunk, to a JPEG first. A video's still picture labelled with the video's title
  can still be warned about. Images
  are a beta at TypeSafe; if their format changes, this one check disappears. Competitor crawls send no images. The code
  is in `alt_link_checks.py`; after changing it, run `python scripts/calibrate_alt.py`.
- **Checks that fit the page type:** when Jev is at least 70% sure what kind of page it is, the GEO checks stop expecting
  what that kind need not have. A missing author, publish date, update date or external reference is left out for a homepage, product,
  service, list or local business page, and a missing author for documentation; articles, and pages it is unsure about,
  are checked for everything, as is every page without a key. One that passes still counts, and nothing is left out if
  that would lower the score (possible only for a page scoring under 50). The report says what was left out. Because the
  kind is a judgment and can differ from one run to the next, score alerts and budgets for AI search compare only the
  checks both runs were scored on. The table is `NOT_EXPECTED` in `geo_checks.py`.
- **AI-judged score checks and alerts:** the same page asked twice can move the direct-answer check by a few points, enough
  to cross its pass mark. A tracked URL alerts on it only when the probability falls by 20 points or more between two runs
  judged by the same model version.
- **Copy-ready fixes:** a check that fails or warns can come with the actual fix to paste in, shown collapsed under it with a
  Copy button: the `<title>`, meta description, canonical and viewport tags, a `robots.txt` (or just the lines that let the
  blocked AI crawlers in), a starter `sitemap.xml` and `llms.txt`, and JSON-LD (an `Organization`, plus an `Article` when
  the page is one; with a TypeSafe key, a `Product` for a product page and a `LocalBusiness` for a local business). They are built by plain code from the page's own title, headings, description and links, with no AI and
  no extra cost, and everything from the page is escaped for where it will be pasted. They are starting points: read them
  before you publish. They are stored with the report like the rest of the result (`fixes.py`).
- **Compare:** two to four sites side by side, with an AI summary. Sites are analyzed two at a time
  (`COMPARE_PARALLELISM`; three sites took about 45 s instead of 71 s in one test). Browsers running
  side by side compete for CPU, which can nudge lab timings such as LCP, so set it to 1 if you want the
  steadiest numbers or are on a small machine. In the Docker image, a four-site Compare peaked around 0.55 GiB, and two Compares at once
  (four Chromiums, the worst case) around 0.8 GiB, so the default of 2 suits a container of about 1 GiB or more; use 1 below that.
- **Dashboard:** track URLs daily or weekly (with an optional webhook alert when a score drops or a
  check regresses). The overview at the top lists every URL you have analyzed; pick one to see each score and what moved since
  the run before, charts of Largest Contentful Paint, load time, page weight and requests against your budget (or Google's
  "good" LCP), and every past run. It also shows the newest run's weight by type (images,
  scripts, fonts, ...) and a waterfall of its requests, as does each report; these come from the headless browser, so they
  count what scripts load too and differ from the request count above them. A URL analyzed only once shows its figures against
  those targets, with a button to run it again. Paste a Slack or Discord incoming-webhook
  address and the alert arrives as a readable message there (the issues and the three scores); any other
  address gets the signed JSON described below. When a score drops, the alert also says why: which SEO or AI-search checks got
  worse, or which measurements (LCP, load time, weight, ...) got 20% or more worse behind a PageSpeed drop. It says so plainly when
  nothing changed that explains it. Generic webhooks get these as a `why` list beside `issues`. Only the exact hosts `hooks.slack.com` and `discord.com`
  (plus `discordapp.com` and Slack's government host) are treated that way, and Discord messages cannot ping anyone.
- **Competitors:** under a tracked URL, **Compare with competitors** adds up to `MAX_COMPETITORS_PER_URL` (3, 0 turns it
  off) other sites to track beside it. Each is crawled right after the URL, on the same schedule (so **Run now** refreshes them
  too), and kept as a light snapshot: the three scores and the status of each check. A competitor is never an analysis of
  yours, so it does not show in your history, search or Ask AI, and no AI recommendations are written for it (a crawl costs
  time and, if PageSpeed is on, a PageSpeed call under its shared cap, but no OpenAI spend). The panel shows your scores beside
  theirs in words ("72 (12 ahead)"), the checks they pass where you do not, and why a site could not be analyzed. The digest
  adds a line per competitor. Snapshots are pruned after `WEBSITE_RETENTION_DAYS`, and untracking the URL or deleting the account
  removes them (with backups' copies); they are in the data export.
- **Digest:** an optional summary of the URLs you track, by email and/or to a Slack or Discord channel, every day or week (off
  until you turn it on, on the Account page). Each URL shows its three scores with the change since about one period ago, how
  many checks fail, the reason when a score dropped, and any URL that could not be analyzed. Nothing is sent if you track nothing.
  Switching it on starts the clock, so the first one arrives a full period later; **Send me one now** tests it (3 an hour). It
  needs `SMTP_HOST` for email (the option is hidden without it) and sends plain text. Set `PUBLIC_URL` to give the email footer a
  link to the Account page. With several app processes only one sends each digest. It is part of the account's data: it is in the
  export and removed, with backups' copies, when the account is deleted.
- **When the AI cannot answer.** If OpenAI refuses or fails a request (no credits left, a rate limit, a bad key, an outage, an
  unreadable reply), the recommendations, the comparison text and Ask AI say so ("The AI service is unavailable right now ...
  The scores and checks above are not affected") instead of showing an empty list that looks like "all clear". The report records
  why: *unavailable*, *not configured* (no key) or *spending cap reached*, and a report made while the service was unavailable is
  not reused for the next ten minutes, so the next analysis tries again. A report that was asked and answered with nothing to
  fix says "the AI found nothing that needs fixing"; reports from before this keep the old either-or wording. Users are only told
  the service is unavailable. The real cause (the error class, HTTP status and OpenAI's error code, such as `insufficient_quota`)
  goes to the server log, never the message itself, which can carry parts of a key. Ask AI no longer shows raw error text.
- **Technology-aware advice.** Each analysis notes what the page appears to be built with (a CMS such as WordPress, a shop
  platform, a site builder, a JavaScript framework such as Next.js, the hosting or CDN, the web server and language), read from the
  generator tag, file paths in the page source and the response headers (`tech_detect.py`: a short list of well-known technologies
  with one or two strong clues each, written for this project, with versions never reported). It is shown under the stats ("Appears
  to be built with: ... Detected from public clues, so it can be wrong") and used two ways. The AI recommendations are told the
  technology and asked to give each fix in its terms (a setting or kind of plugin in WordPress, a built-in feature in Next.js)
  without naming a plugin, setting or version they are not sure exists, and never to suggest switching. And the copy-ready tags
  for the page's `<head>` say where they go on WordPress, Shopify, Wix, Squarespace, Webflow or Next.js (an SEO plugin, the theme
  file, the page's SEO settings, the Metadata API), which works without an OpenAI key. A clue can be missing or misleading (a CDN
  can hide the server), so a technology with no clear signal is simply not listed. Reports from before this have none.
- **Performance budgets:** under a tracked URL, **Performance budget** takes limits on what the analyzer already measures: at most
  so many ms of LCP or INP, a CLS, a load time or time to first byte, a page weight in KB or a request count, or at least so
  good a PageSpeed, SEO, AI-search or accessibility score. Leave a box empty for no limit; **Use Google's "good" limits** fills
  LCP 2500 ms, CLS 0.1 and INP 200 ms. Each scheduled or **Run now** crawl is checked, and the webhook (Slack and Discord included)
  gets a line such as "Over budget: Largest Contentful Paint is 3400 ms (at most 2500 ms)" **when a limit is newly broken**,
  meaning the run before was within it. It does not repeat while the limit stays broken, and it says nothing when it recovers.
  A number the run could not measure (no INP, say) is neither within nor over. The panel shows each limit as Over, Under, Within
  or Not measured, the digest lists what the latest run is outside of, and the limits are in the data export. Limits are checked
  against the saved crawl, so a plain **Analyze** does not alert.
- **AI visibility:** on the Dashboard, track whether an AI assistant names your brand when a buyer asks about what you
  offer. You give a name, website, any other names and up to `VISIBILITY_QUESTIONS` (5) questions; **Suggest questions**
  drafts them from your page for you to check and change. Each is asked of an OpenAI model with web search, exactly as written,
  weekly for enabled brands or on **Run now** (3 an hour). The rules that keep the number honest: a question that mentions your
  brand, an alias or your domain is refused; "named" is whole-word text matching on the answer's words (its inline citation links do not count), not the model's opinion; every answer is
  kept with the question and the pages it cited; a question that got no answer is shown with the reason and left out of the
  score, which is always "named in N of M answers"; and a run with no answers has no score. It also lists who else the answers
  name (a name must really appear in the answer) and which sites were cited when you were not named. **Cost:** each run
  is one searched answer per question plus one call that picks out the other names, all counted against
  `OPENAI_CALLS_PER_DAY`/`_MONTH`; a searched answer costs noticeably more than a plain one. `VISIBILITY_MODEL` must support
  web search; `VISIBILITY_MAX_BRANDS` (3 per account, 0 turns it off). One run is a snapshot, and AI answers vary from one
  asking to the next, so read the trend rather than a single result. It covers OpenAI only.
- **How you are named:** with the same key, each answer that names your brand is marked "recommended", "only
  mentioned", "advised against", "may be another company" or "unclear", with a count of each. "Named in N of M" is plain
  text matching and does not change: an answer about another company with your name still counts there, and is flagged.
  Jev is told what your home page says you do, which is how it tells the two apart. It reads one answer at a time, and the
  next run's answer may treat you differently. The code is in `brand_role.py`; after changing it, run
  `python scripts/calibrate_brand_roles.py` against the hand-labelled cases in `scripts/brand_role_labels.json`.
- **Who is recommended, and who is not:** with the same key, the other names are split into "Recommended in these
  answers", "Advised against in these answers" and "Also named in these answers" (only mentioned, unclear, or not
  judged), with a count of the answers for each. One name can be in two lists when answers disagree. Without a key, and
  for runs from before this, every name is under "Also named". Jev is asked once per answer, about all its names; after
  changing that, run `python scripts/calibrate_name_roles.py`.
- **Does your own site answer?** With a `TYPESAFE_API_KEY`, each visibility run also picks one likely page of your site
  for every question, from your home page links and sitemap, and asks Jev whether that page's text answers it. Each
  question shows "answered", "not answered on" that page, "unclear", or that the page has too little text in its HTML to
  judge, with a link to the page. It can be wrong in one direction more than the other: it looks at one page, so an
  answer elsewhere on the site, or on a page that neither the home page nor the sitemap lists, is missed. It reads the
  HTML as the server sends it, and changes no score. The code is in `page_answers.py`; after changing it, run
  `python scripts/calibrate_page_answers.py` against the hand-labelled sites in `scripts/page_answer_labels.json`.
- **What the cited pages do:** where your page does not answer a question, the run also reads up to two of the pages the
  answer cited (not your own, one a site, only where their `robots.txt` allows) and asks Jev whether each answers it, and
  whether it gives prices or compares options side by side. It says when your page lacks what a cited page gives. Only the
  address and the judgments are kept, never their text. A long page read only in part is "unclear" rather than "no". It
  cannot say why the AI cited a page. After changing it, run `python scripts/calibrate_cited_pages.py` against
  `scripts/cited_page_labels.json`.
- **Ask AI:** questions answered from your stored analyses.

### Sites that block scanners

Some sites (large publishers, shops, ticketing and travel sites) put bot protection in front of
their pages and refuse automated requests. The analyzer detects that, then falls back to what
Google PageSpeed Insights can see, which often means partial results (and sometimes only
real-user Core Web Vitals). Those partial results are shown but not saved to history. If you host
this on a cloud server instead of a home connection, expect more sites to block it.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The default run is offline and takes about 20 seconds. See [tests/README.md](tests/README.md), which also
covers measuring coverage (`pytest --cov`) and how CI reports one combined number.

### Lint

```bash
ruff check .          # Python: unused imports and names, likely bugs, import order, security checks
mypy                  # types, for the modules listed in mypy.ini
npm ci && npm run lint    # JavaScript (ESLint); needs Node, used for development only
```

CI runs both on every push. The app itself has no JavaScript build step and no `node_modules` at runtime.
Type checking (mypy) covers only the modules listed in `mypy.ini` (`url_safety.py`, `rate_limit.py`, `agent.py`), which are
fully annotated; the rest of the code is not, so checking it would mostly report noise. Annotate a module, then add it to
`files` in `mypy.ini` and to the `[mypy-...]` section below it, which turns on the strict rules for it.

## Backups and restarts

- **Backups.** Everything lives in one SQLite file: accounts (with password hashes), every analysis and report,
  and the key that signs sign-in sessions. Copying that file while the app runs can capture it half-written, so
  use `python manage.py backup`: it takes a consistent snapshot with SQLite's online backup while the app keeps
  working, checks it, and only then gives it its final name. `--to DIR` chooses where, `--keep N` removes older
  ones. Set `BACKUP_DIR` and the app does this itself about once a day and keeps the newest `BACKUP_KEEP` (7);
  the Docker image does, into `/data/backups`. That protects against a bad deploy or a damaged file, but it is
  the same disk: copy the folder somewhere else as well. Backups are secrets (password hashes, session key), so
  they are created readable by their owner only.
- **Restoring.** Stop the app, then `python manage.py restore FILE`. It checks the file, keeps the database it
  replaces next to it as `<name>.before-restore-<time>` (so a restore can be undone), removes the old `-wal` and
  `-shm` files, and asks you to type `restore` first (`--yes` skips that). Start the app again; it upgrades an
  older backup by itself. Only SQLite is covered; for Postgres use `pg_dump`.
  Deleted accounts do not come back, and do not linger in backups: deleting an account also removes it from the backups in
  `BACKUP_DIR` and from the `.before-restore-*` copies beside the database (the files are compacted, so the pages are gone;
  one that cannot be opened is named in the log as still holding the data). Backups kept anywhere else, such as copies
  you moved off the machine, are not touched. Each deletion is also noted (a hash of the address and the time, nothing
  else) in `<database>.erasures` beside the database, and a restore removes those accounts again. Keep that file when you
  move the database, or set `ERASURE_LOG` to put it elsewhere. On Postgres there is no file to put it beside, so set
  `ERASURE_LOG` there, and after a `pg_restore` run `python manage.py apply-erasures`. If the log cannot be written, the
  app logs an error and the deletion still goes ahead.
- **Jobs and restarts.** If the server restarts while an analysis runs, the work is lost, but the report no
  longer says "running" for ever. When the server is stopped (a deploy, `docker stop`) it marks the jobs it was
  running as interrupted at once, and a check every five minutes (and at startup) fails any job that has shown
  no sign of life for `JOB_STALL_MINUTES` (15; `JOB_QUEUE_MINUTES`, 30, for one never picked up). People see
  "This analysis was interrupted ... Please run it again" instead of a spinner. A job that was only slow still
  wins if it finishes after being marked.

## Keeping an eye on it

- **Nightly checks:** `.github/workflows/nightly.yml` runs the live tests (`pytest -m live`: real pages, a real
  Chromium, the whole job pipeline) and scans the dependencies for known vulnerabilities (`pip-audit`,
  `npm audit`). If either fails it opens a GitHub issue titled "Nightly check failed". You can start it by hand
  from the Actions tab. The ordinary tests use fakes, so only this run notices when Chromium, Playwright or a
  library update changes how real pages behave.
- **Dependency updates:** Dependabot opens one pull request a week per ecosystem (Python, npm, GitHub Actions,
  the Docker base image); CI checks each one. Playwright is the exception: it is pinned together with the
  Dockerfile's base image, so bump both by hand (a test fails if they differ).
- **Error monitoring:** set `SENTRY_DSN` (Sentry, or a compatible service such as GlitchTip) and unexpected errors,
  failed analysis jobs and failed scheduled crawls are reported. It sends only the error, the stack trace, the
  route and the account's number: no cookies, headers, request bodies, query strings, IP or email addresses, and
  no values of local variables. With no DSN nothing is sent. `SENTRY_ENVIRONMENT`, `APP_VERSION` and
  `SENTRY_TRACES_SAMPLE_RATE` (default 0, no performance traces) are optional. A self-hosted server on a private
  address works: the app normally refuses to connect to private addresses, but makes an exception for exactly the
  host and port in your own `SENTRY_DSN`. Run `python manage.py sentry-test` to send one test event and see the
  SDK's log of whether the server accepted it.
- **Browser protections:** every response carries a strict `Content-Security-Policy` (scripts only from this
  site and none inline, no framing, no sending data to other sites), `X-Content-Type-Options`,
  `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy` and, over https (or with `COOKIE_SECURE=1`), HSTS.
  Pages and API answers are marked `no-store`. Every browser test runs with the policy enforced and fails on a
  violation, so a change that needs something the policy forbids cannot slip in unnoticed.
- **Uptime:** `GET /healthz` returns 200 only while the database answers (503 otherwise) and needs no login. The
  Docker image uses it for its health check, and an uptime monitor can poll it.
- **Spend caps:** `ANALYZE_LIMIT_PER_HOUR` and friends stop one account or address from running up a bill, but
  put no ceiling on total OpenAI/PageSpeed spend. Set `OPENAI_CALLS_PER_DAY`/`_MONTH` and
  `PAGESPEED_CALLS_PER_DAY`/`_MONTH` (see [.env.example](.env.example)) for a shared budget across everyone;
  unset (the default), spend is uncapped beyond the per-client limits. Once reached, recommendations,
  comparisons, chat answers and PageSpeed scores are left out until the window rolls over — the same as if
  no API key were configured, not an error.

## Running it somewhere other than your own computer

The built-in server is Flask's development server and is meant for local use. Before exposing the
app:

- Run it under a production WSGI server (for example `waitress` or `gunicorn`) behind a reverse
  proxy, and set `TRUSTED_PROXY_COUNT` to the number of proxies so rate limits use the real client
  address.
- Set `ALLOWED_HOSTS` to the hostname(s) the app is served under (comma-separated). Requests with any
  other `Host` header are refused, which blocks DNS-rebinding attacks; `localhost` is always allowed.
- Create accounts (see [Accounts](#accounts)). With no accounts and `REQUIRE_LOGIN` unset the app is
  open to anyone who can reach it, who could then spend your API quota and read every report.
  Set `REQUIRE_LOGIN=1` (the Docker image does) so it stays closed until an account exists, and
  `COOKIE_SECURE=1` when you serve over https. Set `APP_SECRET_KEY` if you want to control the
  key that signs sessions; otherwise a random one is generated and kept in the database.
- Leave `ALLOW_PRIVATE_URLS` unset. By default the server refuses to fetch localhost,
  private-network and cloud-metadata addresses, including through redirects and page resources.
- Keep debug mode off. It is on by default only when the server listens on localhost.
- Rate limits, login throttling, jobs and the crawl schedule all live in the database, so several
  processes can share one (see [Running more than one process](#running-more-than-one-process)).

## Accounts

Each person has their own account, and each account sees only its own analyses, history, tracked
URLs, Compare runs and Ask AI answers. Rate limits are per account. By default there is no public sign-up
(see [Open sign-up](#open-sign-up) to turn it on); you create accounts from the command line:

```bash
python manage.py create-user alice@example.com   # asks for a password (at least 10 characters)
python manage.py set-password alice@example.com  # signs that account out everywhere
python manage.py delete-user alice@example.com   # also deletes everything it owns
python manage.py list-users
```

In Docker: `docker exec -it <container> python manage.py create-user alice@example.com`.

- While no account exists the app is open and single-user (handy on localhost). Creating the
  **first** account makes it the owner of everything saved up to then, and from that moment every
  page needs a login. Later accounts start empty.
- People can change their own password from the **Account** page (their email in the header).
  Changing it signs their other devices out.
- The **Security** page (linked from Account) lists every device that is signed in, with the browser, when it signed in and when it was
  last active, and ends any of them or all the others at once. Each browser is its own session, kept in the database, so ending
  one takes effect on its next request; signing out, changing the password or `manage.py set-password` ends sessions too, and a
  session idle for `SESSION_DAYS` (30) expires. (The first start after upgrading to this version signs everyone out once, since
  the old single-token cookies no longer exist.) The device list stores the browser's User-Agent text, not the IP address.
- **Two-factor sign-in** (optional, per account) asks for a code from an authenticator app (Google Authenticator, Authy, 1Password, Aegis
  and so on) after the password. Turn it on from the Security page: confirm the password, add the key to the app (there is a link
  that opens on a phone, or type the key; there is no QR code, to avoid another dependency), and enter a code. Eight one-time
  recovery codes are shown once and kept only as hashes. Turning it on signs out every other device. A code works once (a watched
  code cannot be replayed), wrong codes are throttled like passwords, and the password step alone signs nobody in. A password-reset
  link does **not** sign the person in when two-factor is on (otherwise whoever controls the inbox would skip it), and deleting
  the account, turning two-factor off and replacing the recovery codes all ask for a code as well as the password. Someone who
  loses both the phone and the codes can be let back in by an administrator: `python manage.py disable-2fa EMAIL`.
  The authenticator secret is stored as plain text in the database (it has to be readable to check codes), so database backups
  deserve the same care as the password hashes in them.
- The same page lets people **download their data** (`/account/export`: a JSON file with their analyses, checks,
  recommendations, tracked URLs and reports, but never the password hash or session token; limited to 5 a hour) and
  **delete their account**. Deleting asks for the password and a tick box, removes the account and everything it owns
  at once (shared report links stop working, rate-limit counters are cleared) and signs the person out. It is refused
  for the only account unless `REQUIRE_LOGIN=1` or `OPEN_SIGNUP=1` is set, since deleting it would otherwise turn the
  app back into the open single-user one. An analysis that was still running when its account was deleted is thrown
  away rather than saved, and the daily clean-up removes anything that slipped through. Backups it knows of are
  scrubbed too; only copies kept where it cannot reach them still hold the data. When `SMTP_HOST` is set, an email to the account's address says it was deleted, so
  someone who did not do it themselves finds out; without it nothing is sent.
- A shared report link (`/r/<id>`) still opens read-only for anyone who has it, signed in or not.
- Wrong passwords are limited to 10 per account and 30 per address every 15 minutes
  (`LOGIN_ATTEMPTS_PER_15_MIN`). Passwords are stored hashed, never in plain text.
- "Forgot your password?" on the login page
  sends a one-time reset link, but only if `SMTP_HOST` (and the other `SMTP_*` settings in
  [.env.example](.env.example)) is configured; without it, that page says to ask an administrator,
  who can always run `set-password` regardless. A reset link works once, for `PASSWORD_RESET_MINUTES`
  (60), and requesting a new one retires any still-unused older one.
  Tracked URLs used to be unique across the whole app; an existing database is migrated
  automatically so different accounts can track the same site.

### Open sign-up

Set `OPEN_SIGNUP=1` and anyone who reaches the site can register at `/signup` with an email and a password. It is
**off by default**, so upgrading never opens an existing install to the world. Before turning it on:

- **Email is required.** The address is confirmed by a link, so `SMTP_HOST` (and the other `SMTP_*` settings) must be
  set; without it the sign-up page says it is unavailable and nothing is created. No account exists until the link is
  opened: the password chosen at sign-up is held (hashed) with the pending request, the link works once for
  `SIGNUP_CONFIRM_HOURS` (24), and a newer sign-up for the same address retires the older link. Opening the link
  shows a button, so a mail scanner that fetches links cannot create the account. Unconfirmed requests are deleted
  a day after they expire.
- **Legal pages.** `/privacy` and `/terms` are public and linked from the landing page, the sign-in page and the sign-up
  form, which needs a tick box agreeing to both. The texts are written from what the app does and fill in the retention
  periods and which outside services are in use (OpenAI, PageSpeed, error monitoring, email) from the live configuration.
  Set `LEGAL_OPERATOR_NAME` and `LEGAL_CONTACT_EMAIL` so they say who runs the site (the app warns at start-up if
  sign-up is on and they are missing). They are a plain-language starting point, not legal advice: have them reviewed for
  your country and use, and change `LEGAL_UPDATED` in `legal.py` whenever the wording changes.
- **Accounts are free to make, so per-account limits are not enough.** Each account has its own hourly limits
  (`ANALYZE_LIMIT_PER_HOUR` and friends), but a person can register many accounts. Set the shared caps
  `OPENAI_CALLS_PER_DAY`/`_MONTH` and `PAGESPEED_CALLS_PER_DAY`/`_MONTH` so total spend has a ceiling however many
  accounts exist; the app warns at start-up when sign-up is on and they are unset.
- **Sign-up itself is limited** to `SIGNUP_LIMIT_PER_HOUR` (5) per client address and 3 per email address per hour.
  Behind a reverse proxy set `TRUSTED_PROXY_COUNT`, or every visitor shares the proxy's address and one budget.
- **Throwaway addresses are refused.** Sign-up rejects addresses at well-known temporary-mail services (a built-in list in
  `disposable.py`, subdomains included). The list cannot be complete: add domains you see abusing the site to
  `DISPOSABLE_DOMAINS_EXTRA`, and let a wrongly refused one through with `ALLOWED_EMAIL_DOMAINS`.
- **What it does not do:** there is no CAPTCHA (it would need a third-party script, which the strict Content-Security-Policy
  forbids until you choose to allow one). A determined person with many real email addresses can still make many
  accounts, which is what the shared caps are for. Before opening sign-up, set both spend caps and, behind a proxy,
  `TRUSTED_PROXY_COUNT`; the app warns at start-up about the caps.
- The page says the same thing whether or not an address already has an account, so it cannot be used to find out who
  does. New accounts start empty and never take over data from the single-user days; only the first account made with
  `manage.py create-user` does.

## Accessibility

The page is checked with axe-core (WCAG 2.x A/AA) on every tab and result state, and tested
for keyboard use and for what assistive technology is told: a live region announces when an analysis or
comparison starts and finishes (with the scores), focus moves to the results heading, errors are alerts,
scores and charts have text alternatives, and repeated buttons name the URL they act on. This was checked
through the browser's accessibility tree, **not** with an actual screen reader (NVDA, JAWS, VoiceOver); a
person using one may still find rough edges. If you want to check it yourself, NVDA is free and a 15-minute
pass hits the parts automated checks cannot: with NVDA running, in Chrome or Firefox,

1. Tab through the four section buttons (Analyze/Ask AI/Compare/Dashboard) with arrow keys (it is a
   `tablist`) and confirm NVDA announces each one as "tab", its name, and selected/not selected.
2. Start an analysis and listen for the live region: it should announce once when the run starts and once
   when it finishes (with the scores), not silently or twice.
3. Confirm focus (and NVDA's reading point) lands on the results heading when a run finishes, rather than
   staying on the button you pressed.
4. In the Dashboard tab, tab to a tracked URL's delete button and confirm NVDA reads which URL it deletes,
   not just "button".
5. Trigger a validation error (for example submit Analyze with an empty field) and confirm NVDA interrupts
   to announce it (it is `role=alert`).
6. In Ask AI, send a question and confirm NVDA reads the new answer as it streams into the conversation log,
   without replaying the whole history each time.

Anything that reads wrong, double-announces, or gets skipped is worth a bug report with the step above and
what NVDA said.

## Reports, sharing and reuse

- Every analysis and comparison lives at `/r/<id>` (the address changes as soon as one starts), so
  reloading mid-run picks it back up and the link can be sent to someone else. The id is random,
  but anyone who has the link can open it, and there is no login. A finished report is kept
  `REPORT_RETENTION_DAYS` (30 by default, 0 keeps it forever) and the page says when its link stops
  working; history rows link to their full report until then, while the scores stay for
  `WEBSITE_RETENTION_DAYS` (180). Failed and stuck jobs are cleared after `JOB_RETENTION_DAYS` (7).
  Each report stores its full result (roughly tens of KB), so a long retention on a busy install
  makes the database grow accordingly.
- A report can be saved as JSON (**Download JSON**) or as PDF (**Save as PDF** opens the browser's
  print dialog; choose "Save as PDF"). Printing uses its own light layout, since browsers leave out
  the dark background: controls are hidden, every check group is open, cards are not split across
  pages, and the top of the page says when it was printed and where the live version is.
- Analyzing the same URL again within `ANALYSIS_CACHE_MINUTES` (10 by default, 0 turns it off)
  shows the earlier result instead of repeating the work, and does not count against the rate
  limit. **Run a fresh analysis** forces a new one. Only a complete analysis is reused: one where the
  site blocked our scanner (a partial result), or where PageSpeed failed, is run again, because the
  next try may come out whole.
- Score-drop webhooks are retried (after 2s, then 10s) on connection errors, 5xx and 429. If
  `ALERT_WEBHOOK_SECRET` is set they are signed: `X-WPA-Signature: sha256=<hex>` is the
  HMAC-SHA256 of `<X-WPA-Timestamp>.<raw request body>`; reject old timestamps to stop replays.
- `/history?url=...` returns the newest 200 runs; pass `limit` (up to 1000) for more or fewer.

## Deploying

A `Dockerfile` (based on Playwright's image, so Chromium is included) is provided. It serves the app
with `waitress` through [wsgi.py](wsgi.py), which also starts the scheduler. Deploy it where you can
run a container; buildpack hosts such as Heroku are not supported, because they do not ship the
Chromium browser that Core Web Vitals need (without it the vitals show "unavailable" with a note).

```bash
docker build -t website-analyzer .
docker run -d --name analyzer -p 8000:8000 -v analyzer-data:/data --env-file .env   -e ALLOWED_HOSTS=analyzer.example.com website-analyzer
docker exec -it analyzer python manage.py create-user you@example.com
```

The database is a SQLite file, kept in the `/data` volume. `scripts/docker-smoke.sh` builds the image and checks it end to end (it starts, stays
closed until an account exists, launches its bundled Chromium, and keeps data and sign-ins across a
restart); CI runs it on every push.

### Running more than one process

One process with several threads (what the image runs) is plenty for most uses. If you need more,
processes can share one database, because nothing important is held in a single process's memory:

- **Rate limits and login throttling** are counted in the database, so all processes share one budget
  (accurate to within about one request per simultaneous caller).
- **Jobs** are rows in the database; any process can report a job's progress, whichever one is running it.
- **Scheduled crawls** are claimed with one atomic update, so when every process runs the scheduler each
  tracked URL is still crawled once per period. A process that dies mid-crawl leaves that URL skipped until
  its next period.
- **Starting together** is safe: schema steps another process has just done are tolerated, and the session
  key is stored once.

Things to know: each process has its own two job workers and its own Chromium instances, so memory scales
with the number of processes; a process that dies leaves its running jobs unfinished (the page notices when
progress stalls). SQLite in WAL mode (the default here) copes with a handful of processes; beyond that, set
`DATABASE_URL` to a server database. Postgres has been run against the full test suite (`pip install
psycopg2-binary`, then `DATABASE_URL=postgresql://user:password@host/dbname`); an existing SQLite database
upgrades to the current schema the same way on either one. SQLite itself is only used for the file-based
`manage.py backup` / `restore`; on Postgres, back it up with `pg_dump` instead. Run each process with its
own `wsgi:app` (for example several `waitress-serve` instances behind a load balancer); do not use a
`--preload` mode that starts the scheduler before the workers fork.

With several processes writing to the same stdout/stderr (or a log collector downstream), set
`LOG_FORMAT=json` (the Docker image does) so every line is one JSON object — `time`, `level`,
`logger`, `pid`, `message`, and, inside a request, `method`/`path`/`userId` — instead of plain text
that only reads well one process at a time. Unset, logging is Python's usual plain text.

## Schema changes

Changes to the schema are tracked with [Alembic](https://alembic.sqlalchemy.org/) migrations under
`migrations/versions/`. After changing a model in `models.py`, write the migration and commit it:

```bash
python manage.py db-migrate "add favorite_color to user"
```

Review the generated file — autogenerate misses some things (renames, check constraints) — then
commit it alongside the model change. Nothing else to run by hand: `prepare_database()` applies
every migration on its own at startup, the same way it has always caught up a database from an
older version of the app. A database from before Alembic existed here is stamped at the baseline
revision instead of replayed, since it already matches that schema exactly (`create_all()` and the
two hand-rolled steps before it in `prepare_database()` still exist for exactly that reason, and
are not going away). This works the same way on SQLite and Postgres.

## Layout

| File | Role |
|---|---|
| `app.py` | Starts the server and registers the blueprints (`python app.py`); `wsgi.py` is the production entry |
| `core.py`, `config.py` | The Flask `app` and `db`; settings read from the environment (use them as `config.NAME`) |
| `models.py`, `schema.py` | Database tables; creating and upgrading the schema at startup |
| `auth.py`, `account_security.py`, `pages.py`, `analysis.py`, `tracking.py` | The routes, as Flask blueprints: sign-in and passwords; devices and two-factor; pages and `/healthz`; analyses, reports, Ask AI, history and the overview; tracked URLs and alerts |
| `accounts.py`, `totp.py`, `security.py`, `limits.py` | Who is signed in, sessions, account management; the authenticator codes; per-request checks and security headers; rate limits and spend caps |
| `jobs.py`, `maintenance.py`, `logs.py` | Background analyses; retention, backups and the scheduler; JSON logging |
| `performance_analyzer.py` | The analysis pipeline and the blocked-site fallback |
| `seo_checks.py`, `geo_checks.py` | The check suites |
| `jev.py`, `content_checks.py`, `page_answers.py`, `brand_role.py` | The Jev client, what it is asked about a page, whether a site answers a question, and how an answer treats the names in it |
| `browser_metrics.py` | Core Web Vitals in headless Chromium |
| `pagespeed_insights.py` | Google PageSpeed Insights client |
| `agent.py` | Recommendations, comparison and the tool-calling chat |
| `url_safety.py`, `rate_limit.py` | SSRF protection and abuse limits |
| `mail.py` | Sends password-reset email, if `SMTP_HOST` is configured |
| `migrations/` | Alembic migrations for the schema; see [Schema changes](#schema-changes) below |
| `templates/` | The pages: `index.html` (the app, with its styles), `landing.html` (what visitors who are not signed in see at `/`), and the small sign-in pages: `login.html`, `signup.html`, `account.html`, `security.html` and friends |
| `static/css/theme.css`, `static/js/theme.js`, `static/fonts/` | The design tokens every page shares: Ink on white by default and Midnight slate as an optional dark theme (a switch in the sidebar and on the other pages, remembered in the browser; printing is always light), plus the two fonts the app serves itself, Schibsted Grotesk and IBM Plex Mono, under the SIL Open Font License (texts alongside) |
| `static/css/app.css` | The analyzer: sidebar, score meters, report, dashboard, compare and Ask AI |
| `static/css/landing.css`, `static/js/landing.js`, `static/js/landing-boot.js` | The landing page's stylesheet, and its small script (plays the sample report; the page is complete without it) |
| `static/css/auth.css`, `static/css/legal.css` | The sign-in, account and legal pages |
| `static/js/*.js` | The page's behaviour as ES modules: `main.js` is the entry point; `core.js` (tabs, sign-in redirect), `util.js`, `markdown.js`, `charts.js`, `network.js` (weight by type and the waterfall), `results.js` (score rings, checks, recommendations), `reports.js` (polling, share toolbar, print), `analyze.js`, `chat.js`, `compare.js`, `dashboard.js` (tracked URLs), `overview.js` (every analyzed site, its trends and charts), `shared.js` (opening a `/r/<id>` link) |
| `manage.py`, `wsgi.py` | Account and migration commands, and the production entry point |
