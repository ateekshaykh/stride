"""The Jev client: what is sent, how answers are read, and that any failure or cap means "no answer" rather than an
error. What the app asks and does with the answers is in test_content_checks.py."""
import pytest
import requests

import jev
from tests.helpers import FakeJevReply

QUESTIONS = {'q': jev.noul('Is it?')}


@pytest.fixture
def calls(fake_jev):
    fake_jev.answers = {'q': {'type': 'noul', 'noul': 0.9}}
    return fake_jev


def test_the_state_and_every_question_go_in_one_request(calls):
    questions = {'q': jev.noul('Is it?'), 'kind': jev.choice('Which?', {'a': 'the first', 'b': 'the second'})}
    jev.ask({'title': 'T'}, questions)
    [(url, kwargs)] = calls
    assert url == jev.URL
    assert kwargs['headers'] == {'Authorization': 'Bearer ts-test'}
    assert kwargs['timeout'] == jev.TIMEOUT_SECONDS
    assert kwargs['json'] == {'model': jev.DEFAULT_MODEL, 'state': {'title': 'T'}, 'questions': questions}
    assert questions['kind'] == {'type': 'choice', 'instructions': 'Which?',
                                 'criteria': {'a': 'the first', 'b': 'the second'}}


def test_the_model_can_be_overridden(calls, monkeypatch):
    monkeypatch.setenv('JEV_MODEL', 'jev-9')
    jev.ask({}, QUESTIONS)
    assert calls[0][1]['json']['model'] == 'jev-9'


def test_the_answers_come_back_by_name(calls):
    assert jev.probability(jev.ask({}, QUESTIONS), 'q') == 0.9


@pytest.mark.parametrize('reply', [
    requests.ConnectionError(),
    FakeJevReply({}, status=429),
    FakeJevReply({}),
    FakeJevReply(None),
    FakeJevReply({'answers': ['not a mapping']}),
])
def test_a_failed_or_unreadable_reply_is_no_answer(calls, reply):
    calls.reply = reply
    assert jev.ask({}, QUESTIONS) is None


@pytest.mark.parametrize('value', ['high', 7, -0.1, True, None])
def test_a_probability_that_is_not_one_is_ignored(value):
    assert jev.probability({'q': {'noul': value}}, 'q') is None


@pytest.mark.parametrize('answers', [None, {}, {'q': 'yes'}])
def test_a_missing_answer_is_ignored(answers):
    assert jev.probability(answers, 'q') is None
    assert jev.picked(answers, 'q') is None


def test_a_pick_comes_with_its_probability():
    assert jev.picked({'kind': {'choice': 'a', 'probabilities': {'a': 0.8, 'b': 0.2}}}, 'kind') == ('a', 0.8)
    assert jev.picked({'kind': {'choice': 'c', 'probabilities': {'a': 0.8}}}, 'kind') is None
    assert jev.picked({'kind': {'choice': 'a'}}, 'kind') is None


def test_nothing_is_sent_without_a_key(calls, monkeypatch):
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    assert jev.ask({}, QUESTIONS) is None
    assert not calls


def test_nothing_is_sent_once_the_spend_cap_is_reached(calls, monkeypatch):
    monkeypatch.setattr(jev, 'spend_ok', lambda: False)
    assert jev.ask({}, QUESTIONS) is None
    assert not calls


@pytest.mark.parametrize(('per_day', 'per_month'), [(2, 0), (0, 2)])
def test_the_configured_limits_stop_calls(app_ctx, calls, monkeypatch, per_day, per_month):
    import limits
    monkeypatch.setattr(app_ctx.config, 'TYPESAFE_CALLS_PER_DAY', per_day)
    monkeypatch.setattr(app_ctx.config, 'TYPESAFE_CALLS_PER_MONTH', per_month)
    monkeypatch.setattr(jev, 'spend_ok', limits._jev_budget_ok)
    for _ in range(3):
        jev.ask({}, QUESTIONS)
    assert len(calls) == 2
