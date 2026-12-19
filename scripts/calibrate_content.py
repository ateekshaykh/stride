"""Checks the content questions (content_checks.py) against pages someone has labelled by hand.

    python scripts/calibrate_content.py [--cache pages.json] [--runs 2] [--old-model jev-1.14.0]

Reads scripts/content_labels.json: for each public page, what a person says the answers should be, and whether the page is
used for tuning the questions ("tune") or only for checking them afterwards ("holdout"). Prints, per question, how often
Jev was right, wrong or unsure, then every disagreement. Needs TYPESAFE_API_KEY in .env. Its calls are not counted
against TYPESAFE_CALLS_PER_DAY/_MONTH.

How to label. Judge the text the model is given (content_checks.page_state), not the site's reputation, and leave a
question out when a reasonable reader could answer either way.
  title                false when it only names the website or says Home or Welcome
  description_matches  true when it is an accurate summary of the text
  description_reason   true when it names something concrete the visitor will find or get
  specific             true when the text is mostly names, figures, dates, steps or examples
  claims               true (a problem) for a strong boast that nothing on the page backs, whoever makes it
  audience             true when the text says or makes obvious who it is for
  page_type            every type that fits; a pricing page may be "product" or "service"

--cache keeps the fetched text in a file, so that rewording a question is judged on the same text as before.
--runs asks everything more than once, to show how much the answers move on their own.
--old-model also asks the direct-answer question of that model, to show how much the GEO check moves with a model
change."""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402

import config  # noqa: E402,F401  (loads .env)
import content_checks  # noqa: E402
import geo_checks  # noqa: E402
import jev  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; Stride/1.0)'}


def fetch(url):
    try:
        response = requests.get(url, timeout=15, headers=HEADERS)
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f'Skipped {url}: {type(exc).__name__}')
        return None
    soup = BeautifulSoup(response.content, 'html.parser')
    page = content_checks.page_state(soup)
    return {'opening': content_checks.opening_state(soup), 'page': page} if page else None


def load_states(urls, cache):
    states = {}
    if cache and os.path.exists(cache):
        with open(cache, encoding='utf-8') as handle:
            states = {page['url']: page['state'] for page in json.load(handle)}
    missing = [url for url in urls if url not in states]
    with ThreadPoolExecutor(8) as pool:
        states.update({url: state for url, state in zip(missing, pool.map(fetch, missing), strict=True) if state})
    if cache and missing:
        with open(cache, 'w', encoding='utf-8') as handle:
            json.dump([{'url': url, 'state': state} for url, state in states.items()], handle, ensure_ascii=False)
    return states


def verdict(chance):
    if chance >= content_checks.SURE_YES:
        return True
    return False if chance <= content_checks.SURE_NO else None


def judge(name, answers, expected):
    """('right' | 'wrong' | 'unsure', what Jev said) for one labelled question, or None when it was not asked."""
    if name == 'page_type':
        kind = jev.picked(answers, name)
        if kind is None:
            return None
        said = f'{kind[0]} {kind[1]:.2f}'
        if kind[1] < content_checks.PAGE_TYPE_SURE:
            return 'unsure', said
        return ('right' if kind[0] in expected else 'wrong'), said
    chance = jev.probability(answers, name)
    if chance is None:
        return None
    said = verdict(chance)
    return ('unsure' if said is None else 'right' if said == expected else 'wrong'), f'{chance:.2f}'


def report(pages, states, answers):
    names = ['page_type'] + [check[2] for check in content_checks.CHECKS]
    for group in ('tune', 'holdout'):
        print(f'\n== {group} ==  (right / wrong / unsure)')
        for name in names:
            tally = {'right': 0, 'wrong': 0, 'unsure': 0}
            for page in pages:
                if page['set'] == group and page['url'] in states and name in page['labels']:
                    result = judge(name, answers[page['url']], page['labels'][name])
                    if result:
                        tally[result[0]] += 1
            print(f'  {name:22} {tally["right"]:3} / {tally["wrong"]:3} / {tally["unsure"]:3}')
    wrong = []
    for page in pages:
        kinds = page['labels'].get('page_type')
        if page['url'] not in states or not kinds:
            continue
        said = (content_checks.content_group(answers[page['url']]) or {}).get('scoredType')
        fitting = {geo_checks.NOT_EXPECTED.get(kind, ()) for kind in kinds}
        if said and geo_checks.NOT_EXPECTED.get(said, ()) not in fitting:
            wrong.append((page['url'], kinds, said))
    print(f'\n== page type sure enough to change the score, and leaving out the wrong checks: {len(wrong)} pages ==')
    for url, kinds, said in wrong:
        print(f'  label {kinds!s:28} Jev {said:15} {url}')
    print('\n== disagreements on the tuning pages ==')
    for name in names:
        for page in pages:
            if page['set'] == 'tune' and page['url'] in states and name in page['labels']:
                result = judge(name, answers[page['url']], page['labels'][name])
                if result and result[0] == 'wrong':
                    print(f'  {name:22} label {page["labels"][name]!s:18} Jev {result[1]:18} {page["url"]}')


def status_of(chance):
    return 'pass' if chance >= 0.7 else 'fail' if chance <= 0.3 else 'warn'


def compare(title, first, second):
    """How far the direct-answer probability moved between two askings."""
    moves = []
    for url in first:
        before, after = first[url], second.get(url)
        if before is not None and after is not None:
            moves.append((abs(after - before), before, after, url))
    if not moves:
        return
    changed = [move for move in moves if status_of(move[1]) != status_of(move[2])]
    print(f'\n== direct answer: {title} ==')
    print(f'  {len(moves)} pages, mean move {sum(m[0] for m in moves) / len(moves):.3f}, largest '
          f'{max(m[0] for m in moves):.2f}, status differs on {len(changed)}')
    for _move, before, after, url in sorted(changed, reverse=True):
        print(f'    {before:.2f} -> {after:.2f}  {url}')


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--cache')
    parser.add_argument('--runs', type=int, default=1)
    parser.add_argument('--old-model')
    args = parser.parse_args()
    if not jev.is_configured():
        raise SystemExit('Set TYPESAFE_API_KEY in .env first.')
    with open(os.path.join(HERE, 'content_labels.json'), encoding='utf-8') as handle:
        pages = json.load(handle)
    states = load_states([page['url'] for page in pages], args.cache)

    def ask_all(build):
        with ThreadPoolExecutor(8) as pool:
            return dict(zip(states, pool.map(build, states.values()), strict=True))

    def content(state):
        return jev.ask(state['page'], content_checks.questions_for(state['page']))

    def direct(state):
        return content_checks.direct_answer_probability(state['opening']) if state['opening'] else None

    answers = ask_all(content)
    print(f'{len(states)} pages asked on {jev.model()}; {sum(a is None for a in answers.values())} unanswered.')
    report(pages, states, answers)
    directs = [ask_all(direct) for _ in range(args.runs)]
    for later in directs[1:]:
        compare('the same request asked again', directs[0], later)
    if args.old_model:
        current = jev.model()
        os.environ['JEV_MODEL'] = args.old_model
        compare(f'{args.old_model} then {current}', ask_all(direct), directs[0])


if __name__ == '__main__':
    main()
