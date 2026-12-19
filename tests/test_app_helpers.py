import json
from datetime import timedelta

import pytest
import requests

from tests.helpers import full_result


@pytest.fixture
def add_site(app_ctx):
    """Stores one analysis row (with optional checks and recommendations)."""
    def add(url='https://x.test/', seo=80, geo=70, pagespeed=90, checks=(), recs=()):
        website = app_ctx.Website(
            url=url, load_time=1.5, ttfb=0.4, page_weight=1000, total_weight=5000, request_count=3,
            lcp=2100, cls=0.02, inp=60, pagespeed_score=pagespeed, seo_score=seo, geo_score=geo)
        app_ctx.db.session.add(website)
        for check_id, label, status in checks:
            app_ctx.db.session.add(app_ctx.Check(
                category='seo', check_id=check_id, label=label, status=status, detail='d', website=website))
        for priority, issue in recs:
            app_ctx.db.session.add(app_ctx.Recommendation(
                priority=priority, issue=issue, impact='i', fix='f', website=website))
        app_ctx.db.session.commit()
        return website
    return add


# ---- the agent's tools

def test_latest_analysis_not_found(app_ctx):
    result = app_ctx._get_latest_analysis('https://nothing.test/')
    assert result['found'] is False and 'https://nothing.test/' in result['message']


def test_latest_analysis_returns_the_newest_with_details(app_ctx, add_site):
    add_site(seo=10)
    add_site(seo=88, checks=[('title', 'Title tag', 'warn')], recs=[(1, 'Fix title')])
    result = app_ctx._get_latest_analysis('https://x.test/')
    assert result['found'] is True and result['seoScore'] == 88
    assert result['measuredByCode'] == [{'id': 'title', 'category': 'seo', 'label': 'Title tag', 'status': 'warn',
                                         'detail': 'd'}]
    assert result['aiOpinions'] == []
    assert result['recommendations'] == [{'priority': 1, 'issue': 'Fix title', 'impact': 'i', 'fix': 'f'}]
    assert {'loadTime', 'ttfb', 'lcp', 'cls', 'inp', 'pagespeedScore', 'geoScore'} <= set(result)


def test_latest_analysis_matches_the_exact_url(app_ctx, add_site):
    add_site(url='https://x.test/')
    assert app_ctx._get_latest_analysis('https://x.test')['found'] is False


def test_recent_analyses_are_newest_first(app_ctx, add_site):
    for i in range(3):
        add_site(url=f'https://site{i}.test/', seo=i)
    recent = app_ctx._list_recent_analyses()
    assert [r['url'] for r in recent] == ['https://site2.test/', 'https://site1.test/', 'https://site0.test/']
    assert set(recent[0]) == {'url', 'seoScore', 'geoScore', 'pagespeedScore'}


@pytest.mark.parametrize('requested,expected_count', [(2, 2), (0, 10), (None, 10), (-5, 1), (100, 25), ('3', 3)])
def test_recent_analyses_limit_is_clamped(app_ctx, add_site, requested, expected_count):
    for i in range(30):
        add_site(url=f'https://s{i}.test/')
    assert len(app_ctx._list_recent_analyses(requested)) == expected_count


def test_ask_endpoint_wires_both_tools_to_the_agent(client, app_ctx, monkeypatch, add_site):
    add_site(url='https://x.test/', seo=77)
    captured = {}

    def fake_answer(question, tool_impls, history=None, open_url=None):
        captured['tools'] = tool_impls
        return 'ok'

    monkeypatch.setattr(app_ctx.agent, 'answer_question', fake_answer)
    client.post('/ask', json={'question': 'hi'})
    assert set(captured['tools']) == {'get_latest_analysis', 'list_recent_analyses'}
    assert captured['tools']['get_latest_analysis']('https://x.test/')['seoScore'] == 77


# ---- history and job endpoints

def test_history_requires_a_url(client):
    assert client.get('/history').status_code == 400
    assert client.get('/history?url=   ').status_code == 400


def test_history_lists_runs_oldest_first(client, add_site):
    add_site(seo=50)
    add_site(seo=60)
    add_site(url='https://other.test/', seo=1)
    rows = client.get('/history', query_string={'url': 'https://x.test/'}).get_json()
    assert [r['seoScore'] for r in rows] == [50, 60]
    assert set(rows[0]) == {'id', 'reportId', 'analyzedAt', 'loadTime', 'seoScore', 'geoScore', 'pagespeedScore',
                            'a11yScore', 'lcp', 'cls', 'inp', 'ttfb', 'totalWeight', 'requestCount'}
    assert client.get('/history', query_string={'url': 'https://none.test/'}).get_json() == []


def test_job_endpoint_states(client, app_ctx):
    assert client.get('/jobs/12345').status_code == 404

    queued = app_ctx.Job(job_type='analyze', status='queued')
    done = app_ctx.Job(job_type='analyze', status='done', result_data=json.dumps({'seo': {'score': 1}}))
    failed = app_ctx.Job(job_type='analyze', status='error', error='It broke')
    app_ctx.db.session.add_all([queued, done, failed])
    app_ctx.db.session.commit()

    assert client.get(f'/jobs/{queued.id}').get_json() == {'jobId': queued.id, 'reportId': None, 'type': 'analyze', 'status': 'queued'}
    assert client.get(f'/jobs/{done.id}').get_json()['result'] == {'seo': {'score': 1}}
    assert client.get(f'/jobs/{failed.id}').get_json()['error'] == 'It broke'


# ---- regression detection

def test_no_previous_run_means_no_regression(app_ctx, add_site):
    assert app_ctx._detect_regression(None, add_site()) is None


def test_score_drop_must_exceed_the_threshold(app_ctx, add_site):
    previous = add_site(seo=80, geo=80, pagespeed=80)
    threshold = app_ctx.SCORE_DROP_THRESHOLD
    on_threshold = add_site(seo=80 - threshold, geo=80, pagespeed=80)
    past_threshold = add_site(seo=80 - threshold - 1, geo=70, pagespeed=80)
    assert app_ctx._detect_regression(previous, on_threshold) is None
    issues = app_ctx._detect_regression(previous, past_threshold)
    assert f'SEO score dropped from 80 to {80 - threshold - 1}' in issues
    assert 'GEO score dropped from 80 to 70' in issues
    assert not any('PageSpeed' in i for i in issues)


def test_improvements_and_missing_scores_are_ignored(app_ctx, add_site):
    previous = add_site(seo=50, geo=None, pagespeed=90)
    current = add_site(seo=90, geo=20, pagespeed=None)    # a missing score is not a drop
    assert app_ctx._detect_regression(previous, current) is None


def test_checks_that_regress_from_pass_are_reported(app_ctx, add_site):
    previous = add_site(checks=[('a', 'Alpha', 'pass'), ('b', 'Beta', 'pass'), ('c', 'Gamma', 'warn')])
    current = add_site(checks=[('a', 'Alpha', 'fail'), ('b', 'Beta', 'warn'), ('c', 'Gamma', 'fail'),
                               ('d', 'Delta', 'fail')])
    issues = app_ctx._detect_regression(previous, current)
    assert 'Alpha regressed from pass to fail' in issues
    assert 'Beta regressed from pass to warn' in issues
    assert not any('Gamma' in i or 'Delta' in i for i in issues)   # only pass -> worse counts; new checks do not


def test_a_check_that_improves_is_not_a_regression(app_ctx, add_site):
    previous = add_site(checks=[('a', 'Alpha', 'fail')])
    current = add_site(checks=[('a', 'Alpha', 'pass')])
    assert app_ctx._detect_regression(previous, current) is None


# ---- alerts

def test_alert_without_a_webhook_does_nothing(app_ctx, add_site, monkeypatch):
    monkeypatch.setattr(app_ctx.requests, 'post', lambda *a, **k: pytest.fail('no webhook configured'))
    app_ctx._send_webhook_alert(None, 'https://x.test/', add_site(), ['x'])


def test_alert_payload(app_ctx, add_site, monkeypatch):
    sent = {}
    monkeypatch.setattr(app_ctx.requests, 'post', lambda url, **kw: sent.update(url=url, **kw) or FakeResponse(200))
    app_ctx._send_webhook_alert('https://hooks.example/a', 'https://x.test/', add_site(seo=11, geo=22, pagespeed=33),
                                ['SEO score dropped'])
    body = json.loads(sent['data'])
    assert sent['url'] == 'https://hooks.example/a' and sent['timeout'] == 10
    assert body['issues'] == ['SEO score dropped']
    assert (body['seoScore'], body['geoScore'], body['pagespeedScore']) == (11, 22, 33)
    assert body['url'] == 'https://x.test/' and 'analyzedAt' in body
    assert 'X-WPA-Signature' not in sent['headers']  # unsigned unless a secret is configured


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


def send_alert(app_ctx, add_site, monkeypatch, outcomes):
    """Runs one alert against scripted outcomes (status codes or exceptions); returns the attempts made."""
    attempts, sleeps = [], []
    script = iter(outcomes)

    def post(url, **kw):
        attempts.append(kw)
        outcome = next(script)
        if isinstance(outcome, Exception):
            raise outcome
        return FakeResponse(outcome)

    monkeypatch.setattr(app_ctx.requests, 'post', post)
    monkeypatch.setattr(app_ctx.time, 'sleep', sleeps.append)
    app_ctx._send_webhook_alert('https://hooks.example/a', 'https://x.test/', add_site(), ['x'])
    return attempts, sleeps


def test_alert_is_retried_after_a_server_error_then_succeeds(app_ctx, add_site, monkeypatch):
    attempts, sleeps = send_alert(app_ctx, add_site, monkeypatch, [503, requests.ConnectionError('down'), 200])
    assert len(attempts) == 3 and sleeps == list(app_ctx.WEBHOOK_RETRY_DELAYS)


def test_alert_gives_up_after_the_last_retry(app_ctx, add_site, monkeypatch):
    attempts, _ = send_alert(app_ctx, add_site, monkeypatch, [500, 500, 500])
    assert len(attempts) == 3


def test_alert_is_not_retried_when_the_receiver_rejects_it(app_ctx, add_site, monkeypatch):
    attempts, sleeps = send_alert(app_ctx, add_site, monkeypatch, [400])
    assert len(attempts) == 1 and sleeps == []


def test_alert_is_signed_when_a_secret_is_set(app_ctx, add_site, monkeypatch):
    import hashlib
    import hmac
    monkeypatch.setattr(app_ctx.config, 'WEBHOOK_SECRET', 's3cret')
    attempts, _ = send_alert(app_ctx, add_site, monkeypatch, [200])
    headers, body = attempts[0]['headers'], attempts[0]['data']
    expected = hmac.new(b's3cret', headers['X-WPA-Timestamp'].encode() + b'.' + body, hashlib.sha256).hexdigest()
    assert headers['X-WPA-Signature'] == f'sha256={expected}'


def test_alert_failure_does_not_propagate(app_ctx, add_site, monkeypatch):
    monkeypatch.setattr(app_ctx.time, 'sleep', lambda s: None)
    def failing(*a, **k):
        raise requests.ConnectionError('webhook down')
    monkeypatch.setattr(app_ctx.requests, 'post', failing)
    app_ctx._send_webhook_alert('https://hooks.example/a', 'https://x.test/', add_site(), ['x'])


# ---- scheduled crawling

def make_tracked(app_ctx, url, frequency='daily', last_run_ago=None, webhook=None):
    tracked = app_ctx.TrackedUrl(url=url, frequency=frequency, webhook_url=webhook)
    if last_run_ago is not None:
        tracked.last_run_at = app_ctx._utcnow() - last_run_ago
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()
    return tracked


def test_only_due_urls_are_crawled(app_ctx, monkeypatch):
    never = make_tracked(app_ctx, 'https://never.test/')
    stale_daily = make_tracked(app_ctx, 'https://stale.test/', last_run_ago=timedelta(days=1, minutes=1))
    fresh_daily = make_tracked(app_ctx, 'https://fresh.test/', last_run_ago=timedelta(hours=3))
    weekly_not_due = make_tracked(app_ctx, 'https://weekly.test/', 'weekly', last_run_ago=timedelta(days=3))
    weekly_due = make_tracked(app_ctx, 'https://weeklydue.test/', 'weekly', last_run_ago=timedelta(days=8))
    crawled = []
    monkeypatch.setattr(app_ctx.tracking, '_crawl_tracked_url', lambda tracked_id: crawled.append(tracked_id))
    app_ctx._run_due_scheduled_crawls()
    assert sorted(crawled) == sorted([never.id, stale_daily.id, weekly_due.id])
    assert fresh_daily.id not in crawled and weekly_not_due.id not in crawled


def crawl_with(app_ctx, monkeypatch, tracked, result):
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False: result)
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    alerts = []
    monkeypatch.setattr(app_ctx.tracking, '_send_webhook_alert', lambda *args, **kwargs: alerts.append(args))
    app_ctx._crawl_tracked_url(tracked.id)
    return alerts


def result_with_scores(seo, geo=70, pagespeed=90):
    return full_result(seo=seo, geo=geo, pagespeed=pagespeed)


def test_crawl_alerts_the_tracked_webhook_on_a_regression(app_ctx, add_site, monkeypatch):
    add_site(url='https://x.test/', seo=90, geo=70, pagespeed=90)
    tracked = make_tracked(app_ctx, 'https://x.test/', webhook='https://hooks.example/mine')
    alerts = crawl_with(app_ctx, monkeypatch, tracked, result_with_scores(seo=40))
    assert len(alerts) == 1
    webhook, url, _website, issues = alerts[0]
    assert webhook == 'https://hooks.example/mine' and url == 'https://x.test/'
    assert any('SEO score dropped from 90 to 40' in i for i in issues)


def test_crawl_falls_back_to_the_default_webhook(app_ctx, add_site, monkeypatch):
    monkeypatch.setenv('ALERT_WEBHOOK_URL', 'https://hooks.example/default')
    add_site(url='https://x.test/', seo=90)
    tracked = make_tracked(app_ctx, 'https://x.test/')
    alerts = crawl_with(app_ctx, monkeypatch, tracked, result_with_scores(seo=10))
    assert alerts[0][0] == 'https://hooks.example/default'


def test_crawl_is_quiet_when_nothing_regressed(app_ctx, add_site, monkeypatch):
    add_site(url='https://x.test/', seo=80, geo=70, pagespeed=90)
    tracked = make_tracked(app_ctx, 'https://x.test/')
    assert crawl_with(app_ctx, monkeypatch, tracked, result_with_scores(seo=82)) == []


def test_first_crawl_has_nothing_to_compare_against(app_ctx, monkeypatch):
    tracked = make_tracked(app_ctx, 'https://x.test/')
    assert crawl_with(app_ctx, monkeypatch, tracked, result_with_scores(seo=10)) == []
    assert app_ctx.Website.query.count() == 1


def test_crawl_of_a_deleted_url_is_a_no_op(app_ctx):
    app_ctx._crawl_tracked_url(424242)
