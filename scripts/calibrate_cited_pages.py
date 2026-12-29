"""Runs the check of cited pages (page_answers.check_cited) on pages someone has labelled by hand.

    python scripts/calibrate_cited_pages.py

scripts/cited_page_labels.json says whether a page answers a buyer question itself, and whether it states a price,
compares options and gives step-by-step instructions. Each entry is used while changing the wording ("tune") or only to
check it afterwards ("holdout"). Label before looking at the results, and leave out what a reasonable reader could call
either way.

Prints every answer that is sure and wrong, then how often a sure "yes" or "no" was wrong. Fetches live pages, which
change, and needs TYPESAFE_API_KEY in .env; its calls are not counted against TYPESAFE_CALLS_PER_DAY/_MONTH."""
import json
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402,F401  (loads .env)
import content_checks  # noqa: E402
import jev  # noqa: E402
import page_answers  # noqa: E402


def judge(url, questions):
    """(chance per question and per point, whether the text was cut off), or None when the page could not be read."""
    got = page_answers._fetch_cited(url)
    if got is None or not page_answers._readable(got[1]):
        return None
    soup = BeautifulSoup(got[1], 'html.parser')
    text = content_checks.body_text(soup)
    asked = {f'q{i}': jev.noul(page_answers._wording(q)) for i, q in enumerate(questions)}
    asked.update({name: jev.noul(wording) for name, wording in page_answers.POINTS.items()})
    answers = jev.ask({'title': content_checks.page_title(soup), 'text': text[:page_answers.MAX_TEXT_CHARS]}, asked)
    if answers is None:
        return None
    chances = {q: jev.probability(answers, f'q{i}') for i, q in enumerate(questions)}
    chances.update({name: jev.probability(answers, name) for name in page_answers.POINTS})
    return chances, len(text) > page_answers.MAX_TEXT_CHARS


def main():
    if not jev.is_configured():
        raise SystemExit('Set TYPESAFE_API_KEY in .env first.')
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cited_page_labels.json'), encoding='utf-8') as handle:
        labels = json.load(handle)
    urls = list(dict.fromkeys(row['url'] for row in labels['answers'] + labels['pages']))
    questions = {url: [r['question'] for r in labels['answers'] if r['url'] == url] for url in urls}
    with ThreadPoolExecutor(5) as pool:
        judged = dict(zip(urls, pool.map(lambda url: judge(url, questions[url]), urls), strict=True))

    totals: dict[tuple[str, str], Counter] = {}
    rows = [('answers', row, row['question'], row['answers']) for row in labels['answers']]
    rows += [(name, row, name, row[name]) for row in labels['pages'] for name in page_answers.POINTS if row[name] is not None]
    for kind, row, key, truth in rows:
        counts = totals.setdefault((row['set'], kind), Counter())
        found = judged[row['url']]
        chance = found[0].get(key) if found else None
        if chance is None:
            counts['not read'] += 1
            continue
        verdict = page_answers._verdict(chance)
        if found[1] and verdict == page_answers.NOT_ANSWERED:
            verdict = page_answers.UNCLEAR  # what was cut off may hold it
        if verdict == page_answers.UNCLEAR:
            counts['unsure'] += 1
            continue
        said = verdict == page_answers.ANSWERED
        counts[f'said {"yes" if said else "no"}'] += 1
        if said != truth:
            counts[f'wrong {"yes" if said else "no"}'] += 1
            print(f'WRONG {row["set"]:7} {kind:8} said {verdict} ({chance:.2f}) {row["url"][:80]}'
                  + (f'\n        {key}' if kind == 'answers' else ''))
    for (group, kind), counts in sorted(totals.items()):
        print(f'{group:7} {kind:8} {dict(sorted(counts.items()))}')


if __name__ == '__main__':
    main()
