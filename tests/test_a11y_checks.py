"""The accessibility audit: how axe's findings become checks and a score, and how that travels through the app."""
import pytest

import a11y_checks
import browser_metrics
from tests.helpers import full_result


def rule(rule_id, impact=None, help_text=None, nodes=1, helpUrl=None):
    return {'id': rule_id, 'impact': impact, 'help': help_text or f'{rule_id} help',
            'helpUrl': helpUrl or f'https://dequeuniversity.com/rules/axe/4/{rule_id}',
            'nodes': [{'target': [f'#el{i}']} for i in range(nodes)]}


def passes(count):
    return [{'id': f'ok-{i}', 'impact': None, 'help': f'Rule {i}'} for i in range(count)]


# ---- the score

def test_no_problems_scores_100_and_lists_every_passing_rule():
    result = a11y_checks.run_a11y_checks({'violations': [], 'passes': passes(4)})
    assert result['score'] == 100
    assert [c['status'] for c in result['checks']] == ['pass'] * 4
    assert result['checks'][0] == {'id': 'a11y_ok-0', 'label': 'Rule 0', 'status': 'pass', 'detail': 'No problems found.'}


@pytest.mark.parametrize('impact,expected', [('critical', 75), ('serious', 81), ('moderate', 91), ('minor', 97)])
def test_one_failed_rule_costs_points_by_its_impact(impact, expected):
    # 10 passing rules are worth 30 points; a critical failure adds 10 against them (30/40), a minor one only 1 (30/31)
    result = a11y_checks.run_a11y_checks({'violations': [rule('x', impact)], 'passes': passes(10)})
    assert result['score'] == expected


def test_a_rule_counts_once_however_many_elements_break_it():
    one = a11y_checks.run_a11y_checks({'violations': [rule('x', 'serious', nodes=1)], 'passes': passes(10)})
    many = a11y_checks.run_a11y_checks({'violations': [rule('x', 'serious', nodes=40)], 'passes': passes(10)})
    assert one['score'] == many['score']
    assert '40 elements affected' in many['checks'][0]['detail'] and '1 element affected' in one['checks'][0]['detail']


def test_critical_and_serious_are_failures_and_moderate_and_minor_are_warnings():
    result = a11y_checks.run_a11y_checks({'violations': [rule('a', 'critical'), rule('b', 'serious'), rule('c', 'moderate'),
                                                         rule('d', 'minor')], 'passes': passes(2)})
    assert {c['id']: c['status'] for c in result['checks']} == {
        'a11y_a': 'fail', 'a11y_b': 'fail', 'a11y_c': 'warn', 'a11y_d': 'warn', 'a11y_ok-0': 'pass', 'a11y_ok-1': 'pass'}


def test_the_worst_problems_come_first():
    result = a11y_checks.run_a11y_checks({'violations': [rule('m', 'minor'), rule('c', 'critical'), rule('s', 'serious')],
                                          'passes': passes(1)})
    assert [c['id'] for c in result['checks']][:3] == ['a11y_c', 'a11y_s', 'a11y_m']


def test_the_detail_gives_a_selector_the_impact_and_where_to_learn_how_to_fix_it():
    [check] = a11y_checks.run_a11y_checks({'violations': [rule('image-alt', 'critical', 'Images must have alternative text')],
                                           'passes': []})['checks']
    assert check['label'] == 'Images must have alternative text'
    assert check['detail'] == ('1 element affected, for example #el0. Impact: critical. '
                               'How to fix: https://dequeuniversity.com/rules/axe/4/image-alt')


def test_nothing_from_the_audited_page_can_make_the_text_unbounded():
    hostile = rule('x' * 80, 'serious', 'H' * 500)
    hostile['nodes'] = [{'target': [['#frame', '.' + 'y' * 600]]}]
    [check] = a11y_checks.run_a11y_checks({'violations': [hostile], 'passes': passes(3)})['checks'][:1]
    assert len(check['id']) <= 50 and len(check['label']) <= 100 and len(check['detail']) <= 400


@pytest.mark.parametrize('raw', [None, {}, {'violations': [], 'passes': []}, 'junk', {'violations': 'x', 'passes': 3},
                                 {'violations': [{'no': 'id'}, 7], 'passes': [None]}])
def test_a_missing_empty_or_garbled_audit_gives_no_score_instead_of_a_wrong_one(raw):
    assert a11y_checks.run_a11y_checks(raw) is None


def test_a_rule_with_an_unknown_impact_counts_as_moderate_and_a_warning():
    result = a11y_checks.run_a11y_checks({'violations': [rule('x', None)], 'passes': passes(1)})
    assert result['checks'][0]['status'] == 'warn' and result['score'] == 50     # 3 points earned against 3 lost


# ---- running it in the browser step

class FakePage:
    url = 'https://x.test/'


def test_a_failed_audit_never_breaks_the_browser_measurements(monkeypatch):
    monkeypatch.setattr(browser_metrics, 'Axe', lambda: (_ for _ in ()).throw(RuntimeError('axe broke')))
    assert browser_metrics._run_accessibility_audit(FakePage()) is None


def test_the_audit_keeps_only_what_the_score_needs(monkeypatch):
    response = {'violations': [{'id': 'x', 'impact': 'serious', 'help': 'h', 'helpUrl': 'u', 'description': 'long',
                                'nodes': [{'target': ['a'], 'html': '<b>big</b>'}] * 80}],
                'passes': [{'id': 'p', 'impact': None, 'help': 'ok', 'nodes': [{'html': 'x'}] * 500}]}

    class FakeAxe:
        def run(self, page, options=None):
            self.options = options
            return type('R', (), {'response': response})()
    fake = FakeAxe()
    monkeypatch.setattr(browser_metrics, 'Axe', lambda: fake)
    raw = browser_metrics._run_accessibility_audit(FakePage())
    assert fake.options == {'resultTypes': ['violations', 'passes']}
    assert raw['violations'][0] == {'id': 'x', 'impact': 'serious', 'help': 'h', 'helpUrl': 'u',
                                    'nodes': [{'target': ['a']}] * 50}               # no HTML kept, nodes capped
    assert raw['passes'] == [{'id': 'p', 'impact': None, 'help': 'ok', 'helpUrl': None}]


# ---- through the analyzer

def test_analyze_website_returns_the_accessibility_group_and_keeps_it_out_of_the_web_vitals(app_ctx, monkeypatch):
    import performance_analyzer as pa
    raw = {'violations': [rule('image-alt', 'critical')], 'passes': passes(5)}
    vitals = {'lcp': 1000, 'cls': 0.0, 'inp': 50, 'renderedWordCount': 120, 'accessibility': raw}
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: vitals)
    monkeypatch.setattr(pa, '_pagespeed_or_error', lambda url: None)
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, 'run_geo_checks', lambda *a: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, '_timed_get', lambda url: (type('R', (), {
        'status_code': 200, 'url': url, 'headers': {}, 'raise_for_status': lambda self: None})(),
        b'<html><body>hi</body></html>', 0.1, 0.2))
    monkeypatch.setattr(pa, '_blocked_reason', lambda response, soup: None)
    monkeypatch.setattr(pa, '_resource_urls', lambda soup, url: [])
    result = pa._analyze_directly('https://x.test/')
    assert result['a11y']['score'] == 60 and result['a11y']['checks'][0]['id'] == 'a11y_image-alt'   # 15 of 25 points
    assert 'accessibility' not in result['coreWebVitals']


def test_when_the_browser_cannot_audit_the_result_has_no_accessibility_group(app_ctx, monkeypatch):
    import performance_analyzer as pa
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: {'lcp': 1, 'cls': 0, 'inp': 1, 'renderedWordCount': 5,
                                                                    'accessibility': None})
    monkeypatch.setattr(pa, '_pagespeed_or_error', lambda url: None)
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, 'run_geo_checks', lambda *a: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, '_timed_get', lambda url: (type('R', (), {
        'status_code': 200, 'url': url, 'headers': {}, 'raise_for_status': lambda self: None})(),
        b'<html><body>hi</body></html>', 0.1, 0.2))
    monkeypatch.setattr(pa, '_blocked_reason', lambda response, soup: None)
    monkeypatch.setattr(pa, '_resource_urls', lambda soup, url: [])
    assert pa._analyze_directly('https://x.test/')['a11y'] is None


# ---- stored, and followed over time

def with_a11y(score, checks=()):
    result = full_result()
    result['a11y'] = {'score': score, 'checks': list(checks)}
    return result


def check_row(check_id, status):
    return {'id': check_id, 'label': check_id.upper(), 'status': status, 'detail': 'd'}


def test_the_score_and_each_rule_are_stored_with_the_analysis(app_ctx):
    site, _ = app_ctx._persist_analysis('https://x.test/', with_a11y(72, [check_row('a11y_image-alt', 'fail'),
                                                                          check_row('a11y_ok', 'pass')]))
    assert site.a11y_score == 72
    assert {(c.category, c.check_id, c.status) for c in site.checks if c.category == 'a11y'} == {
        ('a11y', 'a11y_image-alt', 'fail'), ('a11y', 'a11y_ok', 'pass')}
    latest = app_ctx._get_latest_analysis('https://x.test/')
    assert latest['a11yScore'] == 72 and any(c['category'] == 'a11y' for c in latest['measuredByCode'])


def test_an_analysis_without_the_audit_stores_no_score(app_ctx):
    site, _ = app_ctx._persist_analysis('https://x.test/', full_result())
    assert site.a11y_score is None and not [c for c in site.checks if c.category == 'a11y']
    assert app_ctx._get_latest_analysis('https://x.test/')['a11yScore'] is None


def two_runs(app_ctx, before, after, before_checks=(), after_checks=()):
    first, _ = app_ctx._persist_analysis('https://x.test/', with_a11y(before, before_checks))
    second, _ = app_ctx._persist_analysis('https://x.test/', with_a11y(after, after_checks))
    return first, second


def test_an_accessibility_drop_past_the_threshold_raises_an_alert_and_says_why(app_ctx):
    first, second = two_runs(app_ctx, 90, 60, [check_row('a11y_image-alt', 'pass'), check_row('a11y_label', 'pass')],
                             [check_row('a11y_image-alt', 'fail'), check_row('a11y_label', 'warn')])
    assert 'Accessibility score dropped from 90 to 60' in app_ctx._detect_regression(first, second)
    assert app_ctx.tracking._explain_regression(first, second) == [
        'Why accessibility fell: A11Y_IMAGE-ALT pass → fail, A11Y_LABEL pass → warn']


def test_a_small_change_or_a_missing_score_is_not_an_alert(app_ctx):
    first, second = two_runs(app_ctx, 90, 88)
    assert app_ctx._detect_regression(first, second) is None
    old, _ = app_ctx._persist_analysis('https://y.test/', full_result())      # before the audit existed
    new, _ = app_ctx._persist_analysis('https://y.test/', with_a11y(10))
    assert app_ctx._detect_regression(old, new) is None


def test_alert_messages_and_the_digest_show_the_accessibility_score(app_ctx):
    import chat_alerts
    import digest
    payload = {'url': 'https://x.test/', 'issues': [], 'seoScore': 80, 'geoScore': 70, 'pagespeedScore': 60, 'a11yScore': 55}
    assert chat_alerts.slack_body(payload)['text'].splitlines()[-1] == 'SEO 80 · AI search 70 · PageSpeed 60 · Accessibility 55'
    first, second = two_runs(app_ctx, 70, 75)
    assert digest._scores_line(second, first).endswith('Accessibility 75 (+5)')


def test_the_tracked_list_and_the_export_carry_the_score(app_ctx, client):
    two_runs(app_ctx, 70, 75)
    tracked = app_ctx.TrackedUrl(url='https://x.test/', frequency='daily', user_id=None)
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()
    history = client.get('/tracked').get_json()[0]['scoreHistory']
    assert [h['a11yScore'] for h in history] == [70, 75]
    user = app_ctx.create_user('alice@example.com', 'correct horse battery')[0]
    app_ctx.Website.query.update({'user_id': user.id})
    app_ctx.db.session.commit()
    assert [a['a11yScore'] for a in app_ctx.accounts.export_account(user)['analyses']] == [70, 75]


# ---- a rule that some elements pass and others break

def test_a_partly_failing_rule_is_listed_and_scored_as_the_failure_only():
    result = a11y_checks.run_a11y_checks({'violations': [rule('x', 'serious')], 'passes': [{'id': 'x'}, *passes(10)]})
    assert [c['status'] for c in result['checks'] if c['id'] == 'a11y_x'] == ['fail']
    assert result['score'] == 81     # 30 points earned against 7 lost, none for the rule that failed


def saved_twice(rule_id, status='fail', impact='serious'):
    """The two rows an older run saved for such a rule, in the order it saved them."""
    return [{'id': rule_id, 'label': rule_id.upper(), 'status': status, 'detail': f'2 elements affected. Impact: {impact}.'},
            check_row(rule_id, 'pass')]


def test_two_older_runs_of_an_unchanged_page_raise_no_alert(app_ctx):
    first, second = two_runs(app_ctx, 90, 90, saved_twice('a11y_contrast'), saved_twice('a11y_contrast'))
    assert app_ctx._detect_regression(first, second) is None


def test_the_recount_after_an_older_run_raises_no_alert_or_budget_breach(app_ctx):
    # saved as 47 with the failing rules counted as passes too; counted properly, the same page is 26
    old = [*saved_twice('a11y_contrast'), *saved_twice('a11y_list'), check_row('a11y_ok', 'pass'), check_row('a11y_ok2', 'pass'),
           *saved_twice('a11y_region', 'warn', 'moderate')]
    new = [c for c in old if not (c['status'] == 'pass' and c['id'] in ('a11y_contrast', 'a11y_list', 'a11y_region'))]
    first, second = two_runs(app_ctx, 47, 26, old, new)
    assert a11y_checks.stored_score([c for c in first.checks if c.category == 'a11y']) == 26     # 6 points earned against 17 lost
    assert app_ctx._detect_regression(first, second) is None
    assert app_ctx.tracking._explain_regression(first, second) == []
    assert app_ctx.tracking._newly_over_budget({'a11y': 40}, first, second) == []


def test_a_real_drop_after_an_older_run_still_alerts(app_ctx):
    old = [*saved_twice('a11y_contrast'), check_row('a11y_label', 'pass'), check_row('a11y_ok', 'pass')]
    new = [old[0], {**check_row('a11y_label', 'fail'), 'detail': '1 element affected. Impact: critical.'},
           check_row('a11y_ok', 'pass')]
    first, second = two_runs(app_ctx, 56, 15, old, new)
    assert app_ctx._detect_regression(first, second) == [
        'Accessibility score dropped from 46 to 15', 'A11Y_LABEL regressed from pass to fail']
    assert app_ctx.tracking._explain_regression(first, second) == ['Why accessibility fell: A11Y_LABEL pass → fail']
    assert [b['key'] for b in app_ctx.tracking._newly_over_budget({'a11y': 40}, first, second)] == ['a11y']


# ---- the AI recommendations may cite it

def test_recommendations_see_the_accessibility_findings_and_may_cite_a_failed_rule():
    import agent
    analysis = {**full_result(), 'a11y': {'score': 50, 'checks': [check_row('a11y_image-alt', 'fail'),
                                                                  check_row('a11y_ok', 'pass')]}}
    catalogue = agent._evidence_catalogue(analysis)
    assert catalogue['a11y_image-alt'] == 'A11Y_IMAGE-ALT' and 'a11y_ok' not in catalogue    # a passed rule cannot be cited
    assert 'accessibility audit' in agent.RECOMMENDATION_SYSTEM_PROMPT
