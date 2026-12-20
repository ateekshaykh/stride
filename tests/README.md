# Tests

```bash
pip install -r requirements-dev.txt
pytest                              # offline tests only (about 15 seconds)
pytest -m network                   # also hit the real internet
pytest -m browser                   # also launch Chromium (needs: playwright install chromium)
pytest -m "network or browser"      # both
pytest -m live                      # real sites with a real Chromium (about a minute; the nightly workflow runs it)
```

### Coverage

```bash
pytest --cov --cov-report=term-missing   # offline tests only; add -m browser for more of the real picture
```

`.coveragerc` points it at this project's own files (`tests/` itself is excluded, along with `wsgi.py`,
whose few lines run for real at import time and are never under test). The offline run alone is around
90%; `browser_metrics.py` and the rest of what only a real Chromium exercises stay low until `-m browser`
is added too. CI runs both the offline and `browser` jobs under coverage and a third `coverage` job combines
them into one number, shown in that job's summary on GitHub — it doesn't fail the build; add
`--fail-under=NN` to `coverage report` in [tests.yml](../.github/workflows/tests.yml) if you want it to.

What is isolated, so a test run is always safe:

- **Database:** a temporary SQLite file (`DATABASE_URL` is set before the app is imported). Your
  real `instance/analysis_results.db` is never opened.
- **API keys:** `OPENAI_API_KEY`, `PAGESPEED_API_KEY` and `TYPESAFE_API_KEY` are forced empty, so nothing can call
  OpenAI, PageSpeed or Jev or use quota. The agent tests use a scripted fake client.
- **DNS:** a fixed set of fake public hostnames resolve to a public address; everything else uses
  real resolution, so `localhost` and IP literals behave as they do in production.
- **Background work:** `executor.submit` is replaced with a recorder; jobs are run by calling the
  job functions directly.

| File | Covers |
|---|---|
| `test_ui.py` | Real-Chromium tests of the page's JavaScript (markdown, charts, polling, Compare), an axe-core WCAG audit, and screen-reader support (accessibility tree, live-region announcements, focus); marked `browser` |
| `test_compare_parallel.py` | Compare analyzing sites at once: concurrency limit, result order, one bad site, saving per account |
| `test_repo_hygiene.py` | Every source file is valid UTF-8; the Dockerfile's Playwright image matches the pinned version |
| `test_monitoring.py` | Error monitoring: off by default, reports real failures, never sends secrets; the `/healthz` check |
| `test_monitoring_wire.py` | The same over real HTTP against a local stand-in for Sentry's ingest endpoint, including `manage.py sentry-test` |
| `test_security_headers.py` | Security headers on every response, the strict CSP, `no-store`, HSTS, and templates free of inline scripts |
| `test_stalled_jobs.py` | Failing jobs nobody is working on, and failing a process's own jobs when it is told to stop |
| `test_backup.py` | Consistent backups (even while writing), rotation, restore, the scheduled backup, `manage.py backup` and `restore` |
| `test_live.py` | Real sites and a real Chromium (marked `live`, run nightly): `pytest -m live` |
| `test_legal.py` | The privacy policy and terms are public, name only the services in use, take the retention periods and operator from the configuration, and are linked from the landing, sign-in and sign-up pages |
| `test_landing.py` | The landing page is self-contained (no inline scripts, nothing from other sites), every file it uses is served, its check counts and names match the code, and it makes no invented claims |
| `test_account_security.py` | Signed-in devices (list, end one or all, expiry, cookie secrets) and two-factor sign-in (RFC code vectors, setup, replay, throttling, recovery codes, reset and delete interplay) |
| `test_account_data.py` | Downloading your data (only yours, no secrets, limited) and deleting your account (password, last-account guard, everything removed, running work dropped, orphan clean-up) |
| `test_signup.py` | Open sign-up: off by default, needs email, confirmation by link, nothing created until then, limits, no account enumeration, pruning, operator warnings |
| `test_auth.py` | Accounts: login and throttling, per-account data, password changes, `manage.py`, the shared-report view, cross-site write protection, upgrading an old database |
| `test_url_safety.py` | SSRF protection: which URLs and addresses are refused, the socket-level guard |
| `test_rate_limit.py` | The sliding-window limiter, in memory and in the database (the same behaviour for both) |
| `test_multiprocess.py` | Several processes on one database: shared limits, one winner per scheduled crawl, simultaneous startup |
| `test_migrations.py` | Alembic migrations: stamping a pre-Alembic database at the baseline, applying new ones, `manage.py db-migrate` |
| `test_blocked_detection.py` | Detecting block, challenge and empty pages; the partial-result fallback |
| `test_pagespeed.py` | When Lighthouse data can be trusted; SEO audit mapping |
| `test_seo_checks.py`, `test_seo_links.py` | Every classic SEO check and link health |
| `test_geo_checks.py` | Every GEO/AEO check |
| `test_alt_link_checks.py` | The link wording and alt text advice, the images sent to be judged, and how the answers read |
| `test_qa_checks.py` | The advice on whether question headings are answered, and that no score depends on it |
| `test_page_problem.py` | Telling a soft 404, a sign-in wall or a placeholder from a real page, and what is kept and alerted |
| `test_brand_role.py` | What Jev is asked about how an answer treats your brand and the other names, and how its replies read |
| `test_page_answers.py` | Which pages of a site are considered, what Jev is asked about them, and fetch safety |
| `test_jev.py`, `test_content_checks.py`, `test_content_pipeline.py` | The Jev client; what is asked about a page and how answers read; storage, evidence and alerts |
| `test_recommendation_ranking.py` | Impact/effort/evidence on recommendations: ranking by impact over effort, evidence checked against the analysis, odd model output |
| `test_why_dropped.py` | The reasons given when a score drops: which checks or measurements got worse, the cap, the honest "nothing changed" case, and delivery |
| `test_ai_unavailable.py` | What the app does when OpenAI cannot answer: the reason recorded per thread, the log that names the cause but never the message, the report and job results that carry it, and that a failed report is not reused |
| `test_tech_detect.py` | Technology detection from the generator tag, page source and headers (and what must not match), the tips that tailor copy-ready fixes, the AI prompt and payload, and the analyzer's use of it |
| `test_budgets.py` | Performance budgets: validation, within/over arithmetic and units, the alert-only-when-newly-broken rule, the routes and ownership, a real crawl, the digest line and the export |
| `test_a11y_checks.py` | The accessibility audit: scoring rules, garbled input, the browser step's failure handling, and how the score is stored, alerted on, digested, exported and cited |
| `test_a11y_engine.py` | The real axe-core engine in a real browser on small pages with known problems (offline) |
| `test_visibility.py` | AI visibility: whole-word matching, blind-question refusal, routes and limits, runs (receipts, honest gaps, invented names dropped), the schedule, the OpenAI call shapes and spend cap, and tidying up |
| `test_competitors.py` | Competitor groups: the comparison and gap arithmetic, crawling and failure handling (no AI calls), the routes and their limits and ownership, and tidying up (untrack, delete account, export, prune, backups, digest line) |
| `test_digest.py` | Digests: the content (changes, reasons, problems), delivery by email and Slack/Discord, when one is due and that only one process sends it, the Account page controls and their validation, and that the setting is exported and deleted with the account |
| `test_chat_alerts.py` | Slack and Discord alert messages: exact-host detection, escaping, no pings, and that other webhooks still get the signed JSON |
| `test_fixes.py` | The copy-ready fixes: what each failed check gets, that nothing is offered for passes, that page text is escaped, and that real check ids still map to a fix |
| `test_agent.py` | Recommendations, comparison and the tool-calling chat loop |
| `test_app_helpers.py` | The agent's data tools, regression detection, alerts, scheduling |
| `test_api.py` | Endpoints, validation, limits, background jobs, scheduled crawls |
| `test_functional_gaps.py` | Compare with unreachable sites, tracked-URL outcomes, data retention, the schema upgrade, progress stages |
| `test_server_settings.py` | Host/debug defaults and the scheduler-starts-once rule |
| `test_logging.py` | Structured (JSON) logging: fields, request context, `LOG_FORMAT` switch |
| `test_browser_guard.py` | The headless browser's per-request address filter |

A good habit when changing a check or a limit: break the behaviour on purpose and confirm a test
fails. If nothing does, the behaviour was not really covered.
