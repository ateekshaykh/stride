import logging
from urllib.parse import urlsplit

from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from url_safety import host_is_public

logger = logging.getLogger(__name__)

BROWSER_MISSING_HINT = ('The headless browser is not installed, so Core Web Vitals could not be measured. '
                        'Run "playwright install chromium" and restart the app.')


class BrowserNotInstalledError(RuntimeError):
    """Chromium for Playwright has not been downloaded (`playwright install chromium`)."""


NAV_TIMEOUT_MS = 15000
SETTLE_MS = 2000

# Attaches PerformanceObservers before any page script runs, so LCP/CLS/event-timing
# entries are captured from the very start of navigation.
INIT_SCRIPT = """
window.__vitals = { lcp: null, cls: 0, maxEventDuration: 0 };

new PerformanceObserver((list) => {
  const entries = list.getEntries();
  const last = entries[entries.length - 1];
  if (last) window.__vitals.lcp = last.renderTime || last.loadTime;
}).observe({ type: 'largest-contentful-paint', buffered: true });

new PerformanceObserver((list) => {
  for (const entry of list.getEntries()) {
    if (!entry.hadRecentInput) {
      window.__vitals.cls += entry.value;
    }
  }
}).observe({ type: 'layout-shift', buffered: true });

try {
  new PerformanceObserver((list) => {
    for (const entry of list.getEntries()) {
      window.__vitals.maxEventDuration = Math.max(window.__vitals.maxEventDuration, entry.duration);
    }
  }).observe({ type: 'event', buffered: true, durationThreshold: 16 });
} catch (e) {
  // Event Timing API unavailable in this browser build; INP stays 0.
}
"""


def _block_non_public_requests(route):
    parts = urlsplit(route.request.url)
    if parts.scheme in ('http', 'https') and not host_is_public(parts.hostname or ''):
        route.abort()
    else:
        route.continue_()


MAX_LISTED_REQUESTS = 200  # the waterfall lists this many; the totals by type count every one
MAX_MEASURED_REQUESTS = 1000
MAX_URL_LENGTH = 300
# Playwright's resource types, folded into the few a reader cares about.
TYPE_NAMES = {'document': 'document', 'script': 'script', 'stylesheet': 'stylesheet', 'image': 'image', 'font': 'font',
              'media': 'media', 'xhr': 'data', 'fetch': 'data'}


def _summarise_requests(finished, failed):
    """What the browser downloaded: each request's type, size and timing (in milliseconds from the first one), and the
    totals by type. None when nothing was recorded. Like the audit, an extra that must never cost the page its vitals."""
    measured = []
    for request in finished[:MAX_MEASURED_REQUESTS]:
        try:
            if not request.url.startswith(('http://', 'https://')):
                continue  # data: and blob: addresses are not downloads
            timing = request.timing
            sizes = request.sizes()
            response = request.response()
            measured.append({
                'url': request.url[:MAX_URL_LENGTH],
                'type': TYPE_NAMES.get(request.resource_type, 'other'),
                'status': response.status if response else None,
                'start': timing['startTime'],
                'duration': max(0, round(timing['responseEnd'])),
                'bytes': max(0, sizes['responseBodySize']) + max(0, sizes['responseHeadersSize']),
            })
        except Exception:
            logger.debug('A request could not be measured', exc_info=True)
    if not measured:
        return None
    first = min(item['start'] for item in measured)
    by_type = {}
    for item in measured:
        item['start'] = round(item['start'] - first)
        total = by_type.setdefault(item['type'], {'type': item['type'], 'count': 0, 'bytes': 0})
        total['count'] += 1
        total['bytes'] += item['bytes']
    measured.sort(key=lambda item: item['start'])
    return {
        'totalRequests': len(measured),
        'totalBytes': sum(item['bytes'] for item in measured),
        'failedRequests': failed,
        'byType': sorted(by_type.values(), key=lambda total: -total['bytes']),
        'requests': measured[:MAX_LISTED_REQUESTS],
    }


def _run_accessibility_audit(page):
    """axe-core's violations and passing rules for the loaded page, or None if the audit could not run. The audit is an
    extra: whatever goes wrong here must never cost the page its Core Web Vitals."""
    try:
        response = Axe().run(page, options={'resultTypes': ['violations', 'passes']}).response
    except Exception:
        logger.warning('The accessibility audit failed for %s', page.url, exc_info=True)
        return None
    keep = ('id', 'impact', 'help', 'helpUrl')
    return {
        'violations': [{**{k: v.get(k) for k in keep}, 'nodes': [{'target': n.get('target')} for n in v.get('nodes', [])[:50]]}
                       for v in response.get('violations', [])],
        'passes': [{k: p.get(k) for k in keep} for p in response.get('passes', [])],
    }


def measure_core_web_vitals(url):
    """Load a page in headless Chromium and capture LCP/CLS, plus a simulated
    click to approximate INP (real INP needs genuine user interaction, which
    an automated run can't produce)."""
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except PlaywrightError as exc:
            if "Executable doesn't exist" in str(exc) or 'playwright install' in str(exc):
                raise BrowserNotInstalledError(BROWSER_MISSING_HINT) from exc
            raise
        try:
            context = browser.new_context()
            # The page can redirect or load subresources from anywhere, so each request's
            # host is checked, not just the starting URL.
            context.route('**/*', _block_non_public_requests)
            page = context.new_page()
            page.add_init_script(INIT_SCRIPT)
            finished, failed = [], []
            page.on('requestfinished', lambda request: finished.append(request))
            page.on('requestfailed', lambda request: failed.append(request))
            try:
                page.goto(url, wait_until='load', timeout=NAV_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                # Ad/tracker-heavy pages may never fire `load`; the page is still
                # rendered, and LCP/CLS observed so far are valid.
                pass
            page.wait_for_timeout(SETTLE_MS)

            rendered_words = len(page.inner_text('body').split())
            vitals = page.evaluate('() => window.__vitals')
            network = _summarise_requests(finished, len(failed))  # before the audit and the click add their own
            accessibility = _run_accessibility_audit(page)  # before the click below, which can change the page

            # The click below can land on a link; cancelling navigation keeps the page
            # (and its recorded vitals) alive. Event timing is still measured.
            viewport = page.viewport_size or {'width': 800, 'height': 600}
            try:
                page.evaluate("document.addEventListener('click', (e) => e.preventDefault(), true)")
                page.mouse.click(viewport['width'] // 2, viewport['height'] // 2)
                page.wait_for_timeout(200)
                vitals = page.evaluate('() => window.__vitals')
            except Exception:
                # keep the pre-click snapshot; INP stays unavailable
                logger.debug('Click for INP failed for %s', url, exc_info=True)
        finally:
            browser.close()

    return {
        'lcp': vitals.get('lcp'),
        'cls': vitals.get('cls'),
        'inp': vitals.get('maxEventDuration') or None,
        'renderedWordCount': rendered_words,
        'accessibility': accessibility,
        'network': network,
    }
