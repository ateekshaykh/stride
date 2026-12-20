"""Checks how Jev judges question headings (qa_checks.py) against hand labels.

    python scripts/calibrate_qa.py

scripts/qa_labels.json holds headings on public pages with whether each is a real reader question ("real") and whether the
text under it answers it ("answered"); null where a reasonable reader could say either. "first" was used to choose the
wording; "second" and "third" were labelled before Jev saw them, and each let one sales heading through, which is why this
judgment is advice and decides no score. Only the address and heading are kept, so a page may have changed since; a
heading no longer there is skipped. Prints right, wrong and unsure for each set, then what was counted as an answered
question although labelled otherwise. Needs TYPESAFE_API_KEY in .env; its calls are not counted against
TYPESAFE_CALLS_PER_DAY/_MONTH."""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402

import config  # noqa: E402,F401  (loads .env)
import jev  # noqa: E402
import performance_analyzer  # noqa: E402
import qa_checks  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def judged(url, headings):
    """{heading: (real, answered)} for the labelled headings of one page, asked among its others as a report would."""
    try:
        response = requests.get(url, timeout=10, headers=performance_analyzer.REQUEST_HEADERS)
        response.raise_for_status()
    except requests.RequestException:
        return {}
    limit, qa_checks.MAX_HEADINGS = qa_checks.MAX_HEADINGS, 1000
    found = qa_checks.sections(BeautifulSoup(response.content, 'html.parser'))
    qa_checks.MAX_HEADINGS = limit
    mine = [s for s in found if s['heading'] in headings]
    asked = (mine + [s for s in found if s not in mine])[:max(limit, len(mine))]
    chances = qa_checks.chances(asked) if mine else None
    return {s['heading']: pair for s, pair in zip(asked, chances, strict=True)} if chances else {}


def main():
    if not jev.is_configured():
        raise SystemExit('Set TYPESAFE_API_KEY in .env first.')
    with open(os.path.join(HERE, 'qa_labels.json'), encoding='utf-8') as handle:
        cases = json.load(handle)
    pages = {}
    for case in cases:
        pages.setdefault(case['url'], set()).add(case['heading'])
    limit = qa_checks.MAX_HEADINGS
    with ThreadPoolExecutor(8) as pool:
        said = dict(zip(pages, pool.map(judged, pages, pages.values()), strict=True))
    qa_checks.MAX_HEADINGS = limit
    found = [(case, said[case['url']].get(case['heading'])) for case in cases]
    found = [(case, pair) for case, pair in found if pair]
    print(f'{len(found)} of {len(cases)} headings judged on {jev.model()}')
    for group in ('first', 'second', 'third'):
        for position, name in enumerate(('real', 'answered')):
            results = [(case[name], pair[position]) for case, pair in found if case['set'] == group and case[name] is not None]
            sure = [(want, chance >= qa_checks.SURE) for want, chance in results
                    if chance is not None and not qa_checks.SURE_NOT < chance < qa_checks.SURE]
            right = sum(want == got for want, got in sure)
            print(f'  {group:7} {name:9} {len(results):3}: right {right}, wrong {len(sure) - right}, '
                  f'unsure {len(results) - len(sure)}')
    print('counted as an answered question although labelled otherwise:')
    for case, pair in found:
        if qa_checks.counts(*pair) and False in (case['real'], case['answered']):
            print(f'     {case["set"]:7} {pair[0]:.2f} {pair[1]:.2f}  {case["heading"][:70]}')


if __name__ == '__main__':
    main()
