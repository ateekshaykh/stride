"""Performance budgets: limits per tracked URL, and an alert when a run newly goes past one."""
import json
from types import SimpleNamespace

import pytest

import budgets
from tests.helpers import full_result

PASSWORD = 'correct horse battery'
URL = 'https://example.com/'


def site(**values):
    defaults = dict(lcp=2000, cls=0.05, inp=100, load_time=1.0, ttfb=0.2, total_weight=900_000, request_count=30,
                    pagespeed_score=90, seo_score=85, geo_score=70, a11y_score=80)
    return SimpleNamespace(**{**defaults, **values})


# ---- validating what was typed

def test_blank_and_missing_limits_mean_no_limit():
    assert budgets.validate({'lcp': '2500', 'cls': '', 'inp': None, 'seo': '  '}) == ({'lcp': 2500}, None)
    assert budgets.validate({}) == ({}, None)


def test_numbers_may_be_text_or_decimals_and_whole_ones_become_integers():
    clean, problem = budgets.validate({'lcp': '2500.0', 'cls': '0.1', 'loadTime': 2.5, 'seo': 80.0})
    assert problem is None and clean == {'lcp': 2500, 'cls': 0.1, 'loadTime': 2.5, 'seo': 80}
    assert isinstance(clean['lcp'], int) and isinstance(clean['cls'], float)


@pytest.mark.parametrize('limits,message', [
    ('nope', 'set of numbers'),
    ({'speed': 3}, 'Unknown limit: speed'),
    ({'lcp': 'fast'}, 'Largest Contentful Paint: please enter a number'),
    ({'lcp': True}, 'please enter a number'),
    ({'lcp': float('nan')}, 'please enter a number'),
    ({'lcp': float('inf')}, 'please enter a number'),
    ({'lcp': 50}, 'use a value from 100 to 60000 ms'),
    ({'cls': 9}, 'use a value from 0 to 5'),
    ({'seo': 0}, 'use a value from 1 to 100'),
    ({'seo': 101}, 'use a value from 1 to 100'),
    ({'totalWeightKb': 5}, 'use a value from 10 to 500000 KB'),
])
def test_bad_limits_are_refused_with_a_message_naming_the_limit(limits, message):
    clean, problem = budgets.validate(limits)
    assert clean is None and message in problem


def test_unreadable_saved_limits_are_ignored():
    for text in (None, '', 'not json', '[1, 2]', '{"lcp": "x", "ghost": 5, "seo": 80}'):
        assert budgets.load(SimpleNamespace(budget_json=text)) in ({}, {'seo': 80})
    assert budgets.load(SimpleNamespace(budget_json='{"lcp": "x", "ghost": 5, "seo": 80}')) == {'seo': 80}


def test_the_catalogue_lists_every_limit_once_with_its_direction_and_unit():
    entries = budgets.catalogue()
    assert [e['key'] for e in entries] == list(budgets.METRICS) and len(entries) == 11
    assert {e['key']: e['kind'] for e in entries}['lcp'] == 'max' and {e['key']: e['kind'] for e in entries}['seo'] == 'min'
    assert set(budgets.GOOGLE_GOOD) == {'lcp', 'cls', 'inp'} and budgets.GOOGLE_GOOD == {'lcp': 2500, 'cls': 0.1, 'inp': 200}
    assert budgets.validate(budgets.GOOGLE_GOOD)[1] is None


# ---- where a run stands

def test_a_maximum_is_over_only_when_exceeded_and_a_minimum_only_when_fallen_short():
    status = {i['key']: i['over'] for i in budgets.evaluate(
        {'lcp': 2000, 'inp': 99, 'seo': 85, 'geo': 71}, site())}
    assert status == {'lcp': False, 'inp': True, 'seo': False, 'geo': True}      # equal is within, in both directions


def test_the_weight_limit_is_in_kilobytes_and_every_value_has_readable_text():
    items = {i['key']: i for i in budgets.evaluate({'totalWeightKb': 800, 'lcp': 2500, 'loadTime': 1.5, 'cls': 0.1}, site())}
    assert items['totalWeightKb']['over'] is True and items['totalWeightKb']['actualText'] == '900 KB'
    assert items['totalWeightKb']['limitText'] == 'at most 800 KB'
    assert items['lcp']['actualText'] == '2000 ms' and items['loadTime']['actualText'] == '1.0 s'
    assert items['cls']['limitText'] == 'at most 0.1' and budgets.evaluate({'seo': 90}, site())[0]['limitText'] == 'at least 90'
    assert budgets.evaluate({'totalWeightKb': 5000}, site(total_weight=2_400_000))[0]['actualText'] == '2.4 MB'


def test_a_measurement_the_run_does_not_have_is_neither_within_nor_over():
    [item] = budgets.evaluate({'inp': 200}, site(inp=None))
    assert item['over'] is None and item['actualText'] is None
    assert budgets.evaluate({'lcp': 2500}, None)[0]['over'] is None          # not analyzed yet


# ---- when to alert

def test_only_a_newly_broken_limit_alerts_not_one_that_stays_broken():
    budget = {'lcp': 2500, 'seo': 80}
    good, slow = site(), site(lcp=3400)
    assert [i['key'] for i in budgets.new_breaches(budget, good, slow)] == ['lcp']        # crossed now
    assert budgets.new_breaches(budget, slow, site(lcp=3600)) == []                       # still over: no repeat
    assert budgets.new_breaches(budget, slow, good) == []                                 # back within: nothing to say
    assert [i['key'] for i in budgets.new_breaches(budget, good, slow)] == ['lcp']        # and over again: alert again


def test_the_first_ever_run_alerts_if_it_is_already_over_and_unmeasured_limits_never_do():
    assert [i['key'] for i in budgets.new_breaches({'lcp': 2500}, None, site(lcp=9000))] == ['lcp']
    assert budgets.new_breaches({'inp': 200}, site(), site(inp=None)) == []
    assert budgets.new_breaches({}, site(), site(lcp=99999)) == []


def test_the_alert_lines_say_over_or_under_with_the_numbers():
    over = budgets.new_breaches({'lcp': 2500}, site(), site(lcp=3400))[0]
    under = budgets.new_breaches({'seo': 90}, site(seo_score=95), site(seo_score=70))[0]
    assert budgets.issue_text(over) == 'Over budget: Largest Contentful Paint is 3400 ms (at most 2500 ms)'
    assert budgets.issue_text(under) == 'Under budget: SEO score is 70 (at least 90)'


# ---- the app

@pytest.fixture
def tracked(app_ctx):
    row = app_ctx.TrackedUrl(url=URL, frequency='daily', user_id=None, webhook_url='https://hooks.example/a')
    app_ctx.db.session.add(row)
    app_ctx.db.session.commit()
    return row


def add_run(app_ctx, user_id=None, **values):
    fields = dict(load_time=1.0, ttfb=0.2, page_weight=1, total_weight=900_000, request_count=30, lcp=2000, cls=0.05,
                  inp=100, seo_score=85, geo_score=70, pagespeed_score=90)
    run = app_ctx.Website(url=URL, user_id=user_id, **{**fields, **values})
    app_ctx.db.session.add(run)
    app_ctx.db.session.commit()
    return run


def test_saving_a_budget_returns_where_the_latest_run_stands_and_clearing_it_removes_it(app_ctx, client, tracked):
    add_run(app_ctx, lcp=3000)
    saved = client.put(f'/tracked/{tracked.id}/budget', json={'limits': {'lcp': '2500', 'seo': 80, 'cls': ''}})
    assert saved.status_code == 200
    body = saved.get_json()
    assert body['budget'] == {'lcp': 2500, 'seo': 80} and [(i['key'], i['over']) for i in body['status']] == [('lcp', True), ('seo', False)]
    listed = client.get('/tracked').get_json()[0]
    assert listed['budget'] == {'lcp': 2500, 'seo': 80} and listed['budgetStatus'][0]['actualText'] == '3000 ms'
    assert client.put(f'/tracked/{tracked.id}/budget', json={'limits': {}}).get_json()['budget'] == {}
    assert client.get('/tracked').get_json()[0]['budget'] == {} and app_ctx.db.session.get(app_ctx.TrackedUrl, tracked.id).budget_json is None


def test_a_bad_budget_is_refused_and_leaves_the_saved_one_alone(app_ctx, client, tracked):
    client.put(f'/tracked/{tracked.id}/budget', json={'limits': {'lcp': 2500}})
    bad = client.put(f'/tracked/{tracked.id}/budget', json={'limits': {'lcp': 5}})
    assert bad.status_code == 400 and 'use a value from 100' in bad.get_json()['error']
    assert client.put(f'/tracked/{tracked.id}/budget', json={}).status_code == 400
    assert client.get('/tracked').get_json()[0]['budget'] == {'lcp': 2500}


def test_the_tracked_list_works_with_a_budget_before_any_run_exists(app_ctx, client, tracked):
    client.put(f'/tracked/{tracked.id}/budget', json={'limits': {'lcp': 2500}})
    [item] = client.get('/tracked').get_json()[0]['budgetStatus']
    assert item['over'] is None


def test_the_metric_list_is_served_for_the_form(client):
    reply = client.get('/budget-metrics').get_json()
    assert len(reply['metrics']) == 11 and reply['googleGood'] == {'lcp': 2500, 'cls': 0.1, 'inp': 200}


def test_one_account_cannot_set_anothers_budget(app_ctx):
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    app_ctx.create_user('bob@example.com', PASSWORD)
    row = app_ctx.TrackedUrl(url=URL, frequency='daily', user_id=alice.id)
    app_ctx.db.session.add(row)
    app_ctx.db.session.commit()
    bob = app_ctx.app.test_client()
    bob.post('/login', data={'email': 'bob@example.com', 'password': PASSWORD})
    assert bob.put(f'/tracked/{row.id}/budget', json={'limits': {'lcp': 2500}}).status_code == 404
    assert app_ctx.app.test_client().put(f'/tracked/{row.id}/budget', json={'limits': {}}).status_code == 401
    assert app_ctx.db.session.get(app_ctx.TrackedUrl, row.id).budget_json is None


# ---- through a real crawl

@pytest.fixture
def crawl(app_ctx, monkeypatch, tracked):
    sent = []
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda *a: [])
    monkeypatch.setattr(app_ctx.tracking, '_send_webhook_alert', lambda *args, **kw: sent.append(args))

    def run(lcp, budget=None, **scores):
        result = full_result(**scores)
        result['coreWebVitals']['lcp'] = lcp
        monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False: result)
        if budget is not None:
            app_ctx.db.session.get(app_ctx.TrackedUrl, tracked.id).budget_json = json.dumps(budget)
            app_ctx.db.session.commit()
        app_ctx._crawl_tracked_url(tracked.id)
        return sent[-1][3] if sent else None
    run.sent = sent
    return run


def test_a_crawl_alerts_when_a_limit_is_newly_broken_and_stays_quiet_while_it_remains_broken(app_ctx, crawl):
    add_run(app_ctx, lcp=2000)
    assert crawl(3400, {'lcp': 2500}) == ['Over budget: Largest Contentful Paint is 3400 ms (at most 2500 ms)']
    assert len(crawl.sent) == 1
    crawl(3600)                                         # still over
    assert len(crawl.sent) == 1
    crawl(2000)                                         # back within
    assert len(crawl.sent) == 1
    assert crawl(4000)[0].startswith('Over budget')    # over again
    assert len(crawl.sent) == 2


def test_a_budget_alert_travels_with_a_score_regression_in_one_message(app_ctx, crawl):
    add_run(app_ctx, lcp=2000)
    issues = crawl(3400, {'lcp': 2500}, seo=20)
    assert any(i.startswith('SEO score dropped') for i in issues) and any(i.startswith('Over budget') for i in issues)
    assert len(crawl.sent) == 1


def test_no_budget_and_no_problem_means_no_alert(app_ctx, crawl):
    add_run(app_ctx, lcp=2000)
    assert crawl(9000) is None and crawl.sent == []


def test_the_budget_applies_to_the_run_now_path_too(app_ctx, client, crawl, monkeypatch, tracked):
    add_run(app_ctx, lcp=2000)
    app_ctx.db.session.get(app_ctx.TrackedUrl, tracked.id).budget_json = json.dumps({'lcp': 2500})
    app_ctx.db.session.commit()
    monkeypatch.setattr(app_ctx.tracking.executor, 'submit', lambda fn, *a: fn(*a))   # run in place instead of in the background
    result = full_result()
    result['coreWebVitals']['lcp'] = 5000
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False: result)
    assert client.post(f'/tracked/{tracked.id}/run-now').status_code == 202
    assert crawl.sent and crawl.sent[0][3][0].startswith('Over budget')


# ---- the digest and the account's own data

def test_the_digest_lists_the_limits_the_latest_run_is_outside_of(app_ctx):
    import digest
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    row = app_ctx.TrackedUrl(url=URL, frequency='daily', user_id=alice.id, budget_json=json.dumps({'lcp': 1500, 'seo': 50}))
    app_ctx.db.session.add(row)
    add_run(app_ctx, user_id=alice.id)
    app_ctx.db.session.commit()
    [entry] = digest.build_digest(alice, 'weekly')
    assert entry['budget'] == ['Over budget: Largest Contentful Paint is 2000 ms (at most 1500 ms)']
    assert '  Over budget: Largest Contentful Paint is 2000 ms (at most 1500 ms)' in digest.render_lines([entry])
    assert digest.needs_attention([entry]) == 1


def test_the_budget_is_in_the_export(app_ctx):
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    app_ctx.db.session.add(app_ctx.TrackedUrl(url=URL, frequency='daily', user_id=alice.id, budget_json='{"lcp": 2500}'))
    app_ctx.db.session.add(app_ctx.TrackedUrl(url='https://python.org/', frequency='daily', user_id=alice.id))
    app_ctx.db.session.commit()
    assert [t['budget'] for t in app_ctx.accounts.export_account(alice)['trackedUrls']] == [{'lcp': 2500}, None]
