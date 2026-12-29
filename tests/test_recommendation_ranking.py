"""Recommendations carry impact, effort and evidence, and the quick wins come first."""
import json
from types import SimpleNamespace

import agent

ANALYSIS = {
    'ttfb': 0.3, 'loadTime': 1.2, 'pageWeight': 1000, 'totalWeight': 5000, 'requestCount': 4,
    'coreWebVitals': {'lcp': 2000}, 'pagespeed': {'performanceScore': 80}, 'slowResources': [],
    'seo': {'score': 50, 'checks': [{'id': 'title', 'label': 'Title tag', 'status': 'fail'},
                                    {'id': 'canonical', 'label': 'Canonical tag', 'status': 'pass'}]},
    'geo': {'score': 40, 'checks': [{'id': 'llms_txt', 'label': 'llms.txt', 'status': 'warn'}]},
}


def rec(issue, impact=None, effort=None, evidence=None, priority=1):
    item = {'priority': priority, 'issue': issue, 'impact': 'i', 'fix': 'f'}
    if impact:
        item['impactLevel'] = impact
    if effort:
        item['effort'] = effort
    if evidence is not None:
        item['evidence'] = evidence
    return item


def test_quick_wins_come_first_and_priorities_are_renumbered():
    ranked = agent.normalize_recommendations([
        rec('big job', 'high', 'high', priority=1),
        rec('quick win', 'medium', 'low', priority=2),
        rec('best', 'high', 'low', priority=3),
        rec('chore', 'low', 'high', priority=4),
    ], ANALYSIS)
    assert [r['issue'] for r in ranked] == ['best', 'quick win', 'big job', 'chore']
    assert [r['priority'] for r in ranked] == [1, 2, 3, 4]


def test_ties_keep_the_order_the_model_gave():
    ranked = agent.normalize_recommendations([rec('a', 'medium', 'medium'), rec('b', 'high', 'high'),
                                              rec('c', 'low', 'low')], ANALYSIS)
    assert [r['issue'] for r in ranked] == ['a', 'b', 'c']


def test_evidence_keeps_only_real_failed_or_warned_checks_and_metrics_and_names_them():
    [out] = agent.normalize_recommendations([rec('x', 'high', 'low', evidence=[
        'title', 'llms_txt', 'lcp', 'canonical', 'made_up', 'title', 7, None])], ANALYSIS)
    assert out['evidence'] == [{'id': 'title', 'label': 'Title tag'}, {'id': 'llms_txt', 'label': 'llms.txt'},
                               {'id': 'lcp', 'label': 'Largest Contentful Paint'}]   # a passed check cannot be cited


def test_no_valid_evidence_means_no_evidence_key_and_the_cap_is_five():
    [none] = agent.normalize_recommendations([rec('x', 'high', 'low', evidence=['nope', 'also nope'])], ANALYSIS)
    assert 'evidence' not in none
    many = ['ttfb', 'loadTime', 'pageWeight', 'totalWeight', 'requestCount', 'lcp', 'cls']
    [capped] = agent.normalize_recommendations([rec('x', evidence=many)], ANALYSIS)
    assert len(capped['evidence']) == 5


def test_levels_are_normalised_and_invalid_ones_dropped():
    [out] = agent.normalize_recommendations([rec('x', ' HIGH ', 'Low')], ANALYSIS)
    assert (out['impactLevel'], out['effort']) == ('high', 'low')
    [bad] = agent.normalize_recommendations([rec('x', 'huge', 'trivial')], ANALYSIS)
    assert 'impactLevel' not in bad and 'effort' not in bad


def test_without_levels_the_list_comes_back_unchanged_in_order_and_priority():
    original = [rec('b', priority=2), rec('a', priority=1)]
    assert agent.normalize_recommendations(original, ANALYSIS) == original


def test_odd_entries_are_tolerated():
    out = agent.normalize_recommendations(['text', None, rec('x', 'high', 'low')], ANALYSIS)
    assert out[0]['issue'] == 'x' and 'text' in out and None in out


def test_the_prompt_asks_for_the_new_fields_and_the_real_pipeline_applies_them(monkeypatch):
    for word in ('impactLevel', 'effort', 'evidence', 'high-impact, low-effort'):
        assert word in agent.RECOMMENDATION_SYSTEM_PROMPT
    raw = [rec('slow', 'high', 'high', ['loadTime'], 1), rec('title', 'high', 'low', ['title', 'nope'], 2)]
    reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=json.dumps({'recommendations': raw}), tool_calls=None))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: reply)))
    monkeypatch.setattr(agent, '_get_client', lambda: client)
    monkeypatch.setattr(agent, '_spend_allowed', lambda: True)
    result = agent.generate_recommendations('u', ANALYSIS)
    assert [r['issue'] for r in result] == ['title', 'slow']
    assert result[0]['evidence'] == [{'id': 'title', 'label': 'Title tag'}]
