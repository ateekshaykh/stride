import os

import requests

API_URL = 'https://www.googleapis.com/pagespeedonline/v5/runPagespeed'
# A live mobile Lighthouse run routinely takes 30-60s, so a short timeout turns
# most real calls into false failures.
REQUEST_TIMEOUT = 90

# A global spend cap, set by limits.py (see PAGESPEED_CALLS_PER_DAY/_MONTH there); None means
# uncapped, which is also what every test here gets unless it sets this itself.
spend_ok = None

FIELD_METRIC_KEYS = {
    'LARGEST_CONTENTFUL_PAINT_MS': 'lcp',
    'CUMULATIVE_LAYOUT_SHIFT_SCORE': 'cls',
    'INTERACTION_TO_NEXT_PAINT': 'inp',
}

# Lighthouse SEO audits that map onto our check list: audit id -> label.
SEO_AUDIT_LABELS = {
    'is-on-https': 'HTTPS',
    'document-title': 'Title tag',
    'meta-description': 'Meta description',
    'canonical': 'Canonical tag',
    'viewport': 'Mobile viewport',
    'image-alt': 'Image alt text',
    'link-text': 'Link text',
    'crawlable-anchors': 'Crawlable links',
    'is-crawlable': 'Indexable',
    'robots-txt': 'robots.txt',
    'hreflang': 'hreflang',
}


def _run_pagespeed(url, categories, strategy='mobile'):
    """Runs PageSpeed Insights and returns the parsed response. Raises
    requests.RequestException on failure; the caller has already checked the key."""
    params = [('url', url), ('key', os.environ['PAGESPEED_API_KEY']), ('strategy', strategy)]
    params += [('category', category) for category in categories]
    response = requests.get(API_URL, params=params, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()


def _field_metrics(data):
    field_metrics = {}
    experience_metrics = data.get('loadingExperience', {}).get('metrics', {})
    for api_key_name, out_key in FIELD_METRIC_KEYS.items():
        metric = experience_metrics.get(api_key_name)
        if metric and 'percentile' in metric:
            value = metric['percentile']
            # The API reports CLS scaled by 100 (e.g. 3 means 0.03).
            field_metrics[out_key] = value / 100 if out_key == 'cls' else value
    return field_metrics


def _score_percent(category):
    score = (category or {}).get('score')
    return round(score * 100) if score is not None else None


def get_pagespeed_report(url, strategy='mobile'):
    """Calls Google PageSpeed Insights for a standardized performance score and
    real-user (CrUX) field data. Returns None if no API key is configured, or the
    module's spend cap (see `spend_ok` above) has been reached."""
    if not os.environ.get('PAGESPEED_API_KEY') or (spend_ok is not None and not spend_ok()):
        return None

    data = _run_pagespeed(url, ['performance'], strategy)
    categories = data.get('lighthouseResult', {}).get('categories', {})
    return {
        'performanceScore': _score_percent(categories.get('performance')),
        'fieldMetrics': _field_metrics(data),
    }


def _lighthouse_was_blocked(lighthouse):
    """True when Lighthouse itself got a block page. Its scores then describe the
    block page, not the site (a 403 page can score 99 for performance)."""
    warnings = ' '.join(lighthouse.get('runWarnings') or [])
    status_audit = lighthouse.get('audits', {}).get('http-status-code', {})
    return 'unable to reliably load' in warnings or status_audit.get('score') == 0


def _seo_checks_from_lighthouse(audits):
    checks = []
    for audit_id, label in SEO_AUDIT_LABELS.items():
        audit = audits.get(audit_id)
        score = audit.get('score') if audit else None
        if score is None:  # not applicable or needs manual review
            continue
        status = 'pass' if score == 1 else 'fail' if score == 0 else 'warn'
        checks.append({'id': audit_id, 'label': label, 'status': status, 'detail': audit.get('title', '')})
    return checks


def get_partial_report(url, strategy='mobile'):
    """Best-effort analysis for pages our own scanner cannot fetch, built from what
    Google's PageSpeed Insights can see. Returns None if no key is configured, or the
    module's spend cap (see `spend_ok` above) has been reached.
    Real-user (CrUX) data never depends on fetching the page; the lab numbers and
    SEO audits are only included when Lighthouse could load it."""
    if not os.environ.get('PAGESPEED_API_KEY') or (spend_ok is not None and not spend_ok()):
        return None

    data = _run_pagespeed(url, ['performance', 'seo'], strategy)
    lighthouse = data.get('lighthouseResult', {})
    categories = lighthouse.get('categories', {})
    audits = lighthouse.get('audits', {})
    lab_trusted = not _lighthouse_was_blocked(lighthouse)

    report = {
        'labTrusted': lab_trusted,
        'fieldMetrics': _field_metrics(data),
        'performanceScore': None,
        'seoScore': None,
        'seoChecks': [],
        'lab': {},
    }
    if not lab_trusted:
        return report

    report['performanceScore'] = _score_percent(categories.get('performance'))
    report['seoScore'] = _score_percent(categories.get('seo'))
    report['seoChecks'] = _seo_checks_from_lighthouse(audits)

    def numeric(audit_id):
        return audits.get(audit_id, {}).get('numericValue')

    requests_made = audits.get('network-requests', {}).get('details', {}).get('items')
    report['lab'] = {
        'lcp': numeric('largest-contentful-paint'),
        'cls': numeric('cumulative-layout-shift'),
        'ttfbMs': numeric('server-response-time'),
        'totalWeight': numeric('total-byte-weight'),
        'requestCount': len(requests_made) if requests_made is not None else None,
    }
    return report
