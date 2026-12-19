"""Runs the check of a site's own pages (page_answers.py) on sites someone has labelled by hand.

    python scripts/calibrate_page_answers.py

scripts/page_answer_labels.json says, for each buyer question, whether that website answers it anywhere, and whether
that site is used while changing the code ("tune") or only to check it afterwards ("holdout"). Label before looking at
the results, and write questions the way visibility tracking would ask them, without the brand's name. "answered" means
some page of the site says it about the site's own product ("evidence" names one such page); a page that only says who
else does it, or that this one does not, does not count. Leave a question out when a reasonable reader could answer
either way.

Prints what was made of each question and the page that was checked, then how often a "yes" or "no" was wrong. Fetches
live sites and needs TYPESAFE_API_KEY in .env; its calls are not counted against TYPESAFE_CALLS_PER_DAY/_MONTH."""
import json
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402,F401  (loads .env)
import jev  # noqa: E402
import page_answers  # noqa: E402


def main():
    if not jev.is_configured():
        raise SystemExit('Set TYPESAFE_API_KEY in .env first.')
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'page_answer_labels.json'), encoding='utf-8') as handle:
        rows = json.load(handle)
    sites = dict.fromkeys(row['site'] for row in rows)
    with ThreadPoolExecutor(5) as pool:
        found = dict(zip(sites, pool.map(
            lambda site: page_answers.check_site(site, [r['question'] for r in rows if r['site'] == site]), sites),
            strict=True))
    for row in rows:
        result = found[row['site']].get(row['question']) or {'verdict': 'not checked', 'url': ''}
        row['verdict'] = result['verdict']
        print(f'{"answered" if row["answered"] else "not answered":12} -> {result["verdict"]:11} {result["url"]}\n'
              f'{"":16}{row["question"]}')
    for group in ('tune', 'holdout'):
        print(f'\n== {group} ==')
        for answered, title in ((True, 'the site answers it'), (False, 'the site does not')):
            counts = Counter(r['verdict'] for r in rows if r['set'] == group and r['answered'] is answered)
            print(f'{title:22} {dict(counts)}')


if __name__ == '__main__':
    main()
