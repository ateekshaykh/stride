"""Accessibility audit: the findings of the axe-core engine (run in the analyzer's own headless browser) shaped like the
SEO and GEO groups, so the rest of the app can score, store, compare and display them the same way.

Automated tools find only part of what makes a page hard to use (people with disabilities, keyboards, screen readers),
so a high score here is not a certificate of accessibility; the page says so wherever the score is shown.

How the score works. Every axe rule that applied to the page is one check. A rule with no problems is a pass worth 3
points. A rule with problems is a failure worth its impact in points: critical 10, serious 7, moderate 3, minor 1. axe
lists a rule that some elements pass and others break under both; it counts as the failure only. The score is the
passing points as a share of all points. So one critical failure among thirty passed rules costs about
10 points and one minor one about 1. A rule counts once however many elements break it, and the count is in the detail.
Critical and serious problems are shown as failures, moderate and minor ones as warnings.
"""
import re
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


def _score(passed: int, penalty: int) -> int | None:
    total = PASS_POINTS * passed + penalty
    return round(100 * PASS_POINTS * passed / total) if total else None


def stored_score(rows: list[Any]) -> int | None:
    """The score of a saved audit, worked out again from its check rows (check_id, status, detail). Runs saved when a
    partly failing rule was also listed as a pass earned points for it, so their saved score is too high to compare with."""
    broken = {row.check_id: row for row in rows if row.status != 'pass'}
    passed = {row.check_id for row in rows} - broken.keys()
    impacts = (re.findall(r'Impact: (\w+)\.', row.detail or '') for row in broken.values())
    return _score(len(passed), sum(IMPACT_POINTS.get(found[-1] if found else '', 3) for found in impacts))


def run_a11y_checks(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """{'score', 'checks'} from axe's violations and passes, or None when the audit could not run (or no rule applied)."""
    if not isinstance(raw, dict):
        return None
    violations = _rules(raw.get('violations'))
    broken = {rule['id'] for rule in violations}
    passes = [rule for rule in _rules(raw.get('passes')) if rule['id'] not in broken]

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

    score = _score(len(passes), penalty)
    return None if score is None else {'score': score, 'checks': checks}
