"""Accessibility audit: the findings of the axe-core engine (run in the analyzer's own headless browser) shaped like the
SEO and GEO groups, so the rest of the app can score, store, compare and display them the same way.

Automated tools find only part of what makes a page hard to use (people with disabilities, keyboards, screen readers),
so a high score here is not a certificate of accessibility; the page says so wherever the score is shown.

How the score works. Every axe rule that applied to the page is one check. A rule with no problems is a pass worth 3
points. A rule with problems is a failure worth its impact in points: critical 10, serious 7, moderate 3, minor 1. The
score is the passing points as a share of all points. So one critical failure among thirty passed rules costs about
10 points and one minor one about 1. A rule counts once however many elements break it, and the count is in the detail.
Critical and serious problems are shown as failures, moderate and minor ones as warnings.
"""
from typing import Any

PASS_POINTS = 3
IMPACT_POINTS = {'critical': 10, 'serious': 7, 'moderate': 3, 'minor': 1}
FAILING_IMPACTS = ('critical', 'serious')
IMPACT_ORDER = {'critical': 0, 'serious': 1, 'moderate': 2, 'minor': 3}
LABEL_MAX, DETAIL_MAX = 100, 400


def _check(rule_id, label, status, detail):
    return {'id': f'a11y_{rule_id}'[:50], 'label': ' '.join(label.split())[:LABEL_MAX] or rule_id, 'status': status,
            'detail': detail[:DETAIL_MAX]}


def _example(nodes):
    """The first element's selector, as text, so a developer can find it. Only what axe reported, never markup."""
    for node in nodes:
        target = node.get('target')
        if isinstance(target, list) and target:
            return str(target[-1] if not isinstance(target[-1], list) else target[-1][-1])[:120]
    return None


def _rules(value):
    """The usable rule entries of a list from the audit; anything else (not a list, entries without an id) is ignored."""
    return [rule for rule in value if isinstance(rule, dict) and rule.get('id')] if isinstance(value, list) else []


def run_a11y_checks(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """{'score', 'checks'} from axe's violations and passes, or None when the audit could not run (or no rule applied)."""
    if not isinstance(raw, dict):
        return None
    violations, passes = _rules(raw.get('violations')), _rules(raw.get('passes'))

    checks = []
    penalty = 0
    for rule in sorted(violations, key=lambda v: (IMPACT_ORDER.get(v.get('impact'), 9), v['id'])):
        impact = rule.get('impact')
        penalty += IMPACT_POINTS.get(impact, 3)
        nodes = rule.get('nodes') or []
        count = len(nodes)
        example = _example(nodes)
        detail = (f'{count} element{"" if count == 1 else "s"} affected' + (f', for example {example}' if example else '')
                  + f'. Impact: {impact or "unknown"}.' + (f' How to fix: {rule["helpUrl"]}' if rule.get('helpUrl') else ''))
        checks.append(_check(rule['id'], str(rule.get('help') or rule['id']),
                             'fail' if impact in FAILING_IMPACTS else 'warn', detail))
    for rule in sorted(passes, key=lambda p: p['id']):
        checks.append(_check(rule['id'], str(rule.get('help') or rule['id']), 'pass', 'No problems found.'))

    earned = PASS_POINTS * len(passes)
    total = earned + penalty
    if total == 0:
        return None
    return {'score': round(100 * earned / total), 'checks': checks}
