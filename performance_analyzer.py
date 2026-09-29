import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from browser_metrics import measure_core_web_vitals
from pagespeed_insights import get_pagespeed_report
from geo_checks import run_geo_checks
from seo_checks import run_seo_checks

REQUEST_TIMEOUT = 10
SLOW_RESOURCE_THRESHOLD = 2.0
REQUEST_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (compatible; WebsitePerformanceAnalyzer/1.0)',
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


def analyze_website(url):
    response, content, ttfb, total_time = _timed_get(url)
    response.raise_for_status()
    soup = BeautifulSoup(content, 'html.parser')

    request_count = 1
    page_weight = len(content)
    total_weight = page_weight
    slow_resources = []

    for resource_url in _resource_urls(soup, url):
        try:
            _resource_response, resource_content, _resource_ttfb, resource_total_time = _timed_get(resource_url)
        except requests.RequestException:
            continue
        request_count += 1
        total_weight += len(resource_content)
        if resource_total_time > SLOW_RESOURCE_THRESHOLD:
            slow_resources.append({'url': resource_url, 'loadTime': resource_total_time})

    try:
        core_web_vitals = measure_core_web_vitals(url)
    except Exception:
        # Headless browser unavailable or the page failed to render there;
        # the requests-based metrics above are still valid on their own.
        core_web_vitals = {'lcp': None, 'cls': None, 'inp': None, 'renderedWordCount': None}

    try:
        pagespeed = get_pagespeed_report(url)
    except requests.RequestException as exc:
        # Distinct from get_pagespeed_report() returning None (no API key
        # configured) — this means the key IS set but the call itself failed.
        pagespeed = {'error': f'PageSpeed Insights request failed: {exc}'}

    seo = run_seo_checks(soup, response.url)
    geo = run_geo_checks(soup, response.url, response.headers, core_web_vitals['renderedWordCount'])

    return {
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
    }
