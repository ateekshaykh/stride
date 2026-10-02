# Website Performance Analyzer → AI Agent for SEO / GEO / AEO / AIO

Roadmap for evolving the current prototype into an autonomous agent that audits and
advises on Search Engine Optimization (SEO), Generative Engine Optimization (GEO),
Answer Engine Optimization (AEO), and AI Optimization (AIO).

---

## 1. Current State Assessment

The existing code is a working prototype with several bugs and inconsistencies that
should be fixed before building anything on top of it.

| File | Issue |
|---|---|
| `app.py` | Line 22: `response = request.get_json().get('param_name')` assigns the URL **string** to `response`, then calls `response.text` / `response.elapsed` on it as if it were a `requests.Response`. `requests.get(url)` is never called — the `/analyze` route is broken. |
| `app.py` | SQLAlchemy models (`Website`, `SlowResource`) present in the project report are missing from the actual file — results are not persisted. |
| `performance_analyzer.py` | Has correct logic (fetch → parse → time `<img>` tags) but is never imported or used by `app.py`. |
| `templates/index.html` | Inline `<script>` calls `fetch(param)` directly from the browser to the target URL — will fail on any real external site due to CORS. Uses form field ids `myForm` / `param`. |
| `static/js/main.js` | Uses different ids (`urlForm` / `urlInput`) than `index.html`, and is not even `<script src>`-included by the page. Dead/orphaned file. |
| `temp.py` | Early throwaway prototype, superseded by `performance_analyzer.py`. Dead code. |
| Analysis scope | Only `<img>` tags are timed. No CSS/JS/fonts, no HTML/meta inspection, no Core Web Vitals, nothing SEO-related at all. |

**Conclusion:** this is a college-project-grade scaffold, not a working analyzer yet.
Phase 0 below must happen before any "agent" layer is meaningful.

---

## 2. Target Vision

An agent that, given a URL:

1. Crawls/renders the page and gathers performance + content signals.
2. Evaluates it against SEO, GEO, AEO, and AIO criteria.
3. Uses an LLM to turn raw signals into prioritized, plain-English recommendations.
4. Can be asked follow-up questions in natural language ("why would ChatGPT not cite
   this page?") and answers from the latest crawl data.
5. Tracks results over time and can compare against competitor URLs.

---

## 3. Phased Roadmap

### Phase 0 — Fix the Foundation (prerequisite) — ✅ Done
- [x] Fix `/analyze` in `app.py` to actually call `requests.get(url)`.
- [x] Restore/repair SQLAlchemy models and persist every analysis run.
- [x] Wire `performance_analyzer.py` into `app.py` as the single source of analysis
      logic (delete the duplicate logic embedded in `app.py`, delete `temp.py`).
- [x] Reconcile `templates/index.html` and `static/js/main.js` into one consistent
      frontend (one form, one set of element ids, one script file, properly linked).
- [x] Move the resource fetch to the **backend** only — never `fetch()` a third-party
      URL directly from the browser (CORS + it exposes the analyzer to arbitrary
      client-side SSRF-like requests).
- [x] Expand resource timing beyond `<img>`: `<script src>`, `<link rel="stylesheet">`,
      fonts, iframes.

### Phase 1 — Real Performance Analysis
- [x] Add Time To First Byte (TTFB), total page weight, total request count.
- [x] Add response header inspection: caching (`Cache-Control`, `ETag`), compression
      (`Content-Encoding`). (HTTP/2 support detection skipped — `requests`/urllib3
      doesn't reliably expose the negotiated protocol version; would need `httpx`.)
- [x] Integrate a headless browser (Playwright) to get real **Core Web Vitals**:
      LCP, CLS — `requests` + BeautifulSoup cannot measure render-blocking or
      JS execution time. INP is approximated via a simulated click (real INP needs
      genuine user interaction).
- [x] Integrate Google PageSpeed Insights API for a standardized performance score
      plus real-user (CrUX) field data — key lives in a gitignored `.env`.

### Phase 2 — Classic SEO Checks — ✅ Done
Implemented in `seo_checks.py`; each check is pass/warn/fail, rolled into an SEO score
and persisted in the `seo_check` table.
- [x] Title tag presence + length.
- [x] Meta description presence + length.
- [x] Canonical tag correctness.
- [x] Heading hierarchy (single `<h1>`, logical `<h2>`/`<h3>` nesting).
- [x] Image `alt` attribute coverage.
- [x] `robots.txt` and `sitemap.xml` presence/validity.
- [x] Mobile viewport meta tag.
- [x] Internal/external link health (broken link detection) — samples the first 25
      links; bot-block responses (401/403/429/999) are not counted as broken.
- [x] HTTPS enforcement.

Known follow-up: a full analysis of a busy page takes 1–2 minutes (PageSpeed ~26s,
sequential resource fetching ~14s). Parallelising resource fetches and moving analysis
to a background job is planned for Phase 5.

### Phase 3 — GEO / AEO Checks (new, AI-search-specific) — ✅ Done
These determine whether AI systems (ChatGPT, Perplexity, Google AI Overviews) can
and will cite the page. Implemented in `geo_checks.py` (10 pass/warn/fail checks, rolled
into a GEO score, persisted in the shared `check` table with `category='geo'`).

- [x] Check for `llms.txt` at the site root (soft-404 HTML pages are not counted).
- [x] Check `robots.txt` rules for AI crawlers specifically: `GPTBot`, `PerplexityBot`,
      `ClaudeBot`, `CCBot`, `Google-Extended`.
- [x] Structured data validation: `Article`, `FAQPage`, `HowTo`, `Organization`,
      `Product` schema.org JSON-LD (handles `@graph`, lists, and invalid JSON).
- [x] Detect direct-answer content patterns (heuristic: a 20-60 word paragraph among
      the first few in the main content).
- [x] E-E-A-T signals: author attribution, publish/updated dates, external references.
      (Author bio/credentials not checked separately — hard to detect reliably.)
- [x] Content freshness: newest in-page date vs. today (falls back to `Last-Modified`).
- [x] Detect JS-only rendering: raw-HTML word count vs. word count after the headless
      browser runs JavaScript.
- [x] Q&A structure detection (question-style headings).

Note: these are heuristics that indicate AI-search readiness; they don't guarantee
citation by any specific AI engine.

### Phase 4 — AI Agent Layer — ✅ Done
LLM provider: **OpenAI API** (`gpt-4o-mini` by default, overridable via `OPENAI_MODEL`;
key supplied via `OPENAI_API_KEY` in the gitignored `.env`, same pattern as
`PAGESPEED_API_KEY`). All OpenAI calls live in `agent.py`.

- [x] Add an LLM call (OpenAI) that takes the structured findings from Phases 1–3
      and produces a prioritized, natural-language report (impact + fix, ranked).
      Uses JSON mode; only recommends fixes for checks that actually warned/failed
      (verified: it does not invent issues for checks that passed). Persisted in a
      new `recommendation` table and shown under each analysis.
- [x] Give the LLM tool-use access (OpenAI function calling) to query historical
      results from the DB (`get_latest_analysis`, `list_recent_analyses`) via a new
      `POST /ask` endpoint and a chat box in the UI. Verified: correctly answers from
      real stored data for a known URL, and correctly says "no stored analysis" for
      an unanalyzed one rather than guessing.
- [x] Add a chat/Q&A interface backed by the latest crawl data — `POST /ask` + UI.
- [x] Add competitor benchmarking: `POST /compare` (2-4 URLs) runs the same full
      analysis on each and has the LLM produce a comparative summary. Verified
      end-to-end in the browser.

Not implemented: re-fetching a page or fetching a competitor URL as *tools* the model
can call mid-conversation — `/compare` runs the analyses directly instead, which was
simpler and avoids letting the chat agent trigger an expensive (1-2 min) analysis per
message. Revisit if that becomes limiting.

### Phase 5 — Autonomy & Monitoring — ✅ Done
Job queue: **lightweight in-process** (Python `ThreadPoolExecutor`), not Celery/Redis —
deliberate deviation, chosen to avoid requiring a separately installed/run Redis server
and worker process for a project this size. Scheduler: **APScheduler** (in-process, no
external service). Alerting: **webhook only** (no email/SMTP credentials needed).

- [x] Move analysis off the request thread into a background job queue. `POST
      /analyze` and `POST /compare` now return `{jobId, status}` immediately (202);
      the frontend polls `GET /jobs/<id>` every 2s. Verified: polled a real job
      through queued → running → done, and the rendered result matched the old
      synchronous response exactly.
- [x] Add scheduled recurring crawls per tracked URL (daily/weekly) — `TrackedUrl`
      model + `POST /tracked`, `GET /tracked`, `DELETE /tracked/<id>`,
      `POST /tracked/<id>/run-now`, plus an APScheduler job that checks hourly for
      URLs due for a crawl. Verified end-to-end: tracked a URL, ran it manually,
      confirmed `last_run_at` updated and a new score appeared in its history.
- [x] Add trend/diff view: `GET /history?url=` returns every past analysis of a URL
      (scores + load time over time); the tracked-URL list also shows recent score
      history inline.
- [x] Add regression detection + webhook alerting: `_detect_regression()` flags a
      >5-point drop in SEO/GEO/PageSpeed score, or any check that flipped from pass
      to warn/fail since the previous run. On a regression, a JSON payload POSTs to
      the tracked URL's webhook (or the `ALERT_WEBHOOK_URL` `.env` fallback).
      Verified with a local receiver: confirmed the exact payload arrives for a
      score-drop case and a check-regression case, and that a small/no change does
      *not* fire.

Known limitation: the in-process job queue means queued/running jobs are lost if the
Flask process restarts (e.g. the debug reloader on a code change). Fine for local/
personal use; would need Celery+Redis or similar if this ever runs as a real
multi-user service.

### Phase 6 — UI/UX Redesign & Branding — 🟡 Redesign done, branding still open
The redesign below is complete (all 4 items). The **branding** decision (picking a
name from the candidates below, or another) has not been made — that's the only
open item in this phase.

Originally, the UI was a single 700px centered card in `Courier New` on a wheat
background, with all five tools (Analyze, Ask AI, Compare, Monitor, History) stacked
in one long vertical scroll. It worked, but read like a form-submission demo, not a
product.

**Problems identified — ✅ all resolved (see Redesign direction below):**
- [x] Monospace font for everything; no visual hierarchy between headings, body text, data.
- [x] All five tools flowed one after another with no navigation — a visitor scrolls past
      four sections they don't want to reach the one they need.
- [x] Results render as flat `<p>` tags: TTFB, scores, 20 individual checks, and AI
      recommendations all look the same, with only a small colored badge distinguishing
      pass/warn/fail.
- [x] Loading states are plain text swaps ("Analyzing...", "Thinking...", "Queued...") with
      no spinner or progress indication, despite analyses often taking 60-120 seconds.
- [x] No responsive design considerations beyond the viewport meta tag; untested on mobile.
- [x] No dashboard/overview despite now having historical data, tracked URLs, and trends —
      every tool is still a separate form+output pair.

**Redesign direction:**
- [x] Tabbed navigation instead of one long scroll: **Analyze / Dashboard (tracked
      URLs + trends, merging the old Monitoring + History sections) / Ask AI /
      Compare.** Chose tabs over a sidebar — simpler to implement well at only 4
      sections, and sidebars suit apps with many/nested sections, which this isn't.
      Hash-based routing (`#dashboard` etc.) so tabs are shareable/refreshable.
      Also replaced the page's visual shell alongside this (system-font stack, a
      real color palette with CSS variables, card-based layout) since a tab bar on
      top of the old Courier-New/wheat styling would have looked disjointed. Score
      gauges, chart, and chat-bubble UI (below) are still separate, un-started work.
      Verified in the browser: all four tabs switch correctly, existing
      functionality (analyze, chat, tracked-URL list, history) still works
      unchanged, and the 2x2 mobile tab layout doesn't break.
- [x] Score gauges/rings for SEO/GEO/PageSpeed instead of plain "65/100" text.
      `buildScoreRing()`/`renderScoreRings()` in `main.js` draw a hand-rolled inline
      SVG donut per score (no charting library), color-coded green/amber/red at the
      80/50 thresholds (matching the existing pass/warn/fail badge colors), sitting
      as a row above the detailed stats. A score of `null` (e.g. PageSpeed with no
      API key configured) renders as a muted gray ring reading "N/A" rather than a
      misleading 0. The old score-in-heading text ("SEO score: 60/100") was removed
      from the check-list headings since it's now redundant with the ring above.
      Math (circumference/offset/color at every threshold boundary, null, and
      out-of-range clamping) was unit-tested in Node before checking it visually;
      verified live against a real analysis showing SEO 60 and GEO 55 as amber
      partial rings and PageSpeed 100 as a full green ring.
- [x] Grouped check cards with icons; collapsible sections for the 20 individual
      checks instead of a flat list. Each SEO/GEO section groups its checks by status
      into three native `<details>`/`<summary>` groups — "Needs attention" (fail),
      "Warnings" (warn), "Passing" (pass) — each showing a count. Fail/Warn groups
      are open by default since they're actionable; Passing is collapsed by default
      to cut clutter, since 13+ passing checks aren't worth scrolling past every
      time. No JS event listeners needed for expand/collapse — native `<details>`
      handles it. Each check renders as a bordered card with a colored circular
      icon (✕/!/✓) instead of the old inline text badge. A group with zero checks
      of that status isn't rendered at all. Verified live: a mixed real result
      (2 fail + 4 warn + 4 pass for SEO) rendered fail/warn open and pass collapsed
      exactly as designed, and clicking the collapsed "Passing" group correctly
      expanded it, flipped the arrow, and revealed its 4 cards.
- [x] A line chart for History (score over time) instead of a text dump of past runs.
      Hand-rolled inline SVG (`renderHistoryChart()` in `main.js`) rather than pulling
      in a charting library via CDN, to keep the app dependency-free — consistent with
      the "no frontend framework" decision already made for Phase 6. Plots SEO/GEO/
      PageSpeed as three lines on a shared 0-100 axis (load time is a different unit,
      so it stays in the text list below rather than on the chart); each point has a
      native `<title>` tooltip; a gap in a series (e.g. PageSpeed before a key was
      configured) breaks the line there instead of connecting across missing data.
      The exact-numbers text list stays underneath the chart for accessibility/
      precision. Unit-tested the path-building math directly in Node (multi-point,
      single-point, mid-series gap, all-null series, empty array) before checking it
      visually; verified live with both a single data point and two real analyses of
      the same URL, confirming the line and tooltips matched the underlying numbers
      exactly.
- [x] Chat rendered as proper message bubbles instead of a single textarea + static
      answer block. Went further than pure UI: the chat is now genuinely multi-turn —
      `agent.answer_question()` takes a `history` param and threads prior turns into
      the OpenAI messages array (only user/assistant text, not intermediate tool-call
      messages, to keep it simple and bounded); `/ask` accepts and sanitizes a
      `history` array from the client (capped to last 20 entries); the frontend keeps
      an in-memory `chatHistory` array and sends it with each question. Without this,
      bubbles would have been a cosmetic layer over what was still independent,
      memory-less Q&A per message. Verified live: told it "My name is Atik", then
      asked "What is my name?" in a separate request — it correctly recalled it — and
      confirmed a tool-calling question (real SEO score lookup) still works
      correctly alongside history.
- [x] Replace plain-text loading states ("Analyzing...", "Thinking...", "Loading...")
      with a real spinner. This was named in the original "Problems identified" list
      but never had a checklist item of its own, so it was never actually fixed by any
      of the items above. Added a reusable `spinnerHTML()`/`loadingBlock()` helper
      (CSS `@keyframes spin`) in `icons.js`/`main.js`: a small inline spinner for
      button/chat-bubble states, and a centered `role="status"` spinner block that
      replaces a whole result panel while it loads. Verified live: inspected the DOM
      mid-request for the Analyze poll and the Ask AI chat bubble and confirmed the
      spinner markup was present, then confirmed each resolved cleanly to its final
      result with no leftover spinner.
- [x] Verify mobile layout once restructured. Tested all four tabs at a 375px mobile
      viewport. Found and fixed one real bug: long unbroken strings (tracked URLs,
      slow-resource URLs, compare output) overflowed their container instead of
      wrapping, because `white-space: pre-wrap` alone doesn't break a single long
      token — confirmed via `scrollWidth` (443px) exceeding the box width (286px) on
      a tracked long-path URL. Fixed with a global `overflow-wrap: break-word` on
      `body` (inherited everywhere) plus `overflow-x: hidden` on `html` as a backstop;
      re-checked and `scrollWidth` matched the box width afterwards. Also bumped the
      tab bar to a 44px minimum touch target (was 39px) and the Run now/Untrack
      buttons from ~30px to 37px. Verified with a full-page scan (every element's
      `getBoundingClientRect()` checked against the viewport width) on Analyze (with a
      real result rendered), Dashboard (with a long tracked URL), Ask AI, and Compare
      — zero overflow offenders on all four, and `document.documentElement.scrollWidth`
      matched `window.innerWidth` exactly in every case.

Planned stack: keep server-rendered Flask + vanilla JS (matching the current
architecture) but rebuilt with real CSS — no frontend framework pulled in unless a
future decision changes that.

**Branding:** the app has outgrown the name "Website Performance Analyzer" now that it
covers SEO/GEO/AEO/AIO, not just performance. Candidate names discussed:

| Name | Rationale |
|---|---|
| **Signal** / **SignalAI** (leading candidate) | "Signals" is the literal industry term for ranking/performance factors — on-the-nose without being cheesy, short, real word. |
| Lumen / Lumen AI | Implies light/clarity/speed; short, brandable. |
| Rankwell | Direct nod to search ranking; easy to say. |
| CiteWorthy | Leans into the GEO/AEO angle (being citable by AI engines) specifically; distinctive but niche. |
| Vitalis | From "Core Web Vitals" + Latin for "alive/vigorous." |
| Aperture | Implies visibility/opening things up to inspection; generic enough to cover all four disciplines. |

No name has been committed to yet. Once one is chosen, it needs to be reflected in the
page `<title>`, the README, and the GitHub repo name/description.

---

## 4. Architecture Changes Required

- **Backend**: keep Flask, but split into blueprints — `analysis`, `agent`, `history`.
- **Database**: keep SQLAlchemy; add tables for `Crawl` (timestamped runs), `Check`
  (individual pass/fail results per crawl), and `Recommendation` (LLM output).
- **Rendering**: add Playwright (or Selenium as fallback) for real browser metrics —
  BeautifulSoup + `requests` alone cannot capture Core Web Vitals or JS-rendered
  content.
- **Jobs**: a `ThreadPoolExecutor`-backed `Job` table handles async `/analyze` and
  `/compare`; APScheduler handles recurring `TrackedUrl` crawls. Multi-second crawls
  no longer block a Flask request. If this ever needs to run as a real multi-user
  service, swap in Celery + Redis (or RQ) behind the same `Job` interface.
- **LLM integration**: add an `agent.py` module wrapping the OpenAI API (`openai`
  Python SDK) with function calling (fetch, compare, query-history) rather than a
  single prompt-and-response call, so the agent can reason across data instead of just
  summarizing one payload. Keep the provider behind this one module so it can be
  swapped later without touching the rest of the app.
- **Frontend**: single consistent template + script, calling a single well-defined
  JSON API contract (`POST /analyze` → structured result; new `POST /ask` for the
  chat interface).

---

## 5. Suggested Build Order

1. Phase 0 (fix foundation) — required before anything else works correctly.
2. Phase 1 + 2 (real performance + classic SEO) — makes the tool actually useful
   as a standalone analyzer.
3. Phase 3 (GEO/AEO checks) — the differentiating feature for "AI-agent for
   SEO/GEO/AEO/AIO" positioning.
4. Phase 4 (LLM agent layer) — turns raw checks into an "agent" rather than a
   static report tool.
5. Phase 5 (autonomy/monitoring) — turns it into a product rather than a one-shot
   utility.
6. Phase 6 (UI/UX redesign + branding) — makes it look and feel like the product the
   first five phases actually built, and gives it a name to match.
