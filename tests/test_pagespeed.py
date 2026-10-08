import pytest

import pagespeed_insights as ps


def lighthouse(perf=0.66, seo=0.9, warnings=None, status_audit_score=None, **audits):
    base = {
        'largest-contentful-paint': {'numericValue': 4200.7, 'score': 0.3},
        'cumulative-layout-shift': {'numericValue': 0.12, 'score': 0.8},
        'server-response-time': {'numericValue': 300, 'score': 1},
        'total-byte-weight': {'numericValue': 3_000_000, 'score': 0.5},
        'network-requests': {'details': {'items': [{}, {}, {}]}},
        'document-title': {'score': 1, 'title': 'Document has a `<title>` element'},
        'meta-description': {'score': 0, 'title': 'Document does not have a meta description'},
        'image-alt': {'score': None, 'title': 'n/a'},
    }
    base.update(audits)
    if status_audit_score is not None:
        base['http-status-code'] = {'score': status_audit_score, 'displayValue': '403'}
    return {
        'runWarnings': warnings or [],
        'categories': {'performance': {'score': perf}, 'seo': {'score': seo}},
        'audits': base,
    }


def response(lh, field=None):
    return {'lighthouseResult': lh, 'loadingExperience': {'metrics': field or {}}}


FIELD = {
    'LARGEST_CONTENTFUL_PAINT_MS': {'percentile': 1392},
    'CUMULATIVE_LAYOUT_SHIFT_SCORE': {'percentile': 22},   # the API scales CLS by 100
    'INTERACTION_TO_NEXT_PAINT': {'percentile': 142},
    'FIRST_CONTENTFUL_PAINT_MS': {'percentile': 900},      # not one we report
}


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setenv('PAGESPEED_API_KEY', 'test-key')


def stub_run(monkeypatch, payload):
    calls = []

    def fake(url, categories, strategy='mobile'):
        calls.append((url, tuple(categories)))
        return payload

    monkeypatch.setattr(ps, '_run_pagespeed', fake)
    return calls


def test_no_key_means_not_configured(monkeypatch):
    monkeypatch.setenv('PAGESPEED_API_KEY', '')
    monkeypatch.setattr(ps, '_run_pagespeed', lambda *a, **k: pytest.fail('must not call Google'))
    assert ps.get_pagespeed_report('https://x.test/') is None
    assert ps.get_partial_report('https://x.test/') is None


# ---- the spend cap (app.py wires `ps.spend_ok` to its PageSpeed budget; see test_app_helpers.py)

@pytest.fixture(autouse=True)
def _reset_spend_ok(monkeypatch):
    # Whatever the test session's app.py import wired up, these tests want their own control.
    monkeypatch.setattr(ps, 'spend_ok', None)


def test_capped_spend_is_treated_like_no_key(with_key, monkeypatch):
    monkeypatch.setattr(ps, '_run_pagespeed', lambda *a, **k: pytest.fail('must not call Google'))
    monkeypatch.setattr(ps, 'spend_ok', lambda: False)
    assert ps.get_pagespeed_report('https://x.test/') is None
    assert ps.get_partial_report('https://x.test/') is None


def test_the_cap_allowing_it_still_calls_google(with_key, monkeypatch):
    calls = stub_run(monkeypatch, response(lighthouse()))
    monkeypatch.setattr(ps, 'spend_ok', lambda: True)
    assert ps.get_pagespeed_report('https://x.test/') is not None
    assert calls


def test_standard_report_scores_and_field_metrics(with_key, monkeypatch):
    calls = stub_run(monkeypatch, response(lighthouse(perf=0.666), FIELD))
    report = ps.get_pagespeed_report('https://x.test/')
    assert report == {'performanceScore': 67, 'fieldMetrics': {'lcp': 1392, 'cls': 0.22, 'inp': 142}}
    assert calls == [('https://x.test/', ('performance',))]  # the normal path stays performance-only


def test_missing_score_is_none(with_key, monkeypatch):
    stub_run(monkeypatch, response(lighthouse(perf=None)))
    assert ps.get_pagespeed_report('https://x.test/')['performanceScore'] is None


@pytest.mark.parametrize('warnings,status_score,blocked', [
    ([], None, False),
    (['Lighthouse was unable to reliably load the page you requested. (Status code: 403)'], None, True),
    ([], 0, True),                                                   # http-status-code audit failed
    ([], 1, False),
    (['The page may not be loading as expected because your test URL was redirected.'], None, False),
])
def test_detects_when_lighthouse_itself_was_blocked(warnings, status_score, blocked):
    lh = lighthouse(warnings=warnings, status_audit_score=status_score)
    assert ps._lighthouse_was_blocked(lh) is blocked


def test_partial_report_trusts_lab_data_when_page_loaded(with_key, monkeypatch):
    calls = stub_run(monkeypatch, response(lighthouse(), FIELD))
    report = ps.get_partial_report('https://x.test/')
    assert calls == [('https://x.test/', ('performance', 'seo'))]
    assert report['labTrusted'] is True
    assert report['performanceScore'] == 66 and report['seoScore'] == 90
    assert report['lab'] == {'lcp': 4200.7, 'cls': 0.12, 'ttfbMs': 300, 'totalWeight': 3_000_000, 'requestCount': 3}
    assert report['fieldMetrics'] == {'lcp': 1392, 'cls': 0.22, 'inp': 142}


def test_partial_report_discards_lab_data_when_google_was_blocked(with_key, monkeypatch):
    # A block page can score well (Stack Overflow's 403 page scored 99), so scores must not leak.
    blocked = lighthouse(perf=0.99, seo=0.4, status_audit_score=0,
                         warnings=['Lighthouse was unable to reliably load the page you requested.'])
    stub_run(monkeypatch, response(blocked, FIELD))
    report = ps.get_partial_report('https://x.test/')
    assert report['labTrusted'] is False
    assert report['performanceScore'] is None and report['seoScore'] is None
    assert report['seoChecks'] == [] and report['lab'] == {}
    assert report['fieldMetrics']['lcp'] == 1392  # real-user data never depends on fetching the page


def test_seo_checks_map_audit_results():
    audits = lighthouse()['audits']
    audits['viewport'] = {'score': 0.5, 'title': 'Viewport is partly set'}
    checks = {c['id']: c for c in ps._seo_checks_from_lighthouse(audits)}
    assert checks['document-title'] == {
        'id': 'document-title', 'label': 'Title tag', 'status': 'pass', 'detail': 'Document has a `<title>` element'}
    assert checks['meta-description']['status'] == 'fail'
    assert checks['viewport']['status'] == 'warn'
    assert 'image-alt' not in checks      # not applicable (score None) is skipped, not reported as a failure
    assert 'canonical' not in checks      # absent audits are skipped


def test_unknown_request_count_is_none(with_key, monkeypatch):
    lh = lighthouse()
    del lh['audits']['network-requests']
    stub_run(monkeypatch, response(lh))
    assert ps.get_partial_report('https://x.test/')['lab']['requestCount'] is None
