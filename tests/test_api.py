import json

import pytest

from performance_analyzer import SiteBlockedError
from tests.helpers import full_result, partial_result

PUBLIC = 'https://example.com'


def post(client, path, body):
    return client.post(path, json=body)


# ---- /analyze

@pytest.mark.parametrize('url', [
    'http://127.0.0.1:8000/', 'http://localhost/', 'http://169.254.169.254/latest/meta-data/',
    'http://10.0.0.1/', 'http://[::1]/',
])
def test_analyze_rejects_internal_urls(client, url):
    response = post(client, '/analyze', {'param_name': url})
    assert response.status_code == 400
    assert 'private or internal' in response.get_json()['error']
    assert client.submitted == []


@pytest.mark.parametrize('body', [None, [], 'text', {}, {'param_name': 5}, {'param_name': ''}, {'param_name': 'ftp://x.com'}])
def test_analyze_rejects_bad_bodies_with_400(client, body):
    assert post(client, '/analyze', body).status_code == 400


def test_analyze_queues_a_public_url(client):
    response = post(client, '/analyze', {'param_name': PUBLIC})
    assert response.status_code == 202
    assert response.get_json()['status'] == 'queued'
    assert [name for name, _ in client.submitted] == ['_run_analyze_job']


def test_analyze_rate_limit(client, appmod, monkeypatch):
    monkeypatch.setattr(appmod, 'ANALYZE_LIMIT_PER_HOUR', 2)
    codes = [post(client, '/analyze', {'param_name': PUBLIC}).status_code for _ in range(3)]
    assert codes == [202, 202, 429]
    limited = post(client, '/analyze', {'param_name': PUBLIC})
    assert 'Retry-After' in limited.headers
    assert 'Try again' in limited.get_json()['error']
    assert len(client.submitted) == 2  # the rejected requests queued nothing


def test_rejected_urls_do_not_use_up_the_rate_limit(client, appmod, monkeypatch):
    monkeypatch.setattr(appmod, 'ANALYZE_LIMIT_PER_HOUR', 1)
    for _ in range(5):
        assert post(client, '/analyze', {'param_name': 'http://127.0.0.1/'}).status_code == 400
    assert post(client, '/analyze', {'param_name': PUBLIC}).status_code == 202


def test_limit_of_zero_turns_the_limit_off(client, appmod, monkeypatch):
    monkeypatch.setattr(appmod, 'ANALYZE_LIMIT_PER_HOUR', 0)
    assert all(post(client, '/analyze', {'param_name': PUBLIC}).status_code == 202 for _ in range(5))


def test_busy_when_too_many_jobs_are_pending(client, appmod, monkeypatch):
    monkeypatch.setattr(appmod, 'MAX_PENDING_JOBS', 2)
    assert post(client, '/analyze', {'param_name': PUBLIC}).status_code == 202
    assert post(client, '/analyze', {'param_name': PUBLIC}).status_code == 202
    busy = post(client, '/analyze', {'param_name': PUBLIC})
    assert busy.status_code == 503 and 'busy' in busy.get_json()['error']
    assert busy.headers['Retry-After']


def test_stale_running_jobs_do_not_block_new_work(client, appmod, monkeypatch, age_all_jobs):
    monkeypatch.setattr(appmod, 'MAX_PENDING_JOBS', 2)
    for _ in range(2):
        post(client, '/analyze', {'param_name': PUBLIC})
    age_all_jobs(hours=2)  # leftovers from a server restart
    assert post(client, '/analyze', {'param_name': PUBLIC}).status_code == 202


# ---- /compare

def test_compare_requires_two_to_four_urls(client):
    assert post(client, '/compare', {'urls': ['https://a.example']}).status_code == 400
    assert post(client, '/compare', {'urls': [f'https://{c}.example' for c in 'abcde']}).status_code == 400
    assert post(client, '/compare', {'urls': 'https://a.example'}).status_code == 400
    assert post(client, '/compare', ['x']).status_code == 400


def test_compare_names_the_internal_url(client):
    response = post(client, '/compare', {'urls': [PUBLIC, 'http://10.0.0.1/']})
    assert response.status_code == 400
    assert '10.0.0.1' in response.get_json()['error']
    assert client.submitted == []


def test_compare_counts_each_site_against_the_limit(client, appmod, monkeypatch):
    monkeypatch.setattr(appmod, 'ANALYZE_LIMIT_PER_HOUR', 2)
    response = post(client, '/compare', {'urls': ['https://a.example', 'https://b.example', 'https://c.example']})
    assert response.status_code == 429
    assert post(client, '/compare', {'urls': ['https://a.example', 'https://b.example']}).status_code == 202


# ---- /ask

@pytest.fixture
def ask_calls(appmod, monkeypatch):
    calls = []

    def fake(question, tools, history=None):
        calls.append({'question': question, 'history': history})
        return 'an answer'

    monkeypatch.setattr(appmod.agent, 'answer_question', fake)
    return calls


def test_ask_answers(client, ask_calls):
    response = post(client, '/ask', {'question': 'why is LCP bad?'})
    assert response.get_json() == {'answer': 'an answer'}


@pytest.mark.parametrize('body', [{}, {'question': ''}, {'question': '   '}, {'question': 123}, {'question': ['x']}])
def test_ask_rejects_missing_or_non_string_questions(client, ask_calls, body):
    assert post(client, '/ask', body).status_code == 400
    assert ask_calls == []


def test_ask_caps_question_length(client, ask_calls):
    assert post(client, '/ask', {'question': 'x' * 2000}).status_code == 200
    assert post(client, '/ask', {'question': 'x' * 2001}).status_code == 400


def test_ask_trims_history(client, ask_calls):
    history = [{'role': 'user', 'content': 'q' * 9000}] * 30
    history.append({'role': 'system', 'content': 'ignored'})
    history.append({'role': 'user', 'content': 5})
    post(client, '/ask', {'question': 'hi', 'history': history})
    sent = ask_calls[0]['history']
    assert len(sent) == 20
    assert all(turn['role'] in ('user', 'assistant') and len(turn['content']) <= 4000 for turn in sent)


def test_ask_rate_limit(client, appmod, ask_calls, monkeypatch):
    monkeypatch.setattr(appmod, 'ASK_LIMIT_PER_HOUR', 2)
    codes = [post(client, '/ask', {'question': 'hi'}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# ---- tracked URLs

def test_tracked_lifecycle(client):
    created = post(client, '/tracked', {'url': PUBLIC, 'frequency': 'daily'})
    assert created.status_code == 201
    listed = client.get('/tracked').get_json()
    assert [t['url'] for t in listed] == [PUBLIC] and listed[0]['lastRunAt'] is None
    assert client.delete(f"/tracked/{created.get_json()['id']}").status_code == 200
    assert client.get('/tracked').get_json() == []


@pytest.mark.parametrize('body,fragment', [
    ({'url': 'http://127.0.0.1/', 'frequency': 'daily'}, 'private or internal'),
    ({'url': PUBLIC, 'frequency': 'daily', 'webhookUrl': 'http://169.254.169.254/x'}, 'Webhook URL'),
    ({'url': PUBLIC, 'frequency': 'hourly'}, 'Frequency'),
    ({'url': 'nope', 'frequency': 'daily'}, 'valid URL'),
])
def test_tracked_validation(client, body, fragment):
    response = post(client, '/tracked', body)
    assert response.status_code == 400 and fragment in response.get_json()['error']


def test_tracked_accepts_a_public_webhook(client):
    body = {'url': PUBLIC, 'frequency': 'weekly', 'webhookUrl': 'https://hooks.example/alert'}
    assert post(client, '/tracked', body).status_code == 201


def test_tracked_rejects_duplicates(client):
    post(client, '/tracked', {'url': PUBLIC, 'frequency': 'daily'})
    assert post(client, '/tracked', {'url': PUBLIC, 'frequency': 'daily'}).status_code == 400


def test_tracked_cap(client, appmod, monkeypatch):
    monkeypatch.setattr(appmod, 'MAX_TRACKED_URLS', 2)
    codes = [post(client, '/tracked', {'url': f'https://{c}.example', 'frequency': 'daily'}).status_code for c in 'abc']
    assert codes == [201, 201, 400]


def test_tracked_add_rate_limit(client, appmod, monkeypatch):
    monkeypatch.setattr(appmod, 'TRACK_LIMIT_PER_HOUR', 1)
    first = post(client, '/tracked', {'url': 'https://a.example', 'frequency': 'daily'})
    second = post(client, '/tracked', {'url': 'https://b.example', 'frequency': 'daily'})
    assert (first.status_code, second.status_code) == (201, 429)


def test_run_now(client):
    tracked_id = post(client, '/tracked', {'url': PUBLIC, 'frequency': 'daily'}).get_json()['id']
    assert client.post('/tracked/9999/run-now').status_code == 404
    assert client.post(f'/tracked/{tracked_id}/run-now').status_code == 202
    assert [name for name, _ in client.submitted] == ['_crawl_tracked_url']


def test_run_now_counts_against_the_analysis_limit(client, appmod, monkeypatch):
    monkeypatch.setattr(appmod, 'ANALYZE_LIMIT_PER_HOUR', 1)
    tracked_id = post(client, '/tracked', {'url': PUBLIC, 'frequency': 'daily'}).get_json()['id']
    assert client.post(f'/tracked/{tracked_id}/run-now').status_code == 202
    assert client.post(f'/tracked/{tracked_id}/run-now').status_code == 429


# ---- background jobs (called directly, with the analyzer replaced)

def make_job(appmod, kind='analyze'):
    job = appmod.Job(job_type=kind, status='queued')
    appmod.db.session.add(job)
    appmod.db.session.commit()
    return job.id


def test_full_analysis_is_persisted_with_recommendations(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx, 'analyze_website', lambda url, allow_partial=False: full_result())
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations',
                        lambda url, result: [{'priority': 1, 'issue': 'Fix it', 'impact': 'big', 'fix': 'do it'}])
    job_id = make_job(app_ctx)
    app_ctx._run_analyze_job(job_id, PUBLIC)

    job = app_ctx.db.session.get(app_ctx.Job, job_id)
    assert job.status == 'done'
    assert json.loads(job.result_data)['recommendations'][0]['issue'] == 'Fix it'
    assert app_ctx.Website.query.count() == 1
    assert app_ctx.Check.query.count() == 2 and app_ctx.Recommendation.query.count() == 1
    assert app_ctx.SlowResource.query.count() == 1


def test_analyze_job_allows_partial_results(app_ctx, monkeypatch):
    seen = {}

    def fake(url, allow_partial=False):
        seen['allow_partial'] = allow_partial
        return partial_result()

    monkeypatch.setattr(app_ctx, 'analyze_website', fake)
    app_ctx._run_analyze_job(make_job(app_ctx), PUBLIC)
    assert seen['allow_partial'] is True


def test_partial_results_are_shown_but_never_stored(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx, 'analyze_website', lambda url, allow_partial=False: partial_result())
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations',
                        lambda *a: pytest.fail('no recommendations for partial results'))
    job_id = make_job(app_ctx)
    app_ctx._run_analyze_job(job_id, PUBLIC)

    job = app_ctx.db.session.get(app_ctx.Job, job_id)
    assert job.status == 'done'
    assert json.loads(job.result_data)['partial']['reason'].startswith('the site refused')
    assert app_ctx.Website.query.count() == 0  # nothing that could trip score-drop alerts


def test_analyze_job_records_errors(app_ctx, monkeypatch):
    def failing(url, allow_partial=False):
        raise SiteBlockedError('the site refused automated access (HTTP 403)')

    monkeypatch.setattr(app_ctx, 'analyze_website', failing)
    job_id = make_job(app_ctx)
    app_ctx._run_analyze_job(job_id, PUBLIC)
    job = app_ctx.db.session.get(app_ctx.Job, job_id)
    assert job.status == 'error' and 'cannot be analyzed' in job.error


def test_compare_job_names_the_blocked_site(app_ctx, monkeypatch):
    def fake(url, allow_partial=False):
        if 'b.example' in url:
            raise SiteBlockedError('the site refused automated access (HTTP 403)')
        return full_result()

    monkeypatch.setattr(app_ctx, 'analyze_website', fake)
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    job_id = make_job(app_ctx, 'compare')
    app_ctx._run_compare_job(job_id, ['https://a.example', 'https://b.example'])
    job = app_ctx.db.session.get(app_ctx.Job, job_id)
    assert job.status == 'error'
    assert job.error.startswith('https://b.example: This site cannot be analyzed')


def test_compare_job_does_not_allow_partial(app_ctx, monkeypatch):
    seen = []
    monkeypatch.setattr(app_ctx, 'analyze_website',
                        lambda url, allow_partial=False: seen.append(allow_partial) or full_result())
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    monkeypatch.setattr(app_ctx.agent, 'compare_websites', lambda summaries: 'a summary')
    job_id = make_job(app_ctx, 'compare')
    app_ctx._run_compare_job(job_id, ['https://a.example', 'https://b.example'])
    assert seen == [False, False]
    job = app_ctx.db.session.get(app_ctx.Job, job_id)
    assert job.status == 'done' and json.loads(job.result_data)['summary'] == 'a summary'


# ---- scheduled crawls

def test_crawl_tolerates_a_blocked_site(app_ctx, monkeypatch):
    # SiteBlockedError is a RequestException so one blocked site can't break the scheduler.
    tracked = app_ctx.TrackedUrl(url=PUBLIC, frequency='daily')
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()

    def blocked(url, allow_partial=False):
        raise SiteBlockedError('the site refused automated access (HTTP 403)')

    monkeypatch.setattr(app_ctx, 'analyze_website', blocked)
    app_ctx._crawl_tracked_url(tracked.id)

    app_ctx.db.session.expire_all()
    assert app_ctx.db.session.get(app_ctx.TrackedUrl, tracked.id).last_run_at is not None
    assert app_ctx.Website.query.count() == 0


def test_crawl_stores_successful_runs(app_ctx, monkeypatch):
    tracked = app_ctx.TrackedUrl(url=PUBLIC, frequency='daily')
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()
    monkeypatch.setattr(app_ctx, 'analyze_website', lambda url, allow_partial=False: full_result())
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    app_ctx._crawl_tracked_url(tracked.id)
    assert app_ctx.Website.query.count() == 1


# ---- misc

def test_home_page_and_favicon(client):
    page = client.get('/')
    assert page.status_code == 200
    assert b'id="tab-analyze"' in page.data and b'favicon.svg' in page.data
    assert client.get('/static/favicon.svg').status_code == 200
