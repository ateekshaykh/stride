"""Compare with unreachable sites, tracked-URL outcomes, data retention, the schema upgrade,
and progress reporting."""
import json
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
import requests
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import OperationalError

import performance_analyzer as pa
from performance_analyzer import SiteBlockedError
from tests.helpers import full_result, partial_result

BLOCKED = SiteBlockedError('the site refused automated access (HTTP 403)')


def make_job(app_ctx, kind='compare'):
    job = app_ctx.Job(job_type=kind, status='queued')
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    return job.id


def job_of(app_ctx, job_id):
    app_ctx.db.session.expire_all()
    return app_ctx.db.session.get(app_ctx.Job, job_id)


@pytest.fixture
def analyzer(app_ctx, monkeypatch):
    """Lets each test say what analyze_website does per URL: a result dict or an exception."""
    plan = {}
    calls = []

    def fake(url, allow_partial=False, progress=None):
        calls.append({'url': url, 'allow_partial': allow_partial})
        if progress:
            progress('measuring')
        outcome = plan[url]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', fake)
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    summaries = []
    monkeypatch.setattr(app_ctx.agent, 'compare_websites', lambda s: summaries.append(s) or 'the summary')
    return SimpleNamespace(plan=plan, calls=calls, summaries=summaries)


# ---- Compare keeps going when a site cannot be analyzed

def test_compare_survives_one_blocked_site(app_ctx, analyzer):
    analyzer.plan.update({'https://a.example': full_result(), 'https://b.example': BLOCKED,
                          'https://c.example': full_result(seo=50)})
    job_id = make_job(app_ctx)
    app_ctx._run_compare_job(job_id, ['https://a.example', 'https://b.example', 'https://c.example'])

    job = job_of(app_ctx, job_id)
    assert job.status == 'done'
    data = json.loads(job.result_data)
    assert [('result' in r, 'error' in r) for r in data['results']] == [(True, False), (False, True), (True, False)]
    assert 'refused automated access' in data['results'][1]['error']
    assert data['summary'] == 'the summary'


def test_blocked_sites_are_reported_honestly_to_the_summary_writer(app_ctx, analyzer):
    analyzer.plan.update({'https://a.example': full_result(), 'https://b.example': BLOCKED,
                          'https://c.example': partial_result()})
    app_ctx._run_compare_job(make_job(app_ctx), ['https://a.example', 'https://b.example', 'https://c.example'])
    a, b, c = analyzer.summaries[0]
    assert a['seoScore'] == 80 and 'unavailable' not in a and 'partial' not in a
    assert b == {'url': 'https://b.example', 'unavailable': str(BLOCKED)}
    assert c['url'] == 'https://c.example' and 'partial' in c


def test_compare_allows_partial_results_and_stores_only_full_ones(app_ctx, analyzer):
    analyzer.plan.update({'https://a.example': full_result(), 'https://b.example': partial_result()})
    app_ctx._run_compare_job(make_job(app_ctx), ['https://a.example', 'https://b.example'])
    assert [c['allow_partial'] for c in analyzer.calls] == [True, True]
    assert [w.url for w in app_ctx.Website.query.all()] == ['https://a.example']


def test_compare_with_a_single_usable_site_has_no_summary(app_ctx, analyzer):
    analyzer.plan.update({'https://a.example': full_result(), 'https://b.example': BLOCKED})
    job_id = make_job(app_ctx)
    app_ctx._run_compare_job(job_id, ['https://a.example', 'https://b.example'])
    data = json.loads(job_of(app_ctx, job_id).result_data)
    assert data['summary'] is None and analyzer.summaries == []
    assert 'result' in data['results'][0]  # the one good site is still shown


def test_compare_fails_only_when_no_site_could_be_analyzed(app_ctx, analyzer):
    analyzer.plan.update({'https://a.example': BLOCKED, 'https://b.example': requests.ConnectionError('dns')})
    job_id = make_job(app_ctx)
    app_ctx._run_compare_job(job_id, ['https://a.example', 'https://b.example'])
    job = job_of(app_ctx, job_id)
    assert job.status == 'error'
    assert 'None of the sites could be analyzed' in job.error
    assert 'https://a.example' in job.error and 'https://b.example' in job.error
    assert 'Could not connect to the site' in job.error


def test_unexpected_errors_still_fail_the_job(app_ctx, analyzer):
    # Only fetch problems are tolerated per site; a bug must stay visible.
    analyzer.plan.update({'https://a.example': ZeroDivisionError('bug'), 'https://b.example': full_result()})
    job_id = make_job(app_ctx)
    app_ctx._run_compare_job(job_id, ['https://a.example', 'https://b.example'])
    assert job_of(app_ctx, job_id).status == 'error'


# ---- readable errors

@pytest.mark.parametrize('error,expected', [
    (BLOCKED, 'cannot be analyzed'),
    (requests.HTTPError('x', response=SimpleNamespace(status_code=404)), 'The site returned HTTP 404.'),
    (requests.HTTPError('no response attached'), 'The site could not be fetched.'),
    (requests.Timeout('t'), 'The site did not respond in time.'),
    (requests.ConnectionError('HTTPSConnectionPool(host=...) Max retries exceeded'), 'Could not connect to the site.'),
    (requests.TooManyRedirects('loop'), 'The site could not be fetched.'),
])
def test_friendly_errors_hide_library_internals(app_ctx, error, expected):
    message = app_ctx._friendly_error(error)
    assert expected in message and 'Pool' not in message and 'Max retries' not in message


def test_analyze_job_shows_a_friendly_error_for_fetch_problems(app_ctx, monkeypatch):
    def failing(url, allow_partial=False, progress=None):
        raise requests.HTTPError('404 Client Error: Not Found for url: https://x.test/', response=SimpleNamespace(status_code=404))
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', failing)
    job_id = make_job(app_ctx, 'analyze')
    app_ctx._run_analyze_job(job_id, 'https://x.test/')
    assert job_of(app_ctx, job_id).error == 'The site returned HTTP 404.'


# ---- tracked URL outcomes

def tracked(app_ctx, **kwargs):
    row = app_ctx.TrackedUrl(url=kwargs.pop('url', 'https://x.test/'), frequency='daily', **kwargs)
    app_ctx.db.session.add(row)
    app_ctx.db.session.commit()
    return row


def crawl(app_ctx, row):
    app_ctx._crawl_tracked_url(row.id)
    app_ctx.db.session.expire_all()
    return app_ctx.db.session.get(app_ctx.TrackedUrl, row.id)


def test_successful_crawl_clears_an_earlier_failure(app_ctx, analyzer):
    row = tracked(app_ctx, last_status='blocked', last_error='old problem')
    analyzer.plan['https://x.test/'] = full_result()
    row = crawl(app_ctx, row)
    assert (row.last_status, row.last_error) == ('ok', None) and row.last_run_at is not None


def test_blocked_crawl_is_recorded_with_a_reason(app_ctx, analyzer):
    row = tracked(app_ctx)
    analyzer.plan['https://x.test/'] = BLOCKED
    row = crawl(app_ctx, row)
    assert row.last_status == 'blocked' and 'cannot be analyzed' in row.last_error
    assert row.last_run_at is not None   # still advances, so the schedule is not hammered
    assert app_ctx.Website.query.count() == 0


def test_failed_fetch_is_an_error_status(app_ctx, analyzer):
    row = tracked(app_ctx)
    analyzer.plan['https://x.test/'] = requests.Timeout('slow')
    row = crawl(app_ctx, row)
    assert (row.last_status, row.last_error) == ('error', 'The site did not respond in time.')


def test_unexpected_crash_is_contained_and_recorded(app_ctx, analyzer):
    row = tracked(app_ctx)
    analyzer.plan['https://x.test/'] = ZeroDivisionError('bug')
    row = crawl(app_ctx, row)
    assert row.last_status == 'error' and 'Something went wrong' in row.last_error


def test_one_bad_url_does_not_stop_the_schedule(app_ctx, monkeypatch):
    first = tracked(app_ctx, url='https://first.test/')
    second = tracked(app_ctx, url='https://second.test/')
    done = []

    def crawl_stub(tracked_id):
        if tracked_id == first.id:
            raise RuntimeError('boom')
        done.append(tracked_id)

    monkeypatch.setattr(app_ctx.tracking, '_crawl_tracked_url', crawl_stub)
    app_ctx._run_due_scheduled_crawls()
    assert done == [second.id]


def test_tracked_list_exposes_status_and_error(client, app_ctx):
    tracked(app_ctx, last_status='blocked', last_error='bot protection')
    tracked(app_ctx, url='https://y.test/')
    rows = {t['url']: t for t in client.get('/tracked').get_json()}
    assert (rows['https://x.test/']['lastStatus'], rows['https://x.test/']['lastError']) == ('blocked', 'bot protection')
    assert rows['https://y.test/']['lastStatus'] is None   # never run yet


# ---- retention

def add_analysis(app_ctx, days_old, url='https://x.test/'):
    site = app_ctx.Website(url=url, load_time=1, ttfb=1, page_weight=1, total_weight=1, request_count=1,
                           created_at=app_ctx._utcnow() - timedelta(days=days_old))
    app_ctx.db.session.add(site)
    app_ctx.db.session.add(app_ctx.Check(category='seo', check_id='t', label='Title', status='pass', website=site))
    app_ctx.db.session.add(app_ctx.SlowResource(url='https://x.test/a.js', load_time=3, website=site))
    app_ctx.db.session.add(app_ctx.Recommendation(priority=1, issue='i', website=site))
    app_ctx.db.session.commit()
    return site


def add_job(app_ctx, days_old, status='done'):
    job = app_ctx.Job(job_type='analyze', status=status, result_data='{"big": "payload"}',
                      created_at=app_ctx._utcnow() - timedelta(days=days_old))
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    return job


def test_old_jobs_are_pruned_and_recent_ones_kept(app_ctx):
    add_job(app_ctx, days_old=60)                      # a finished report past its retention
    add_job(app_ctx, days_old=8, status='running')     # a long-dead "running" job is also leftover
    add_job(app_ctx, days_old=8, status='error')
    recent = add_job(app_ctx, days_old=2)
    removed = app_ctx._prune_old_data()
    assert removed['jobs'] == 3
    assert [j.id for j in app_ctx.Job.query.all()] == [recent.id]


def test_finished_reports_outlive_failed_and_stuck_jobs(app_ctx):
    report = add_job(app_ctx, days_old=20)             # past the 7 days of a failed job, inside the 30 of a report
    add_job(app_ctx, days_old=20, status='error')
    add_job(app_ctx, days_old=20, status='running')
    app_ctx._prune_old_data()
    assert [j.id for j in app_ctx.Job.query.all()] == [report.id]


def test_report_retention_is_its_own_setting(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'REPORT_RETENTION_DAYS', 90)
    kept = add_job(app_ctx, days_old=60)
    add_job(app_ctx, days_old=100)
    app_ctx._prune_old_data()
    assert [j.id for j in app_ctx.Job.query.all()] == [kept.id]


def test_old_analyses_are_pruned_together_with_their_details(app_ctx):
    add_analysis(app_ctx, days_old=400)
    keep = add_analysis(app_ctx, days_old=10)
    removed = app_ctx._prune_old_data()
    assert removed['analyses'] == 1
    assert [w.id for w in app_ctx.Website.query.all()] == [keep.id]
    # No orphaned detail rows are left behind for the deleted analysis.
    assert app_ctx.Check.query.count() == app_ctx.SlowResource.query.count() == app_ctx.Recommendation.query.count() == 1
    assert all(c.website_id == keep.id for c in app_ctx.Check.query.all())


def test_retention_boundary(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'WEBSITE_RETENTION_DAYS', 30)
    add_analysis(app_ctx, days_old=31)
    just_inside = add_analysis(app_ctx, days_old=29)
    app_ctx._prune_old_data()
    assert [w.id for w in app_ctx.Website.query.all()] == [just_inside.id]


@pytest.mark.parametrize('setting', ['JOB_RETENTION_DAYS', 'REPORT_RETENTION_DAYS', 'WEBSITE_RETENTION_DAYS'])
def test_zero_days_keeps_that_data_forever(app_ctx, monkeypatch, setting):
    monkeypatch.setattr(app_ctx.config, setting, 0)
    add_job(app_ctx, days_old=3650, status='error' if setting == 'JOB_RETENTION_DAYS' else 'done')
    add_analysis(app_ctx, days_old=3650)
    removed = app_ctx._prune_old_data()
    if setting != 'WEBSITE_RETENTION_DAYS':
        assert removed['jobs'] == 0 and app_ctx.Job.query.count() == 1
    else:
        assert removed['analyses'] == 0 and app_ctx.Website.query.count() == 1


def test_pruning_with_nothing_to_do(app_ctx):
    assert app_ctx._prune_old_data() == {'jobs': 0, 'analyses': 0}


def test_run_prune_swallows_failures(app_ctx, monkeypatch):
    def failing(now=None):
        raise RuntimeError('database locked')
    monkeypatch.setattr(app_ctx.maintenance, '_prune_old_data', failing)
    app_ctx._run_prune()  # a failed cleanup must never take the scheduler down


# ---- schema upgrade for databases created by an older version

OLD_SCHEMA = [
    'CREATE TABLE job (id INTEGER PRIMARY KEY, job_type VARCHAR(20) NOT NULL, status VARCHAR(20) NOT NULL, '
    'result_data TEXT, error TEXT, created_at DATETIME, finished_at DATETIME)',
    'CREATE TABLE tracked_url (id INTEGER PRIMARY KEY, url VARCHAR(255) NOT NULL, frequency VARCHAR(10) NOT NULL, '
    'webhook_url VARCHAR(500), last_run_at DATETIME, created_at DATETIME)',
]


@pytest.fixture
def old_database(tmp_path):
    engine = create_engine(f'sqlite:///{(tmp_path / "old.db").as_posix()}')
    with engine.begin() as connection:
        for statement in OLD_SCHEMA:
            connection.execute(text(statement))
        connection.execute(text("INSERT INTO tracked_url (url, frequency) VALUES ('https://keep.test/', 'daily')"))
    yield engine
    engine.dispose()


def columns(engine, table):
    return {c['name'] for c in inspect(engine).get_columns(table)}


def test_old_databases_get_the_new_columns(app_ctx, old_database):
    app_ctx._add_missing_columns(old_database)
    assert {'stage'} <= columns(old_database, 'job')
    assert {'last_status', 'last_error'} <= columns(old_database, 'tracked_url')


def test_upgrade_keeps_existing_rows(app_ctx, old_database):
    app_ctx._add_missing_columns(old_database)
    with old_database.connect() as connection:
        row = connection.execute(text('SELECT url, last_status, last_error FROM tracked_url')).one()
    assert tuple(row) == ('https://keep.test/', None, None)


def test_upgrade_is_idempotent_and_ignores_missing_tables(app_ctx, old_database, tmp_path):
    app_ctx._add_missing_columns(old_database)
    app_ctx._add_missing_columns(old_database)      # second run must not fail on "duplicate column"
    empty = create_engine(f'sqlite:///{(tmp_path / "empty.db").as_posix()}')
    app_ctx._add_missing_columns(empty)             # no tables at all: nothing to upgrade
    empty.dispose()


def test_upgrade_survives_another_process_adding_the_column_first(app_ctx, old_database, monkeypatch):
    # Simulates the startup race: this process inspected the tables before the other one's ALTER
    # landed, so it believes the columns are missing even though they now exist.
    app_ctx._add_missing_columns(old_database)          # the "other process" wins the race
    real_inspect = app_ctx.sa_inspect

    class StaleInspector:
        def __init__(self, engine):
            self._real = real_inspect(engine)

        def has_table(self, table):
            return self._real.has_table(table)

        def get_columns(self, table):
            return [c for c in self._real.get_columns(table)
                    if c['name'] not in ('stage', 'last_status', 'last_error')]

    monkeypatch.setattr(app_ctx.schema, 'sa_inspect', StaleInspector)
    app_ctx._add_missing_columns(old_database)          # must not raise "duplicate column name"
    assert {'stage'} <= columns(old_database, 'job')


def test_other_database_errors_during_upgrade_are_not_hidden(app_ctx, old_database):
    with old_database.begin() as connection:
        connection.execute(text('DROP TABLE job'))
        connection.execute(text('CREATE VIEW job AS SELECT 1 AS id'))   # a view cannot be altered
    with pytest.raises(OperationalError):
        app_ctx._add_missing_columns(old_database)


def test_current_schema_already_has_the_columns(app_ctx):
    assert {'stage'} <= columns(app_ctx.db.engine, 'job')
    assert {'last_status', 'last_error'} <= columns(app_ctx.db.engine, 'tracked_url')


# ---- progress

@pytest.fixture
def staged_analysis(monkeypatch):
    """Runs the real orchestration with the slow parts replaced, so only stage reporting is under test."""
    page = '<html><body><img src="/a.png"><img src="/b.png"><h1>Hi</h1><a href="/x">x</a><p>' + 'word ' * 60 + '</p></body></html>'
    response = SimpleNamespace(status_code=200, text=page, content=page.encode(), url='https://x.test/', headers={},
                               raise_for_status=lambda: None)
    monkeypatch.setattr(pa, '_timed_get', lambda url: (response, page.encode(), 0.1, 0.2))
    monkeypatch.setattr(pa, '_fetch_resource', lambda url: (url, 100, 3.0))   # every resource looks slow
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: {'lcp': 1, 'cls': 0, 'inp': 1, 'renderedWordCount': 60})
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, 'run_geo_checks', lambda *a: {'score': 1, 'checks': []})

    def slow_pagespeed(url):
        time.sleep(0.3)
        return {'performanceScore': 50, 'fieldMetrics': {}}

    monkeypatch.setattr(pa, '_pagespeed_or_error', slow_pagespeed)


def test_stages_are_reported_in_order(staged_analysis):
    stages = []
    result = pa.analyze_website('https://x.test/', progress=stages.append)
    assert stages == [
        'Fetching the page',
        'Downloading 2 page resources',
        'Re-timing 2 slow-looking resources one at a time',
        'Measuring Core Web Vitals in a headless browser',
        'Running SEO and AI-readiness checks, including link health',
        'Waiting for Google PageSpeed Insights',
    ]
    assert result['pagespeed']['performanceScore'] == 50


def test_progress_is_optional(staged_analysis):
    assert pa.analyze_website('https://x.test/')['seo']['score'] == 1


def test_a_failing_progress_callback_cannot_break_the_analysis(staged_analysis):
    def broken(stage):
        raise RuntimeError('ui exploded')
    assert pa.analyze_website('https://x.test/', progress=broken)['seo']['score'] == 1


def test_fallback_to_pagespeed_is_announced(monkeypatch):
    def blocked(url, progress=None, judge_images=True):
        raise BLOCKED
    monkeypatch.setattr(pa, '_analyze_directly', blocked)
    monkeypatch.setattr(pa, 'get_partial_report', lambda url: {
        'labTrusted': False, 'fieldMetrics': {'lcp': 1}, 'performanceScore': None, 'seoScore': None,
        'seoChecks': [], 'lab': {}})
    stages = []
    pa.analyze_website('https://x.test/', allow_partial=True, progress=stages.append)
    assert stages == ['The site blocked our scanner, so asking Google PageSpeed Insights instead']


def test_job_records_stages_while_running_and_clears_them_after(app_ctx, client, monkeypatch):
    seen = {}

    def analyze(url, allow_partial=False, progress=None):
        progress('Downloading 5 page resources')
        seen['stage_in_db'] = job_of(app_ctx, job_id).stage
        seen['api'] = client.get(f'/jobs/{job_id}').get_json()
        return full_result()

    job_id = make_job(app_ctx, 'analyze')
    app_ctx.db.session.get(app_ctx.Job, job_id).status = 'running'
    app_ctx.db.session.commit()
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', analyze)
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    app_ctx._run_analyze_job(job_id, 'https://x.test/')

    assert seen['stage_in_db'] == 'Downloading 5 page resources'
    assert seen['api'] == {'jobId': job_id, 'reportId': None, 'type': 'analyze', 'status': 'running',
                              'stage': 'Downloading 5 page resources'}
    finished = client.get(f'/jobs/{job_id}').get_json()
    assert finished['status'] == 'done' and 'stage' not in finished
    assert job_of(app_ctx, job_id).stage is None


def test_compare_clears_its_stage_when_it_finishes(app_ctx, analyzer):
    analyzer.plan.update({'https://a.example': full_result(), 'https://b.example': full_result()})
    job_id = make_job(app_ctx)
    app_ctx._run_compare_job(job_id, ['https://a.example', 'https://b.example'])
    assert job_of(app_ctx, job_id).stage is None


def test_compare_clears_its_stage_when_it_fails(app_ctx, analyzer):
    analyzer.plan.update({'https://a.example': BLOCKED, 'https://b.example': BLOCKED})
    job_id = make_job(app_ctx)
    app_ctx._run_compare_job(job_id, ['https://a.example', 'https://b.example'])
    assert job_of(app_ctx, job_id).status == 'error' and job_of(app_ctx, job_id).stage is None


@pytest.mark.parametrize('status', ['done', 'error'])
def test_finished_jobs_never_report_a_stage_even_if_one_was_left_behind(client, app_ctx, status):
    job = app_ctx.Job(job_type='analyze', status=status, stage='Measuring Core Web Vitals',
                      result_data=json.dumps({}), error='x')
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    assert 'stage' not in client.get(f'/jobs/{job.id}').get_json()


def test_queued_jobs_report_their_stage_only_once_one_is_set(client, app_ctx):
    waiting = app_ctx.Job(job_type='analyze', status='queued')
    started = app_ctx.Job(job_type='analyze', status='running', stage='Fetching the page')
    app_ctx.db.session.add_all([waiting, started])
    app_ctx.db.session.commit()
    assert 'stage' not in client.get(f'/jobs/{waiting.id}').get_json()
    assert client.get(f'/jobs/{started.id}').get_json()['stage'] == 'Fetching the page'


def test_persisting_announces_the_recommendation_step(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    stages = []
    app_ctx._persist_analysis('https://x.test/', full_result(), stages.append)
    assert stages == ['Writing recommendations']


def test_compare_prefixes_stages_with_the_site(app_ctx, monkeypatch):
    release = threading.Event()

    def fake(url, allow_partial=False, progress=None):
        progress('measuring')
        release.wait(10)
        return full_result()

    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', fake)
    job_id = make_job(app_ctx)
    runner = threading.Thread(target=app_ctx._run_compare_job, args=(job_id, ['https://a.example', 'https://b.example']))
    runner.start()
    seen, deadline = '', time.time() + 10
    while time.time() < deadline and not ('(a.example)' in seen and '(b.example)' in seen):
        seen = job_of(app_ctx, job_id).stage or ''
        time.sleep(0.05)
    release.set()
    runner.join(15)
    assert 'Site 1 of 2 (a.example): measuring' in seen
    assert 'Site 2 of 2 (b.example): measuring' in seen


def test_very_long_stage_text_is_truncated_to_fit_the_column(app_ctx):
    job_id = make_job(app_ctx)
    app_ctx._job_progress(app_ctx.db.session.get(app_ctx.Job, job_id))('x' * 500)
    assert len(job_of(app_ctx, job_id).stage) == 200
