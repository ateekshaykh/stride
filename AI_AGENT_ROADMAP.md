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

### Phase 5 — Autonomy & Monitoring
- [ ] Move analysis off the request thread into a background job queue (Celery/RQ)
      — real analysis (multiple resources + optional headless rendering) is slow.
- [ ] Add scheduled recurring crawls per tracked URL (daily/weekly).
- [ ] Add trend/diff view: score over time, regressions flagged automatically.
- [ ] Add alerting (email/webhook) when a tracked page's score drops or a check
      starts failing.

---

## 4. Architecture Changes Required

- **Backend**: keep Flask, but split into blueprints — `analysis`, `agent`, `history`.
- **Database**: keep SQLAlchemy; add tables for `Crawl` (timestamped runs), `Check`
  (individual pass/fail results per crawl), and `Recommendation` (LLM output).
- **Rendering**: add Playwright (or Selenium as fallback) for real browser metrics —
  BeautifulSoup + `requests` alone cannot capture Core Web Vitals or JS-rendered
  content.
- **Jobs**: introduce a task queue (Celery + Redis, or simpler RQ) once scheduled/
  recurring crawls are added — do not run multi-second crawls synchronously in a
  Flask request.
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
