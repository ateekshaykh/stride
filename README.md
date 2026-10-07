# Website Performance Analyzer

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

Every other setting is optional and documented in [.env.example](.env.example): rate limits,
data retention, the host and port, and whether private-network addresses may be analyzed.

## Using it

- **Analyze:** a URL gives scores, Core Web Vitals, SEO and GEO checks, slow resources and
  recommendations. A full run takes one to two minutes.
- **Compare:** two to four sites side by side, with an AI summary.
- **Dashboard:** track URLs daily or weekly (with an optional webhook alert when a score drops or a
  check regresses) and look at the score history of any analyzed URL.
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

The default run is offline and takes about 20 seconds. See [tests/README.md](tests/README.md).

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
- The rate limiter is in memory and per process; use a shared store if you run several workers.

## Accounts

Each person has their own account, and each account sees only its own analyses, history, tracked
URLs, Compare runs and Ask AI answers. Rate limits are per account. There is no public sign-up;
you create accounts from the command line:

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
- A shared report link (`/r/<id>`) still opens read-only for anyone who has it, signed in or not.
- Wrong passwords are limited to 10 per account and 30 per address every 15 minutes
  (`LOGIN_ATTEMPTS_PER_15_MIN`). Passwords are stored hashed, never in plain text.
- There is no email, so no "forgot password" link and no email verification; an administrator
  runs `set-password`. Tracked URLs used to be unique across the whole app; an existing database
  is migrated automatically so different accounts can track the same site.

## Reports, sharing and reuse

- Every analysis and comparison lives at `/r/<id>` (the address changes as soon as one starts), so
  reloading mid-run picks it back up and the link can be sent to someone else. The id is random,
  but anyone who has the link can open it, and there is no login. Reports are deleted after
  `JOB_RETENTION_DAYS` (7 by default); history rows link to their full report until then.
- A report can be saved as JSON (**Download JSON**) or as PDF (**Save as PDF** opens the browser's
  print dialog; choose "Save as PDF").
- Analyzing the same URL again within `ANALYSIS_CACHE_MINUTES` (10 by default, 0 turns it off)
  shows the earlier result instead of repeating the work, and does not count against the rate
  limit. **Run a fresh analysis** forces a new one.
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

Run exactly one process: the job queue, rate limiter and scheduler live in memory, so scale with
threads (`--threads`), not workers or replicas. The database is a SQLite file, kept in the `/data`
volume. `scripts/docker-smoke.sh` builds the image and checks it end to end (it starts, stays
closed until an account exists, launches its bundled Chromium, and keeps data and sign-ins across a
restart); CI runs it on every push.

## Layout

| File | Role |
|---|---|
| `app.py` | Flask app: routes, background jobs, scheduling, retention |
| `performance_analyzer.py` | The analysis pipeline and the blocked-site fallback |
| `seo_checks.py`, `geo_checks.py` | The check suites |
| `browser_metrics.py` | Core Web Vitals in headless Chromium |
| `pagespeed_insights.py` | Google PageSpeed Insights client |
| `agent.py` | Recommendations, comparison and the tool-calling chat |
| `url_safety.py`, `rate_limit.py` | SSRF protection and abuse limits |
| `templates/`, `static/` | The single-page front end |

[AI_AGENT_ROADMAP.md](AI_AGENT_ROADMAP.md) holds the original plan for the AI agent. It was written early on,
so its "current state" section describes an older version of the code.
