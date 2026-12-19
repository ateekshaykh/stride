from types import SimpleNamespace

import pytest
import requests
from bs4 import BeautifulSoup

import performance_analyzer as pa
from performance_analyzer import SiteBlockedError

REAL_PAGE = """<!doctype html><html><head><title>Acme Widgets</title>
<script>var x = "captcha";</script></head><body>
<h1>Widgets for everyone</h1>
<p>""" + 'We make fine widgets for homes and businesses. ' * 12 + """</p>
<a href="/a">One</a><a href="/b">Two</a><a href="/c">Three</a><a href="/d">Four</a>
</body></html>"""

EXAMPLE_COM_STYLE = """<!doctype html><html><head><title>Example Domain</title></head><body>
<p>This domain is for use in documentation examples without needing permission.
Avoid use in operations. It has no links or headings at all, only this short paragraph.</p>
</body></html>"""

CAPTCHA_PAGE = """<html><head><title>Robot check</title></head><body>
<p>Please complete the captcha to continue.</p></body></html>"""

REDIRECT_STUB = '<html><head><title>Redirecting to www.example.co.in</title></head><body></body></html>'

EMPTY_SHELL = '<html><head><title>App</title></head><body><div id="root"></div></body></html>'


def reason_for(html, status=200):
    response = SimpleNamespace(status_code=status, text=html)
    return pa._blocked_reason(response, BeautifulSoup(html, 'html.parser'))


@pytest.mark.parametrize('status', [401, 403, 429])
def test_refusal_statuses_are_blocks(status):
    assert f'HTTP {status}' in reason_for(REAL_PAGE, status)


def test_202_placeholder_is_a_block():
    assert '202' in reason_for('', 202)


def test_captcha_page_is_a_block():
    assert 'bot-check' in reason_for(CAPTCHA_PAGE)


@pytest.mark.parametrize('html', [REDIRECT_STUB, EMPTY_SHELL, ''])
def test_empty_pages_are_blocks(html):
    assert 'empty page' in reason_for(html)


@pytest.mark.parametrize('html', [REAL_PAGE, EXAMPLE_COM_STYLE])
def test_real_pages_are_not_blocks(html):
    # REAL_PAGE mentions "captcha" only inside a script and has plenty of content; the
    # example.com-style page is tiny but is genuinely a page.
    assert reason_for(html) is None


def test_visible_word_count_ignores_scripts_styles_and_title():
    soup = BeautifulSoup('<title>one two three</title><script>a b c d</script>'
                         '<style>e f</style><body><p>hello there world</p></body>', 'html.parser')
    assert pa._visible_word_count(soup) == 3


def test_site_blocked_error_is_a_request_exception_with_a_full_sentence():
    error = SiteBlockedError('the site refused automated access (HTTP 403)')
    assert isinstance(error, requests.RequestException)  # scheduled crawls already tolerate these
    assert error.reason == 'the site refused automated access (HTTP 403)'
    assert str(error).startswith('This site cannot be analyzed:')
    assert 'bot protection' in str(error)


# ---- the main fetch

def fake_response(status=200, html=REAL_PAGE):
    def raise_for_status():
        if status >= 400:
            raise requests.HTTPError(f'{status} error', response=SimpleNamespace(status_code=status))
    return SimpleNamespace(status_code=status, text=html, content=html.encode(), url='https://x.test/',
                           headers={}, raise_for_status=raise_for_status)


def test_main_fetch_timeout_becomes_a_block(monkeypatch):
    def timeout(url):
        raise requests.Timeout('slow')
    monkeypatch.setattr(pa, '_timed_get', timeout)
    with pytest.raises(SiteBlockedError) as excinfo:
        pa._analyze_directly('https://x.test/')
    assert 'did not respond' in excinfo.value.reason


def test_blocked_response_raises_before_any_analysis(monkeypatch):
    monkeypatch.setattr(pa, '_timed_get', lambda url: (fake_response(403, ''), b'', 0.1, 0.1))
    with pytest.raises(SiteBlockedError):
        pa._analyze_directly('https://x.test/')


def test_ordinary_404_is_an_http_error_not_a_block(monkeypatch):
    monkeypatch.setattr(pa, '_timed_get', lambda url: (fake_response(404, 'Not found'), b'Not found', 0.1, 0.1))
    with pytest.raises(requests.HTTPError):
        pa._analyze_directly('https://x.test/missing')


# ---- fallback orchestration

TRUSTED_REPORT = {
    'labTrusted': True,
    'fieldMetrics': {'lcp': 1300, 'cls': 0.02, 'inp': 90},
    'performanceScore': 61,
    'seoScore': 92,
    'seoChecks': [{'id': 'document-title', 'label': 'Title tag', 'status': 'pass', 'detail': 'Has a title'}],
    'lab': {'lcp': 3100.5, 'cls': 0.05, 'ttfbMs': 420, 'totalWeight': 2_500_000, 'requestCount': 88},
}
BLOCKED_REPORT = {
    'labTrusted': False, 'fieldMetrics': {'lcp': 1392, 'cls': 0.22, 'inp': 142},
    'performanceScore': None, 'seoScore': None, 'seoChecks': [], 'lab': {},
}


@pytest.fixture
def blocked_directly(monkeypatch):
    def raise_blocked(url, progress=None, judge_images=True):
        raise SiteBlockedError('the site refused automated access (HTTP 403)')
    monkeypatch.setattr(pa, '_analyze_directly', raise_blocked)


def test_block_propagates_without_allow_partial(blocked_directly, monkeypatch):
    monkeypatch.setattr(pa, 'get_partial_report', lambda url: pytest.fail('must not be called'))
    with pytest.raises(SiteBlockedError):
        pa.analyze_website('https://x.test/')


def test_full_result_is_returned_untouched(monkeypatch):
    monkeypatch.setattr(pa, '_analyze_directly', lambda url, progress=None, judge_images=True: {'ok': True})
    assert pa.analyze_website('https://x.test/', allow_partial=True) == {'ok': True}


def test_partial_result_from_trusted_report(blocked_directly, monkeypatch):
    monkeypatch.setattr(pa, 'get_partial_report', lambda url: TRUSTED_REPORT)
    result = pa.analyze_website('https://x.test/', allow_partial=True)

    assert result['partial']['reason'] == 'the site refused automated access (HTTP 403)'
    assert 'partial analysis' in result['partial']['message']
    assert result['pagespeed'] == {'performanceScore': 61, 'fieldMetrics': TRUSTED_REPORT['fieldMetrics']}
    assert result['seo'] == {'score': 92, 'checks': TRUSTED_REPORT['seoChecks']}
    assert result['geo'] == {'score': None, 'checks': []}
    assert result['coreWebVitals'] == {'lcp': 3100.5, 'cls': 0.05, 'inp': None, 'renderedWordCount': None}
    assert result['ttfb'] == pytest.approx(0.42)
    assert result['totalWeight'] == 2_500_000 and result['requestCount'] == 88
    # What only our own scanner can measure stays None / empty rather than being guessed.
    assert result['loadTime'] is None and result['pageWeight'] is None
    assert result['slowResources'] == [] and result['recommendations'] == []


def test_partial_result_with_only_real_user_data(blocked_directly, monkeypatch):
    monkeypatch.setattr(pa, 'get_partial_report', lambda url: BLOCKED_REPORT)
    result = pa.analyze_website('https://x.test/', allow_partial=True)
    assert 'Google was blocked too' in result['partial']['message']
    assert result['pagespeed']['performanceScore'] is None
    assert result['pagespeed']['fieldMetrics']['lcp'] == 1392
    assert result['seo']['score'] is None and result['seo']['checks'] == []
    assert result['ttfb'] is None and result['coreWebVitals']['lcp'] is None


def test_banner_wording_has_no_nested_parentheses(blocked_directly, monkeypatch):
    monkeypatch.setattr(pa, 'get_partial_report', lambda url: TRUSTED_REPORT)
    message = pa.analyze_website('https://x.test/', allow_partial=True)['partial']['message']
    assert '((' not in message and '))' not in message


@pytest.mark.parametrize('report', [
    None,                                                                       # no API key configured
    {**BLOCKED_REPORT, 'fieldMetrics': {}},                                     # Google blocked and no field data
])
def test_original_error_when_google_has_nothing_usable(blocked_directly, monkeypatch, report):
    monkeypatch.setattr(pa, 'get_partial_report', lambda url: report)
    with pytest.raises(SiteBlockedError):
        pa.analyze_website('https://x.test/', allow_partial=True)


def test_original_error_when_pagespeed_call_fails(blocked_directly, monkeypatch):
    def failing(url):
        raise requests.ConnectionError('down')
    monkeypatch.setattr(pa, 'get_partial_report', failing)
    with pytest.raises(SiteBlockedError):
        pa.analyze_website('https://x.test/', allow_partial=True)


# ---- PageSpeed error wording in the normal path

@pytest.mark.parametrize('error,expected', [
    (requests.Timeout('t'), 'timed out waiting for Google'),
    (requests.HTTPError('x', response=SimpleNamespace(status_code=429)), 'Google returned HTTP 429'),
    (requests.ConnectionError('c'), 'could not reach Google'),
])
def test_pagespeed_errors_are_readable(monkeypatch, error, expected):
    def failing(url):
        raise error
    monkeypatch.setattr(pa, 'get_pagespeed_report', failing)
    assert pa._pagespeed_or_error('https://x.test/') == {'error': expected}
