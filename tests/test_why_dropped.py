"""Alerts say what changed behind a score that dropped, not only that it dropped."""
import json
from types import SimpleNamespace

import pytest

import chat_alerts
from tests.helpers import full_result

DEFAULTS = dict(load_time=1.0, ttfb=0.2, page_weight=1000, total_weight=500_000, request_count=20,
                lcp=1800, cls=0.02, inp=90, seo_score=80, geo_score=80, pagespeed_score=80)


@pytest.fixture
def site(app_ctx):
    def add(checks=(), **changes):
        website = app_ctx.Website(url='https://x.test/', **{**DEFAULTS, **changes})
        app_ctx.db.session.add(website)
        for category, check_id, label, status in checks:
            app_ctx.db.session.add(app_ctx.Check(category=category, check_id=check_id, label=label, status=status,
                                                 detail='d', website=website))
        app_ctx.db.session.commit()
        return website
    return add


def explain(app_ctx, previous, current):
    return app_ctx.tracking._explain_regression(previous, current)


def test_nothing_to_explain_without_a_previous_run_or_a_drop(app_ctx, site):
    assert explain(app_ctx, None, site()) == []
    assert explain(app_ctx, site(), site(seo_score=79, geo_score=85)) == []   # within the threshold, or better


def test_an_seo_drop_names_the_checks_that_got_worse(app_ctx, site):
    before = site(checks=[('seo', 'title', 'Title tag', 'pass'), ('seo', 'meta', 'Meta description', 'pass'),
                          ('seo', 'h1', 'Heading hierarchy', 'warn'), ('geo', 'llms', 'llms.txt', 'pass')])
    after = site(seo_score=60, checks=[('seo', 'title', 'Title tag', 'fail'), ('seo', 'meta', 'Meta description', 'warn'),
                                       ('seo', 'h1', 'Heading hierarchy', 'fail'), ('geo', 'llms', 'llms.txt', 'fail')])
    [reason] = explain(app_ctx, before, after)
    assert reason == 'Why SEO fell: Title tag pass → fail, Meta description pass → warn, Heading hierarchy warn → fail'
    assert 'llms.txt' not in reason            # a GEO check does not explain an SEO score


def test_a_geo_drop_names_geo_checks_only(app_ctx, site):
    before = site(checks=[('geo', 'llms', 'llms.txt', 'pass'), ('seo', 'title', 'Title tag', 'pass')])
    after = site(geo_score=40, checks=[('geo', 'llms', 'llms.txt', 'warn'), ('seo', 'title', 'Title tag', 'fail')])
    assert explain(app_ctx, before, after) == ['Why AI search fell: llms.txt pass → warn']


def test_a_drop_with_no_changed_check_says_so_instead_of_guessing(app_ctx, site):
    before = site(checks=[('seo', 'title', 'Title tag', 'pass')])
    after = site(seo_score=50, checks=[('seo', 'title', 'Title tag', 'pass'), ('seo', 'new', 'A new check', 'fail')])
    assert explain(app_ctx, before, after) == ['Why SEO fell: no check changed status']   # a new check has no past to compare


def test_a_long_list_of_changes_is_cut_and_counted(app_ctx, site):
    names = [f'c{i}' for i in range(7)]
    before = site(checks=[('seo', n, n.upper(), 'pass') for n in names])
    after = site(seo_score=10, checks=[('seo', n, n.upper(), 'fail') for n in names])
    [reason] = explain(app_ctx, before, after)
    assert reason.count('→') == 4 and reason.endswith('and 3 more')


def test_a_pagespeed_drop_names_the_measurements_that_got_worse(app_ctx, site):
    before = site()
    after = site(pagespeed_score=50, lcp=3400, load_time=1.1, ttfb=0.9, total_weight=2_400_000, request_count=21)
    [reason] = explain(app_ctx, before, after)
    assert reason == ('Why PageSpeed fell: Largest Contentful Paint 1800 ms → 3400 ms, Time to first byte 0.2 s → 0.9 s, '
                      'Total weight 500 KB → 2.4 MB')
    assert 'Load time' not in reason and 'Requests' not in reason      # only 10% and 5% more: not notably worse


def test_a_pagespeed_drop_without_a_worse_measurement_does_not_blame_one(app_ctx, site):
    [reason] = explain(app_ctx, site(), site(pagespeed_score=50))
    assert reason.startswith('Why PageSpeed fell: no measurement got notably worse')


def test_several_drops_each_get_their_own_line(app_ctx, site):
    before = site(checks=[('seo', 'title', 'Title tag', 'pass'), ('geo', 'llms', 'llms.txt', 'pass')])
    after = site(seo_score=50, geo_score=50, pagespeed_score=50, lcp=4000,
                 checks=[('seo', 'title', 'Title tag', 'fail'), ('geo', 'llms', 'llms.txt', 'fail')])
    reasons = explain(app_ctx, before, after)
    assert [r.split(':')[0] for r in reasons] == ['Why SEO fell', 'Why AI search fell', 'Why PageSpeed fell']


# ---- in the alert

def test_the_alert_carries_the_reasons_in_a_why_list_for_generic_webhooks(app_ctx, site, monkeypatch):
    sent = []
    monkeypatch.setattr(app_ctx.requests, 'post', lambda url, **kw: sent.append(kw) or SimpleNamespace(status_code=200))
    app_ctx._send_webhook_alert('https://hooks.example/a', 'https://x.test/', site(), ['SEO score dropped from 80 to 50'],
                                why=['Why SEO fell: Title tag pass → fail'])
    assert json.loads(sent[0]['data'])['why'] == ['Why SEO fell: Title tag pass → fail']


def test_an_alert_without_reasons_has_no_why_key(app_ctx, site, monkeypatch):
    sent = []
    monkeypatch.setattr(app_ctx.requests, 'post', lambda url, **kw: sent.append(kw) or SimpleNamespace(status_code=200))
    app_ctx._send_webhook_alert('https://hooks.example/a', 'https://x.test/', site(), ['Title regressed from pass to fail'])
    assert 'why' not in json.loads(sent[0]['data'])


def test_slack_and_discord_messages_show_the_reasons_under_the_issues():
    payload = {'url': 'https://x.test/', 'issues': ['SEO score dropped from 80 to 50'], 'seoScore': 50, 'geoScore': 80,
               'pagespeedScore': None, 'why': ['Why SEO fell: Title <b> pass → fail']}
    slack = chat_alerts.slack_body(payload)['text'].splitlines()
    assert slack[1] == '• SEO score dropped from 80 to 50' and slack[2] == 'Why SEO fell: Title &lt;b&gt; pass → fail'
    assert 'Why SEO fell: Title <b> pass → fail' in chat_alerts.discord_body(payload)['content']


def test_a_real_crawl_sends_the_reasons(app_ctx, site, monkeypatch):
    """Through the scheduled crawl itself, not just the helpers."""
    site(checks=[('seo', 'title', 'Title tag', 'pass')], seo_score=90, geo_score=70, pagespeed_score=90)  # the previous run of https://x.test/
    tracked = app_ctx.TrackedUrl(url='https://x.test/', frequency='daily', webhook_url='https://hooks.example/mine')
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()
    result = full_result(seo=40, geo=70, pagespeed=90)
    result['seo']['checks'][0]['status'] = 'fail'
    sent = []
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False: result)
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    monkeypatch.setattr(app_ctx.tracking, '_send_webhook_alert', lambda *args, **kwargs: sent.append(kwargs))
    app_ctx._crawl_tracked_url(tracked.id)
    assert sent == [{'why': ['Why SEO fell: Title tag pass → fail']}]
