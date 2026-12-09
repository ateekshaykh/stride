"""When OpenAI cannot or will not answer, the app says so instead of showing something that looks like "all clear"."""
import json
import logging
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest

import agent
from tests.helpers import full_result

ANALYSIS = {
    'ttfb': 0.3, 'loadTime': 1.2, 'pageWeight': 1000, 'totalWeight': 5000, 'requestCount': 4,
    'coreWebVitals': {'lcp': 2000}, 'pagespeed': {'performanceScore': 80}, 'slowResources': [],
    'seo': {'score': 70, 'checks': [{'id': 'title', 'label': 'Title', 'status': 'fail'}]},
    'geo': {'score': 60, 'checks': []},
}


class OpenAIError(Exception):
    """Shaped like openai's API errors: a status code and an error code."""

    def __init__(self, message, status_code=429, code='insufficient_quota'):
        super().__init__(message)
        self.status_code, self.code = status_code, code


def reply(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))])


@pytest.fixture
def openai(monkeypatch):
    """A stand-in client that returns (or raises) what the test queues, with the spending cap open."""
    box = SimpleNamespace(outcome=None, calls=0)

    def create(**kwargs):
        box.calls += 1
        if isinstance(box.outcome, Exception):
            raise box.outcome
        return box.outcome
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(agent, '_get_client', lambda: client)
    monkeypatch.setattr(agent, '_spend_allowed', lambda: True)
    return box


# ---- recommendations

def test_a_working_call_leaves_no_reason_and_an_empty_answer_is_a_real_all_clear(openai):
    openai.outcome = reply(json.dumps({'recommendations': []}))
    assert agent.generate_recommendations('u', ANALYSIS) == [] and agent.last_status() is None


def test_no_key_is_reported_as_not_configured(monkeypatch):
    monkeypatch.setattr(agent, '_get_client', lambda: None)
    assert agent.generate_recommendations('u', ANALYSIS) is None and agent.last_status() == agent.NOT_CONFIGURED


def test_the_spending_cap_is_reported_as_such_and_no_request_is_made(openai, monkeypatch):
    monkeypatch.setattr(agent, '_spend_allowed', lambda: False)
    assert agent.generate_recommendations('u', ANALYSIS) is None and agent.last_status() == agent.SPEND_CAP and openai.calls == 0


@pytest.mark.parametrize('failure', [
    OpenAIError('You have no credits remaining.'), OpenAIError('Rate limit reached', 429, 'rate_limit_exceeded'),
    OpenAIError('Incorrect API key provided: sk-proj-***abc', 401, 'invalid_api_key'), OpenAIError('Bad gateway', 502, None),
    ConnectionError('network down'), TimeoutError('slow')])
def test_a_refused_or_failed_request_is_reported_as_unavailable(openai, failure):
    openai.outcome = failure
    assert agent.generate_recommendations('u', ANALYSIS) is None and agent.last_status() == agent.UNAVAILABLE


@pytest.mark.parametrize('content', [None, '', 'this is not json', '[1, 2'])
def test_an_empty_or_unreadable_reply_is_unavailable_too(openai, content):
    openai.outcome = reply(content)
    assert agent.generate_recommendations('u', ANALYSIS) is None and agent.last_status() == agent.UNAVAILABLE


def test_the_log_names_the_cause_for_the_operator_but_never_the_message(openai, caplog):
    openai.outcome = OpenAIError('Incorrect API key provided: sk-proj-***abc', 401, 'invalid_api_key')
    with caplog.at_level(logging.WARNING, logger='agent'):
        agent.generate_recommendations('u', ANALYSIS)
    assert 'OpenAIError status=401 code=invalid_api_key' in caplog.text
    assert 'sk-proj' not in caplog.text and 'Incorrect API key' not in caplog.text


def test_a_failure_does_not_stick_to_the_next_call(openai):
    openai.outcome = OpenAIError('no credits')
    agent.generate_recommendations('u', ANALYSIS)
    assert agent.last_status() == agent.UNAVAILABLE
    openai.outcome = reply(json.dumps({'recommendations': []}))
    agent.generate_recommendations('u', ANALYSIS)
    assert agent.last_status() is None


def test_each_thread_has_its_own_reason(openai):
    openai.outcome = OpenAIError('no credits')
    agent.generate_recommendations('u', ANALYSIS)
    seen = []
    thread = threading.Thread(target=lambda: seen.append(agent.last_status()))
    thread.start()
    thread.join()
    assert seen == [None] and agent.last_status() == agent.UNAVAILABLE


# ---- the comparison and the chat

def test_the_comparison_reports_why_it_has_no_text(openai, monkeypatch):
    openai.outcome = reply('The first site leads.')
    assert agent.compare_websites([{}, {}]) == 'The first site leads.' and agent.last_status() is None
    openai.outcome = OpenAIError('no credits')
    assert agent.compare_websites([{}, {}]) is None and agent.last_status() == agent.UNAVAILABLE
    openai.outcome = reply('')
    assert agent.compare_websites([{}, {}]) is None and agent.last_status() == agent.UNAVAILABLE
    monkeypatch.setattr(agent, '_spend_allowed', lambda: False)
    assert agent.compare_websites([{}, {}]) is None and agent.last_status() == agent.SPEND_CAP
    monkeypatch.setattr(agent, '_get_client', lambda: None)
    assert agent.compare_websites([{}, {}]) is None and agent.last_status() == agent.NOT_CONFIGURED


def test_a_chat_failure_says_unavailable_and_keeps_the_real_cause_out_of_the_reply(openai):
    openai.outcome = OpenAIError('You exceeded your current quota, please check your plan and billing details.')
    answer = agent.answer_question('How is my site?', {})
    assert 'unavailable' in answer and 'quota' not in answer and 'billing' not in answer


# ---- stored with the report

@pytest.fixture
def advisor(app_ctx, monkeypatch):
    def run(outcome):
        if isinstance(outcome, Exception):
            monkeypatch.setattr(agent, '_get_client', lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
                create=lambda **kw: (_ for _ in ()).throw(outcome)))))
        else:
            monkeypatch.setattr(agent, '_get_client', lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
                create=lambda **kw: outcome))))
        monkeypatch.setattr(agent, '_spend_allowed', lambda: True)
        result = full_result()
        site, recommendations = app_ctx._persist_analysis('https://example.com/', result)
        return result, recommendations
    return run


def test_the_reason_is_saved_in_the_result_so_the_report_can_say_it(advisor):
    result, recs = advisor(OpenAIError('no credits'))
    assert recs == [] and result['recommendationsStatus'] == 'unavailable'
    result, recs = advisor(reply(json.dumps({'recommendations': []})))
    assert recs == [] and result['recommendationsStatus'] is None                 # asked, answered, nothing to fix
    result, recs = advisor(reply(json.dumps({'recommendations': [{'priority': 1, 'issue': 'x', 'impact': 'i', 'fix': 'f'}]})))
    assert len(recs) == 1 and result['recommendationsStatus'] is None


def test_a_finished_analysis_job_carries_the_reason_to_the_page(app_ctx, client, monkeypatch):
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False, progress=None: full_result())
    monkeypatch.setattr(agent, '_get_client', lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kw: (_ for _ in ()).throw(OpenAIError('no credits'))))))
    monkeypatch.setattr(agent, '_spend_allowed', lambda: True)
    job = app_ctx.Job(job_type='analyze', status='queued', url='https://example.com/', public_id='abc123')
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    app_ctx.jobs._run_analyze_job(job.id, 'https://example.com/')
    app_ctx.db.session.expire_all()  # the job ran in its own session; read what it saved
    body = client.get(f'/jobs/{job.id}').get_json()
    assert body['status'] == 'done' and body['result']['recommendations'] == [] and body['result']['recommendationsStatus'] == 'unavailable'


def test_a_report_whose_ai_part_failed_is_not_reused_but_one_that_worked_is(app_ctx, monkeypatch):
    import jobs
    assert jobs._is_complete({'recommendationsStatus': None, 'pagespeed': None}) is True
    assert jobs._is_complete({'pagespeed': None}) is True                         # an older report
    assert jobs._is_complete({'recommendationsStatus': 'not_configured'}) is True  # trying again would change nothing
    assert jobs._is_complete({'recommendationsStatus': 'spend_cap'}) is True
    assert jobs._is_complete({'recommendationsStatus': 'unavailable'}) is False
    now = app_ctx._utcnow()
    for number, status in enumerate(('unavailable', None), start=1):
        app_ctx.db.session.add(app_ctx.Job(job_type='analyze', status='done', url='https://example.com/', public_id=f'rep{number}',
                                           finished_at=now - timedelta(minutes=1),
                                           result_data=json.dumps({**full_result(), 'recommendationsStatus': status})))
    app_ctx.db.session.commit()
    assert jobs._recent_analysis('https://example.com/').public_id == 'rep2'      # the newer-but-failed one is skipped


def test_a_comparison_whose_ai_summary_failed_says_why_in_its_result(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False, progress=None: full_result())
    monkeypatch.setattr(agent, '_get_client', lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kw: (_ for _ in ()).throw(OpenAIError('no credits'))))))
    monkeypatch.setattr(agent, '_spend_allowed', lambda: True)
    job = app_ctx.Job(job_type='compare', status='queued')
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    app_ctx._run_compare_job(job.id, ['https://a.example/', 'https://b.example/'])
    app_ctx.db.session.expire_all()
    body = json.loads(app_ctx.db.session.get(app_ctx.Job, job.id).result_data)
    assert body['summary'] is None and body['summaryStatus'] == 'unavailable' and len(body['results']) == 2
