"""Measures how often the AI recommendations say something the report does not support (JEV_PLAN.md, item 7).

    python scripts/measure_recommendations.py collect    # analyzes the pages below and saves what the model was sent and said
    python scripts/measure_recommendations.py check      # what code alone can find wrong with those replies
    python scripts/measure_recommendations.py show 0 8   # reports 0 to 7, set out for labelling by reading
    python scripts/measure_recommendations.py score      # the rate, from scripts/recommendation_labels.json
    python scripts/measure_recommendations.py review     # writes a sheet for a person to check those labels

Everything collected goes to instance/recommendation_runs/, which git ignores; a page already there is not collected again.
Nothing is written to the database. `collect` needs OPENAI_API_KEY in .env, and uses PAGESPEED_API_KEY and
TYPESAFE_API_KEY as an analysis does; its calls are not counted against the _PER_DAY/_MONTH caps."""
import json
import os
import random
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config  # noqa: E402,F401  (loads .env, which agent.py reads as it is imported)

# isort: split
import agent  # noqa: E402
import performance_analyzer  # noqa: E402

RUNS = os.path.join(ROOT, 'instance', 'recommendation_runs')
LABELS = os.path.join(ROOT, 'scripts', 'recommendation_labels.json')
WORKERS = 4

# A mix of kinds and of quality, most of them from scripts/content_labels.json.
PAGES = (
    # home pages
    'https://www.python.org/', 'https://www.djangoproject.com/', 'https://basecamp.com/', 'https://www.fastmail.com/',
    'https://plausible.io/', 'https://buttondown.com/', 'https://www.shopify.com/', 'https://tailwindcss.com/',
    'https://www.gov.uk/', 'https://www.rotorooter.com/', 'https://www.mrrooter.com/', 'https://www.rankspot.ai/',
    # articles and guides
    'https://en.wikipedia.org/wiki/Plumbing', 'https://web.dev/articles/lcp', 'https://paulgraham.com/greatwork.html',
    'https://css-tricks.com/snippets/css/a-guide-to-flexbox/', 'https://blog.mozilla.org/en/mozilla/',
    'https://athenous.io/blog/jev-for-seo-geo/', 'https://www.allrecipes.com/recipe/10813/best-chocolate-chip-cookies/',
    # documentation
    'https://docs.python.org/3/library/json.html', 'https://flask.palletsprojects.com/en/stable/quickstart/',
    'https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/404', 'https://docs.djangoproject.com/en/stable/intro/tutorial01/',
    'https://www.sqlite.org/whentouse.html',
    # products, services and prices
    'https://basecamp.com/pricing', 'https://www.fastmail.com/pricing/', 'https://bitwarden.com/pricing/',
    'https://kagi.com/pricing', 'https://github.com/pricing', 'https://stripe.com/payments', 'https://obsidian.md/sync',
    'https://www.adafruit.com/product/4296', 'https://www.sparkfun.com/sparkfun-redboard-qwiic.html',
    'https://www.apple.com/airpods-pro/', 'https://www.jetbrains.com/idea/', 'https://www.gov.uk/renew-adult-passport',
    'https://www.nationaltrust.org.uk/visit/london/fenton-house-and-garden', 'https://www.rotorooter.com/plumbing/',
    # plain, old or thin pages
    'https://books.toscrape.com/', 'https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html',
    'https://quotes.toscrape.com/', 'https://news.ycombinator.com/', 'https://pine64.org/devices/pinephone/',
    'https://www.sqlite.org/index.html', 'https://motherfuckingwebsite.com/', 'https://info.cern.ch/',
)

TIMINGS = ('ttfb', 'lcp', 'cls', 'inp')
_said = threading.local()


class _Recording:
    """The OpenAI client, keeping what each thread sent and was told."""

    def __init__(self, client):
        self._client = client
        self.chat = self.completions = self

    def create(self, **kwargs):
        response = self._client.chat.completions.create(**kwargs)
        _said.sent, _said.reply = kwargs['messages'][1]['content'], response.choices[0].message.content
        return response


def _file_for(url):
    parts = urlsplit(url)
    return os.path.join(RUNS, re.sub(r'[^a-z0-9]+', '-', f'{parts.netloc}{parts.path}'.lower()).strip('-')[:80] + '.json')


def _collect_one(url, commit):
    if os.path.exists(_file_for(url)):
        return 'already collected'
    try:
        result = performance_analyzer.analyze_website(url)
    except Exception as exc:
        return f'not analyzed: {type(exc).__name__}'
    if result.get('pageProblem'):  # the app writes no recommendations for such a run either
        return f'skipped, not the page: {result["pageProblem"]["kind"]}'
    result['url'] = url
    recommendations = agent.generate_recommendations(url, result)
    if recommendations is None:
        return f'no reply: {agent.last_status()}'
    with open(_file_for(url), 'w', encoding='utf-8') as handle:
        json.dump({'url': url, 'commit': commit, 'model': agent.DEFAULT_MODEL, 'sent': json.loads(_said.sent), 'reply': json.loads(_said.reply),
                   'shown': recommendations}, handle, indent=1, default=str)
    return f'{len(recommendations)} recommendations'


def collect():
    client = agent._get_client()
    if client is None:
        raise SystemExit('Set OPENAI_API_KEY in .env first.')
    agent._client = _Recording(client)
    os.makedirs(RUNS, exist_ok=True)
    commit = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'],  # noqa: S607
                             cwd=ROOT, capture_output=True, text=True).stdout.strip()
    with ThreadPoolExecutor(WORKERS) as pool:
        for url, outcome in zip(PAGES, pool.map(_collect_one, PAGES, [commit] * len(PAGES)), strict=True):
            print(f'{outcome:40} {url}', flush=True)


def runs():
    """The collected reports, in the order of PAGES."""
    found = []
    for url in PAGES:
        if os.path.exists(_file_for(url)):
            with open(_file_for(url), encoding='utf-8') as handle:
                found.append(json.load(handle))
    return found


def _checks(sent):
    return {check['id']: {**check, 'group': group} for group in ('seo', 'geo', 'content', 'accessibility')
            for check in (sent.get(group) or {}).get('checks') or []}


def _strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


def _numbers(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _numbers(item)
    elif isinstance(value, list):
        for item in value:
            yield from _numbers(item)
    elif isinstance(value, int | float) and not isinstance(value, bool):
        yield float(value)


def _words(rec):
    return ' '.join(str(rec.get(key) or '') for key in ('issue', 'impact', 'fix'))


def unknown_numbers(rec, sent):
    """Numbers of two digits or more, or with a decimal point, that nothing sent holds, as given or in the other unit
    (milliseconds as seconds, bytes as KB or MB)."""
    written = ' '.join(_strings(sent))
    held = list(_numbers(sent))
    text = re.sub(r'https?://\S+|<[^>]*>|\bh[1-6]\b', ' ', _words(rec))
    missing = []
    for found in re.findall(r'(?<![\w.])\d[\d,]*(?:\.\d+)?', text):
        plain = found.replace(',', '')
        value, places = float(plain), len(plain.partition('.')[2])
        if (places == 0 and value < 10) or re.search(rf'(?<![\d.]){re.escape(plain)}(?![\d])', written):
            continue
        if not any(abs(round(number / scale, places) - value) < 1e-9 for number in held for scale in (1, 1000, 1_000_000)):
            missing.append(found)
    return missing


def unknown_links(rec, sent):
    """Addresses that nothing sent holds, other than schema.org and the site's own root files."""
    written = ' '.join(_strings(sent))
    root = '{0.scheme}://{0.netloc}'.format(urlsplit(sent['url']))
    own = {f'{root}/{name}' for name in ('sitemap.xml', 'llms.txt', 'robots.txt')}
    links = (link.rstrip('.,;:/') for link in re.findall(r'https?://[^\s"\'<>)}\]]+', _words(rec)))
    return [link for link in links if link not in written and link not in own and 'schema.org' not in link]


def faults(rec, sent):
    """What code can tell is wrong with one recommendation."""
    checks, ratings = _checks(sent), sent['performance']['ratings']
    cited = [i for i in rec.get('evidence') or [] if isinstance(i, str)]
    found = []
    if made_up := [i for i in cited if i not in checks and i not in agent.METRIC_EVIDENCE]:
        found.append(f'cites what is not in the report: {made_up}')
    if passed := [i for i in cited if i in checks and checks[i]['status'] == 'pass']:
        found.append(f'cites a check that passed: {passed}')
    if not any((i in checks and checks[i]['status'] != 'pass') or i in agent.METRIC_EVIDENCE for i in cited):
        found.append('cites nothing that stands')
    if good := [i for i in cited if i in TIMINGS and ratings.get(i) in (None, 'good')]:
        found.append(f'cites a timing that is good or was not measured: {good}')
    if numbers := unknown_numbers(rec, sent):
        found.append(f'numbers not in the report: {numbers}')
    if links := unknown_links(rec, sent):
        found.append(f'addresses not in the report: {links}')
    return found


def recommendations(run):
    """What the report shows, after the app's own corrections, with evidence as plain ids again."""
    return [{**rec, 'evidence': [e['id'] for e in rec.get('evidence') or []]} for rec in run['shown']]


def left_out(run):
    """Warned content checks no recommendation cites, though the model is told to cite each."""
    cited = {i for rec in recommendations(run) for i in rec.get('evidence') or []}
    return [i for i, check in _checks(run['sent']).items()
            if check['group'] == 'content' and check['status'] != 'pass' and i not in cited]


def check():
    collected = runs()
    total = flagged = 0
    for number, run in enumerate(collected):
        for position, rec in enumerate(recommendations(run), start=1):
            total += 1
            if found := faults(rec, run['sent']):
                flagged += 1
                print(f'{number}.{position} {rec.get("issue")}\n      ' + '; '.join(found))
        if missing := left_out(run):
            print(f'{number} left out: {missing}')
    print(f'{len(collected)} reports, {total} recommendations, {flagged} flagged by code, '
          f'{sum(bool(left_out(run)) for run in collected)} reports leave out a content warning')


def show(start, stop):
    """Each report as a reader needs it: the findings, then the recommendations as shown."""
    for number, run in list(enumerate(runs()))[start:stop]:
        sent = run['sent']
        performance = sent['performance']
        print(f'\n##### {number} {run["url"]}')
        print('timings', {key: (performance['coreWebVitals'].get(key, performance.get(key)), rating)
                          for key, rating in performance['ratings'].items()},
              'load', round(performance['loadTime'], 2), 'weight', performance['pageWeight'], performance['totalWeight'],
              'requests', performance['requestCount'], 'pagespeed', (performance['pagespeed'] or {}).get('performanceScore'),
              'slow', len(performance['slowResources']), 'tech', [t['name'] for t in sent['technology']])
        checks = _checks(sent)
        for key, value in checks.items():
            if value['status'] != 'pass':
                snippet = ' '.join(str((value.get('snippet') or {}).get('code') or '').split())[:160]
                print(f'  [{key}] {value["status"]}: {value["detail"].split(" How to fix:")[0][:230]}'
                      + (f'  SNIPPET: {snippet}' if snippet else ''))
        print('  passed:', ' '.join(key for key, value in checks.items() if value['status'] == 'pass' and value['group'] != 'accessibility'))
        for position, rec in enumerate(recommendations(run), start=1):
            print(f' {number}.{position} {rec.get("issue")} | {rec.get("impact")} | FIX: {rec.get("fix")} | {rec.get("evidence")}')


def score():
    with open(LABELS, encoding='utf-8') as handle:
        labels = json.load(handle)
    collected = {run['url']: run for run in runs()}
    total = sum(len(recommendations(run)) for run in collected.values())
    wrong = [label for label in labels['wrong'] if label['url'] in collected]
    beyond_code = [label for label in wrong if not faults(recommendations(collected[label['url']])[label['n'] - 1],
                                                          collected[label['url']]['sent'])]
    print(f'{len(collected)} reports, {total} recommendations, {len(wrong)} wrong ({len(wrong) / total:.1%})')
    for kind in sorted({label['kind'] for label in wrong}):
        print(f'  {kind}: {sum(label["kind"] == kind for label in wrong)}')
    print(f'wrong in a way code does not catch: {len(beyond_code)} ({len(beyond_code) / total:.1%})')
    either = sum(label['url'] in collected for label in labels['either'])
    print(f'could be read either way: {either}; counting those too, {(len(beyond_code) + either) / total:.1%}')


def review(passes=30):
    """The sheet a person checks: every recommendation labelled wrong or either, and a fixed random sample of the rest."""
    with open(LABELS, encoding='utf-8') as handle:
        labels = json.load(handle)
    collected = {run['url']: run for run in runs()}
    listed = {(label['url'], label['n']) for group in ('wrong', 'either') for label in labels[group]}
    rest = [(url, n) for url, run in collected.items()
            for n in range(1, len(recommendations(run)) + 1) if (url, n) not in listed]
    groups = (('Labelled wrong', [(x['url'], x['n'], f'{x["kind"]}: {x["why"]}') for x in labels['wrong']]),
              ('Could be read either way', [(x['url'], x['n'], x['why']) for x in labels['either']]),
              (f'Labelled supported ({passes} of {len(rest)}, picked at random)',
               [(url, n, '') for url, n in random.Random(7).sample(rest, min(passes, len(rest)))]))  # noqa: S311
    lines = ['# Check these labels', '', 'Tick a box when you agree with the label. Write on the line when you do not.']
    for title, items in groups:
        lines += ['', f'## {title}']
        for number, (url, n, why) in enumerate(items, start=1):
            run = collected[url]
            rec, checks = recommendations(run)[n - 1], _checks(run['sent'])
            lines += ['', f'### {number}. {url}', '', f'- [ ] {why or "supported"}', '', f'**Said:** {rec.get("issue")}  ',
                      f'**Impact:** {rec.get("impact")}  ', f'**Fix:** `{" ".join(str(rec.get("fix")).split())}`', '',
                      'The model was given:']
            for cited in rec.get('evidence') or []:
                if cited in checks:
                    lines.append(f'- {cited}: {checks[cited]["status"]}, {checks[cited]["detail"].split(" How to fix:")[0]}')
                else:
                    performance = run['sent']['performance']
                    value = performance['coreWebVitals'].get(cited, performance.get(cited))
                    lines.append(f'- {cited}: {value} ({performance["ratings"].get(cited, "no rating")})')
    path = os.path.join(RUNS, 'review.md')
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write('\n'.join(lines) + '\n')
    print(f'wrote {path}')


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8')
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if command == 'show':
        show(int(sys.argv[2]), int(sys.argv[3]))
    elif command in ('collect', 'check', 'score', 'review'):
        {'collect': collect, 'check': check, 'score': score, 'review': review}[command]()
    else:
        raise SystemExit(__doc__)
