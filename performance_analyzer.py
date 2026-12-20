import logging
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import alt_link_checks
import fixes
import page_problem
import qa_checks
import url_safety  # noqa: F401  (installs the connection guard before any fetch)
from a11y_checks import run_a11y_checks
from browser_metrics import BrowserNotInstalledError, measure_core_web_vitals
from content_checks import judge_page
from geo_checks import run_geo_checks
from pagespeed_insights import get_pagespeed_report, get_partial_report
from seo_checks import run_seo_checks
from tech_detect import detect_technologies

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 10
SLOW_RESOURCE_THRESHOLD = 2.0
RESOURCE_WORKERS = 6
BLOCKED_STATUSES = (401, 403, 429)
REQUEST_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (compatible; Stride/1.0)',
}
RESOURCE_TAGS = {
    'img': 'src',
    'script': 'src',
    'link': 'href',
    'iframe': 'src',
}


def _resource_urls(soup, base_url):
    for tag_name, attr in RESOURCE_TAGS.items():
        for tag in soup.find_all(tag_name):
            if tag_name == 'link' and tag.get('rel') != ['stylesheet']:
                continue
            value = tag.get(attr)
            if value:
                yield urljoin(base_url, value)


def _timed_get(url):
    """Fetch a URL, measuring time-to-first-byte and total download time separately."""
    start = time.monotonic()
    response = requests.get(url, timeout=REQUEST_TIMEOUT, stream=True, headers=REQUEST_HEADERS)
    ttfb = time.monotonic() - start
    content = response.content  # forces the full body to download
    total_time = time.monotonic() - start
    return response, content, ttfb, total_time


def _header_summary(headers):
    return {
        'cacheControl': headers.get('Cache-Control'),
        'etag': headers.get('ETag'),
        'contentEncoding': headers.get('Content-Encoding'),
    }


class SiteBlockedError(requests.RequestException):
    """The site answered, but with a block, challenge or empty page instead of its content.
    A RequestException so callers that already tolerate failed fetches tolerate this too."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason

    def __str__(self):
        return (f'This site cannot be analyzed: {self.reason}. '
                'It most likely uses bot protection that blocks automated scanners.')


CHALLENGE_MARKERS = (
    'captcha', 'verify you are human', 'are you a human', 'access denied',
    'unusual traffic', 'attention required', 'just a moment', 'enable javascript and cookies', 'client challenge',
    'verifying your browser',
)


def _visible_word_count(soup):
    return sum(len(text.split()) for text in soup.find_all(string=True)
               if text.parent.name not in ('script', 'style', 'noscript', 'title'))


def _blocked_reason(response, soup):
    """Why this response is not the real page, or None if it looks genuine. A 200 is not
    proof: bot walls often answer 200/202 with a challenge or an empty stub."""
    status = response.status_code
    if status in BLOCKED_STATUSES:
        return f'the site refused automated access (HTTP {status})'
    if status == 202:
        return 'the site answered with a "please wait" placeholder (HTTP 202) instead of the page'

    link_count = len(soup.find_all('a'))
    has_headings = bool(soup.find(['h1', 'h2', 'h3']))
    word_count = _visible_word_count(soup)
    text = response.text.lower()

    if any(marker in text for marker in CHALLENGE_MARKERS) and link_count < 3 and word_count < 100:
        return 'the site returned a bot-check (captcha/challenge) page instead of its content'
    if link_count == 0 and not has_headings and word_count < 10:
        return 'the site returned an empty page (a bot challenge, a redirect stub or a client-rendered shell)'
    return None


def _fetch_resource(resource_url):
    try:
        _response, content, _ttfb, total_time = _timed_get(resource_url)
    except requests.RequestException:
        return None
    return resource_url, len(content), total_time, content


def _pagespeed_or_error(url):
    try:
        return get_pagespeed_report(url)
    except requests.RequestException as exc:
        # Distinct from get_pagespeed_report() returning None (no API key
        # configured) — this means the key IS set but the call itself failed.
        if isinstance(exc, requests.Timeout):
            reason = 'timed out waiting for Google'
        elif isinstance(exc, requests.HTTPError) and exc.response is not None:
            reason = f'Google returned HTTP {exc.response.status_code}'
        else:
            reason = 'could not reach Google'
        return {'error': reason}


def _report(progress, stage):
    """Tells the caller which stage is running. Progress is a nicety, so it can never break an analysis."""
    if progress:
        try:
            progress(stage)
        except Exception:
            logger.debug('Progress callback failed', exc_info=True)


def _analyze_directly(url, progress=None, judge_images=True):
    _report(progress, 'Fetching the page')
    try:
        response, content, ttfb, total_time = _timed_get(url)
    except requests.Timeout as exc:
        raise SiteBlockedError('the site did not respond to our scanner in time') from exc
    if response.status_code not in BLOCKED_STATUSES and response.status_code != 202:
        response.raise_for_status()  # a real 404/500 is a plain error, not a block
    soup = BeautifulSoup(content, 'html.parser')
    blocked = _blocked_reason(response, soup)
    if blocked:
        raise SiteBlockedError(blocked)

    # PageSpeed runs on Google's servers and takes 30-60s, so it overlaps the local work.
    # (It stays off the local measurements, which would be skewed by sharing bandwidth.)
    pagespeed_pool = ThreadPoolExecutor(max_workers=1)
    pagespeed_future = pagespeed_pool.submit(_pagespeed_or_error, url)

    request_count = 1
    page_weight = len(content)
    total_weight = page_weight
    slow_resources = []

    # Parallel fetching is fast, but concurrent downloads share bandwidth and inflate each
    # other's timings. So the parallel pass only supplies counts and weight; anything that
    # looked slow is re-timed on its own before it is reported.
    resource_urls = list(dict.fromkeys(_resource_urls(soup, url)))
    _report(progress, f'Downloading {len(resource_urls)} page resources')
    suspects = []
    # the images whose alt text will be judged are kept, so that they are not downloaded twice
    wanted = {address for address, _alt in alt_link_checks.candidates(soup, response.url)[:alt_link_checks.MAX_TRIES]}
    images = {}
    with ThreadPoolExecutor(max_workers=RESOURCE_WORKERS) as pool:
        for fetched in pool.map(_fetch_resource, resource_urls):
            if fetched is None:
                continue
            resource_url, size, resource_total_time, *body = fetched
            if body and resource_url in wanted and size <= alt_link_checks.MAX_IMAGE_BYTES:
                images[resource_url] = body[0]
            request_count += 1
            total_weight += size
            if resource_total_time > SLOW_RESOURCE_THRESHOLD:
                suspects.append(resource_url)

    if suspects:
        _report(progress, f'Re-timing {len(suspects)} slow-looking resources one at a time')
    for resource_url in suspects:
        retimed = _fetch_resource(resource_url)
        if retimed and retimed[2] > SLOW_RESOURCE_THRESHOLD:
            slow_resources.append({'url': resource_url, 'loadTime': retimed[2]})

    _report(progress, 'Measuring Core Web Vitals in a headless browser')
    try:
        core_web_vitals = measure_core_web_vitals(url)
    except BrowserNotInstalledError as exc:
        logger.warning('%s', exc)
        core_web_vitals = {'lcp': None, 'cls': None, 'inp': None, 'renderedWordCount': None,
                           'unavailableReason': str(exc)}
    except Exception:
        # The page failed to render in the headless browser; the requests-based
        # metrics above are still valid on their own.
        logger.warning('Core Web Vitals measurement failed for %s', url, exc_info=True)
        core_web_vitals = {'lcp': None, 'cls': None, 'inp': None, 'renderedWordCount': None}

    network = core_web_vitals.pop('network', None)

    a11y = None
    try:
        a11y = run_a11y_checks(core_web_vitals.pop('accessibility', None))
    except Exception:
        logger.warning('Shaping the accessibility audit failed for %s', url, exc_info=True)

    _report(progress, 'Running SEO and AI-readiness checks, including link health')
    seo = run_seo_checks(soup, response.url)
    direct_answer, content = None, None
    try:
        direct_answer, content = judge_page(soup)
    except Exception:
        logger.warning('The content checks failed for %s', url, exc_info=True)
    problem = None
    try:
        problem = page_problem.check(soup, _visible_word_count(soup))
    except Exception:
        logger.warning('Checking what kind of response %s gave failed', url, exc_info=True)
    answers = None
    if judge_images:  # advice that only the report shows, so not asked for a caller that keeps only the scores
        try:
            answers = qa_checks.advice_check(soup)
        except Exception:
            logger.warning('Judging the question headings of %s failed', url, exc_info=True)
    try:
        wording = alt_link_checks.run_checks(soup, response.url, images, judge_images)
    except Exception:
        logger.warning('The link and alt text checks failed for %s', url, exc_info=True)
        wording = []
    wording = ([answers] if answers else []) + wording
    if wording:  # counted by code, these are there with or without Jev
        content = content or {'pageType': None, 'checks': []}
        content = {**content, 'checks': [*content['checks'], *wording]}
    page_type = (content or {}).get('scoredType')
    geo = run_geo_checks(soup, response.url, response.headers, core_web_vitals['renderedWordCount'], direct_answer, page_type)
    technology = []
    try:
        technology = detect_technologies(soup, content, response.headers)
    except Exception:
        logger.warning('Detecting the technology failed for %s', url, exc_info=True)
    # copy-ready fixes for what failed, with a note on where they go in the site's own tools
    fixes.attach_snippets(seo['checks'] + geo['checks'], soup, response.url, [t['name'] for t in technology], page_type)
    if not pagespeed_future.done():
        _report(progress, 'Waiting for Google PageSpeed Insights')
    pagespeed = pagespeed_future.result()
    pagespeed_pool.shutdown()

    return {
        **({'pageProblem': problem} if problem else {}),
        'loadTime': total_time,
        'ttfb': ttfb,
        'pageWeight': page_weight,
        'totalWeight': total_weight,
        'requestCount': request_count,
        'headers': _header_summary(response.headers),
        'slowResources': slow_resources,
        'coreWebVitals': core_web_vitals,
        'pagespeed': pagespeed,
        'seo': seo,
        'geo': geo,
        'content': content,
        'a11y': a11y,
        'network': network,
        'technology': technology,
    }


def _partial_result(blocked_reason, report):
    """Shapes a PageSpeed-only report like a full result so the rest of the app can render it.
    Anything our own scanner would have measured is None rather than guessed."""
    lab = report['lab']
    trusted = report['labTrusted']
    if trusted:
        note = (f'Our scanner was blocked: {blocked_reason}. This is a partial analysis built from '
                "Google PageSpeed Insights. Content checks (GEO/AEO, headings, structured data) and "
                'AI recommendations need the page itself and are unavailable.')
    else:
        note = (f'Our scanner was blocked: {blocked_reason}. Google was blocked too, so only '
                'real-user Core Web Vitals (collected from actual visitors) are available.')

    ttfb_ms = lab.get('ttfbMs')
    return {
        'partial': {'reason': blocked_reason, 'message': note},
        'loadTime': None,
        'ttfb': ttfb_ms / 1000 if ttfb_ms is not None else None,
        'pageWeight': None,
        'totalWeight': lab.get('totalWeight'),
        'requestCount': lab.get('requestCount'),
        'headers': {},
        'slowResources': [],
        'coreWebVitals': {'lcp': lab.get('lcp'), 'cls': lab.get('cls'), 'inp': None, 'renderedWordCount': None},
        'pagespeed': {'performanceScore': report['performanceScore'], 'fieldMetrics': report['fieldMetrics']},
        'seo': {'score': report['seoScore'], 'checks': report['seoChecks']},
        'geo': {'score': None, 'checks': []},
        'recommendations': [],
    }


def analyze_website(url, allow_partial=False, progress=None, judge_images=True):
    """Full analysis. With allow_partial, a site that blocks our scanner falls back to a
    reduced result from PageSpeed Insights (marked by a 'partial' key) when that is possible;
    otherwise the original SiteBlockedError propagates. `progress`, if given, is called with a
    short description of each stage as it starts. Without `judge_images`, for a caller that keeps only the scores, no image is
    sent to be judged and no advice on question headings is asked for."""
    try:
        return _analyze_directly(url, progress, judge_images)
    except SiteBlockedError as blocked:
        if not allow_partial:
            raise
        error = blocked

    _report(progress, 'The site blocked our scanner, so asking Google PageSpeed Insights instead')
    try:
        report = get_partial_report(url)
    except requests.RequestException:
        report = None
    if report is None or not (report['labTrusted'] or report['fieldMetrics']):
        raise error  # nothing usable from Google either
    return _partial_result(error.reason, report)
