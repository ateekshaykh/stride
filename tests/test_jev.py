"""The Jev call behind the "Direct-answer content" check: what is sent, how its probability becomes a status, and that the
word count takes over whenever Jev cannot answer."""
import pytest
import requests
from bs4 import BeautifulSoup

import geo_checks
import jev
from seo_checks import FAIL, PASS, WARN

# 35 words: the word count alone passes this, so a different result below can only come from Jev.
PAGE = f'<title>Joe\'s Plumbing</title><main><p>{"word " * 35}</p></main>'


class Reply:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError('refused', response=self)

    def json(self):
        return self.body


def answer(probability):
    return Reply({'answers': {'direct_answer': {'type': 'noul', 'noul': probability}}})


@pytest.fixture
def calls(monkeypatch):
    """A configured Jev whose HTTP calls are recorded; set calls.reply to what it should answer."""
    class Calls(list):
        reply = answer(0.9)

    made = Calls()

    def post(url, **kwargs):
        made.append((url, kwargs))
        if isinstance(made.reply, Exception):
            raise made.reply
        return made.reply

    monkeypatch.setenv('TYPESAFE_API_KEY', 'ts-test')
    monkeypatch.setattr(jev.requests, 'post', post)
    monkeypatch.setattr(jev, 'spend_ok', None)
    return made


def check(html=PAGE):
    return geo_checks._check_direct_answer(BeautifulSoup(html, 'html.parser'))


def test_the_title_and_opening_paragraphs_are_sent(calls):
    check()
    url, kwargs = calls[0]
    assert url == jev.URL
    assert kwargs['headers'] == {'Authorization': 'Bearer ts-test'}
    assert kwargs['timeout'] == jev.TIMEOUT_SECONDS
    assert kwargs['json']['model'] == jev.DEFAULT_MODEL
    assert kwargs['json']['state']['title'] == "Joe's Plumbing"
    assert kwargs['json']['state']['opening_paragraphs'] == [('word ' * 35).strip()]
    assert kwargs['json']['questions']['direct_answer']['type'] == 'noul'


@pytest.mark.parametrize(('probability', 'status'), [(0.97, PASS), (0.7, PASS), (0.5, WARN), (0.3, FAIL), (0.02, FAIL)])
def test_the_probability_decides_the_status(calls, probability, status):
    calls.reply = answer(probability)
    result = check()
    assert result['status'] == status
    assert f'{round(probability * 100)}% likely' in result['detail']


@pytest.mark.parametrize('reply', [
    requests.ConnectionError(),
    Reply({}, status=429),
    Reply({'answers': {}}),
    Reply(None),
    answer('high'),
    answer(7),
])
def test_an_unusable_reply_falls_back_to_the_word_count(calls, reply):
    calls.reply = reply
    result = check()
    assert result['status'] == PASS and '(heuristic)' in result['detail']


def test_nothing_is_sent_without_a_key(calls, monkeypatch):
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    assert '(heuristic)' in check()['detail']
    assert not calls


def test_nothing_is_sent_once_the_spend_cap_is_reached(calls, monkeypatch):
    monkeypatch.setattr(jev, 'spend_ok', lambda: False)
    assert '(heuristic)' in check()['detail']
    assert not calls


def test_nothing_is_sent_for_a_page_with_no_substantial_paragraphs(calls):
    assert check('<p>short</p>')['status'] == FAIL
    assert not calls


@pytest.mark.parametrize(('per_day', 'per_month'), [(2, 0), (0, 2)])
def test_the_configured_limits_stop_calls(app_ctx, calls, monkeypatch, per_day, per_month):
    import limits
    monkeypatch.setattr(app_ctx.config, 'TYPESAFE_CALLS_PER_DAY', per_day)
    monkeypatch.setattr(app_ctx.config, 'TYPESAFE_CALLS_PER_MONTH', per_month)
    monkeypatch.setattr(jev, 'spend_ok', limits._jev_budget_ok)
    for _ in range(3):
        check()
    assert len(calls) == 2
    assert '(heuristic)' in check()['detail']
