"""Checks against the real internet and a real Chromium. These are what the nightly workflow runs.

Everything else uses fakes, so it cannot notice when a real site changes shape, when Chromium or
Playwright drift apart, or when a library update changes how pages are fetched. Run them yourself with
`pytest -m live`. They use only example.com / example.org (kept stable by IANA) and an address that can
never resolve, so a failure means this app or its environment changed, not that a website did.
"""
import json

import pytest

import performance_analyzer as pa

pytestmark = pytest.mark.live

STABLE = 'https://example.com'
OTHER = 'https://example.org'


def test_a_real_page_is_analyzed_end_to_end():
    result = pa.analyze_website(STABLE)
    assert result['loadTime'] > 0 and result['ttfb'] > 0 and result['requestCount'] >= 1
    assert result['pageWeight'] > 0
    assert isinstance(result['seo']['score'], int) and result['seo']['checks']
    assert isinstance(result['geo']['score'], int) and result['geo']['checks']
    assert {'title', 'headings'} <= {c['id'] for c in result['seo']['checks']}
    assert result['headers']  # the response headers were summarized


def test_chromium_really_measures_core_web_vitals():
    vitals = pa.analyze_website(STABLE)['coreWebVitals']
    assert vitals.get('unavailableReason') is None, vitals.get('unavailableReason')
    assert vitals['lcp'] is not None and vitals['lcp'] > 0
    assert vitals['cls'] is not None and vitals['cls'] >= 0
    assert vitals['renderedWordCount'] and vitals['renderedWordCount'] > 0


def test_an_unreachable_site_gives_a_friendly_error(app_ctx):
    job = app_ctx._new_job('analyze', 'https://this-host-does-not-exist.invalid')
    app_ctx._run_analyze_job(job.id, 'https://this-host-does-not-exist.invalid')
    app_ctx.db.session.expire_all()
    job = app_ctx.db.session.get(app_ctx.Job, job.id)
    assert job.status == 'error'
    assert 'Traceback' not in job.error and 'urllib3' not in job.error
    assert any(phrase in job.error for phrase in ('Could not connect', 'did not respond', 'could not be fetched'))


def test_the_whole_job_pipeline_saves_a_real_analysis(app_ctx):
    job = app_ctx._new_job('analyze', STABLE)
    app_ctx._run_analyze_job(job.id, STABLE)
    app_ctx.db.session.expire_all()
    job = app_ctx.db.session.get(app_ctx.Job, job.id)
    assert job.status == 'done', job.error
    result = json.loads(job.result_data)
    assert result['url'] == STABLE and result['seo']['checks']
    saved = app_ctx.Website.query.filter_by(url=STABLE).one()
    assert saved.report_id == job.public_id and saved.checks and saved.seo_score is not None


def test_a_real_comparison_of_two_sites(app_ctx):
    job = app_ctx._new_job('compare')
    app_ctx._run_compare_job(job.id, [STABLE, OTHER])
    app_ctx.db.session.expire_all()
    job = app_ctx.db.session.get(app_ctx.Job, job.id)
    assert job.status == 'done', job.error
    results = json.loads(job.result_data)['results']
    assert [r['url'] for r in results] == [STABLE, OTHER]
    assert all('result' in r for r in results)
    assert app_ctx.Website.query.count() == 2


def test_the_app_serves_a_real_analysis_over_http(app_ctx):
    client = app_ctx.app.test_client()
    queued = client.post('/analyze', json={'param_name': STABLE})
    assert queued.status_code == 202
    app_ctx._run_analyze_job(queued.get_json()['jobId'], STABLE)
    report = client.get(f"/reports/{queued.get_json()['reportId']}").get_json()
    assert report['status'] == 'done' and report['result']['loadTime'] > 0
    assert client.get(f"/reports/{queued.get_json()['reportId']}?download=1").status_code == 200
