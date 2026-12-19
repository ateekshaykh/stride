"""Checks what page_problem.py says of hand-labelled pages that answer 200.

    python scripts/calibrate_page_problem.py

scripts/page_problem_labels.json holds addresses (most of them asking a site for a page that cannot exist), and written
cases for what those rarely turn up. The pages in scripts/content_labels.json are added as ordinary ones. A label is
"real", "not_found", "barrier" (bot check, sign-in form, age gate) or "placeholder" (parked or unfinished). Label from the
whole of a page's text, not its first lines, before looking at the results. Only addresses are kept, so a page may have
changed or gone since it was labelled; one that now answers with an error, or that the analyzer already calls blocked, is
skipped. What matters most is that no real page is flagged. Needs TYPESAFE_API_KEY in .env; its calls are not counted
against TYPESAFE_CALLS_PER_DAY/_MONTH."""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402

import config  # noqa: E402,F401  (loads .env)
import jev  # noqa: E402
import page_problem  # noqa: E402
import performance_analyzer  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name):
    with open(os.path.join(HERE, name), encoding='utf-8') as handle:
        return json.load(handle)


def said(case):
    """The kind flagged, 'real' when nothing was, or None when the page could not be judged."""
    if 'url' in case:
        try:
            response = requests.get(case['url'], timeout=10, headers=performance_analyzer.REQUEST_HEADERS)
        except requests.RequestException:
            return None
        content = response.content
    else:
        content = f'<title>{case["title"]}</title><main><p>{case["text"]}</p></main>'.encode()
    soup = BeautifulSoup(content, 'html.parser')
    if 'url' in case and (response.status_code != 200 or performance_analyzer._blocked_reason(response, soup)):
        return None
    found = page_problem.check(soup, performance_analyzer._visible_word_count(soup))
    return found['kind'] if found else page_problem.REAL


def main():
    if not jev.is_configured():
        raise SystemExit('Set TYPESAFE_API_KEY in .env first.')
    cases = load('page_problem_labels.json')
    cases += [{'url': page['url'], 'label': page_problem.REAL} for page in load('content_labels.json')]
    with ThreadPoolExecutor(10) as pool:
        verdicts = list(pool.map(said, cases))
    judged = [(case, verdict) for case, verdict in zip(cases, verdicts, strict=True) if verdict]
    print(f'{len(judged)} of {len(cases)} pages judged on {jev.model()}')
    for label in (page_problem.NOT_FOUND, page_problem.PLACEHOLDER, page_problem.BARRIER, page_problem.REAL):
        mine = [verdict for case, verdict in judged if case['label'] == label]
        print(f'  {label:12} {len(mine):3}: said so {mine.count(label)}')
    false_flags = sum(case['label'] == page_problem.REAL and verdict != page_problem.REAL for case, verdict in judged)
    print(f'real pages flagged: {false_flags}')
    for case, verdict in judged:
        if verdict != case['label']:
            print(f'     label {case["label"]:12} said {verdict:12} {case.get("url") or case["title"]}')


if __name__ == '__main__':
    main()
