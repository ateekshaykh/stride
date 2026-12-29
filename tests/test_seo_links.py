from types import SimpleNamespace
from urllib.parse import urljoin

import pytest
import requests
from bs4 import BeautifulSoup

import seo_checks


def stub(monkeypatch, head, get=None):
    """head/get are a status code, or an exception to raise."""
    def respond(outcome):
        def call(url, **kwargs):
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(status_code=outcome)
        return call

    monkeypatch.setattr(seo_checks.requests, 'head', respond(head))
    monkeypatch.setattr(seo_checks.requests, 'get', respond(get if get is not None else head))


@pytest.mark.parametrize('status,broken', [
    (200, False), (204, False), (301, False),
    (404, True), (410, True),
    (500, True), (502, True),
    (503, None),  # left to the caller: see the tests of a site that says it is busy
    # Bot rejections: the link works for real visitors, so it is not reported as broken.
    (401, False), (403, False), (419, False), (429, False), (999, False),
])
def test_status_classification(monkeypatch, status, broken):
    stub(monkeypatch, status)
    assert seo_checks._link_is_broken('https://x.test/') is broken


@pytest.mark.parametrize('head_status', [403, 404, 405, 410, 500, 501, 503])
def test_falls_back_to_get_when_head_is_refused(monkeypatch, head_status):
    stub(monkeypatch, head_status, get=200)
    assert seo_checks._link_is_broken('https://x.test/') is False


def test_get_fallback_can_still_find_a_missing_page(monkeypatch):
    stub(monkeypatch, 405, get=404)
    assert seo_checks._link_is_broken('https://x.test/') is True


def test_connection_failure_counts_as_broken(monkeypatch):
    stub(monkeypatch, requests.ConnectionError('dns failure'))
    assert seo_checks._link_is_broken('https://gone.test/') is True


@pytest.mark.parametrize('error', [requests.ReadTimeout('slow'), requests.ConnectTimeout('slow')])
def test_no_answer_in_time_is_left_to_the_caller(monkeypatch, error):
    stub(monkeypatch, error)  # see the tests of a site that says it is busy, which is treated the same
    assert seo_checks._link_is_broken('https://slow.test/') is None


PAGE = 'https://shop.example/page'


def check(monkeypatch, hrefs, verdicts=None, page=PAGE):
    """(the link check of a page with these links, what was asked). `verdicts` is by address; the rest work."""
    asked = []

    def verdict(url):
        asked.append(url)
        return (verdicts or {}).get(url, False)

    monkeypatch.setattr(seo_checks, '_link_is_broken', verdict)
    html = ''.join(f'<a href="{href}">a link</a>' for href in hrefs)
    return seo_checks._check_links(BeautifulSoup(html, 'html.parser'), page), sorted(asked)


@pytest.mark.parametrize('href,also', [
    ('/busy', []),                                                      # the page's own site, which has just answered
    ('https://other.example/busy', ['https://other.example/fine']),     # a site that answers another link
])
def test_a_503_from_a_site_that_is_answering_is_not_a_broken_link(monkeypatch, href, also):
    busy = urljoin(PAGE, href)
    result, _ = check(monkeypatch, [href, *also], {busy: None})
    assert result['status'] == 'pass'


def test_a_503_from_a_site_that_answers_nothing_else_is_a_broken_link(monkeypatch):
    down = 'https://down.example/a'
    result, _ = check(monkeypatch, [down, '/fine'], {down: None})
    assert result['status'] == 'fail' and down in result['detail']


@pytest.mark.parametrize('href', [
    'http://127.0.0.1:5000/', 'http://localhost:8000/polls/', 'http://app.localhost/', 'http://printer.local/',
    'http://192.168.0.1/', 'http://[::1]:3000/', '/cdn-cgi/l/email-protection#6f1c1a1f',
])
def test_a_link_nobody_else_could_follow_is_left_out(monkeypatch, href):
    result, asked = check(monkeypatch, [href, '/fine'])
    assert asked == ['https://shop.example/fine'] and result['detail'].startswith('1 of 1 links checked')


def test_a_local_site_still_has_its_own_links_checked(monkeypatch):
    _, asked = check(monkeypatch, ['/about'], page='http://localhost:5000/')
    assert asked == ['http://localhost:5000/about']
