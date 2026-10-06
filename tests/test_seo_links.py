from types import SimpleNamespace

import pytest
import requests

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
    (500, True), (502, True), (503, True),
    # Bot rejections: the link works for real visitors, so it is not reported as broken.
    (401, False), (403, False), (419, False), (429, False), (999, False),
])
def test_status_classification(monkeypatch, status, broken):
    stub(monkeypatch, status)
    assert seo_checks._link_is_broken('https://x.test/') is broken


@pytest.mark.parametrize('head_status', [403, 405, 501])
def test_falls_back_to_get_when_head_is_refused(monkeypatch, head_status):
    stub(monkeypatch, head_status, get=200)
    assert seo_checks._link_is_broken('https://x.test/') is False


def test_get_fallback_can_still_find_a_missing_page(monkeypatch):
    stub(monkeypatch, 405, get=404)
    assert seo_checks._link_is_broken('https://x.test/') is True


def test_connection_failure_counts_as_broken(monkeypatch):
    stub(monkeypatch, requests.ConnectionError('dns failure'))
    assert seo_checks._link_is_broken('https://gone.test/') is True


def test_timeout_counts_as_broken(monkeypatch):
    stub(monkeypatch, requests.Timeout('slow'))
    assert seo_checks._link_is_broken('https://slow.test/') is True
