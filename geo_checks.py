import copy
import json
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from seo_checks import FAIL, PASS, WARN, _check, _fetch_text

AI_CRAWLERS = ['GPTBot', 'ClaudeBot', 'PerplexityBot', 'CCBot', 'Google-Extended']
TARGET_SCHEMA_TYPES = {
    'Article', 'NewsArticle', 'BlogPosting', 'FAQPage', 'HowTo', 'Organization', 'Product',
}
QUESTION_START = re.compile(r'^(what|how|why|when|where|which|who|can|does|do|is|are|should|will)\b', re.I)
AUTHOR_CLASS = re.compile(r'author|byline', re.I)
FRESH_DAYS = 365
STALE_DAYS = 730


def _origin(final_url):
    parsed = urlparse(final_url)
    return f'{parsed.scheme}://{parsed.netloc}'


def _check_llms_txt(final_url):
    text = _fetch_text(f'{_origin(final_url)}/llms.txt')
    if text and not text.lstrip().lower().startswith(('<!doctype', '<html')):
        return _check('llms_txt', 'llms.txt', PASS, 'llms.txt found.')
    return _check('llms_txt', 'llms.txt', WARN, 'No llms.txt found (optional guidance file for AI crawlers).')


def _check_ai_crawlers(final_url):
    origin = _origin(final_url)
    robots_text = _fetch_text(f'{origin}/robots.txt')
    if robots_text is None:
        return _check('ai_crawlers', 'AI crawler access', PASS, 'No robots.txt; AI crawlers are not restricted.')

    parser = RobotFileParser()
    parser.parse(robots_text.splitlines())
    blocked = [bot for bot in AI_CRAWLERS if not parser.can_fetch(bot, f'{origin}/')]

    if not blocked:
        return _check('ai_crawlers', 'AI crawler access', PASS,
                      f'Allowed: {", ".join(AI_CRAWLERS)}.')
    status = FAIL if len(blocked) == len(AI_CRAWLERS) else WARN
    return _check('ai_crawlers', 'AI crawler access', status,
                  f'Blocked by robots.txt: {", ".join(blocked)}.')


def _json_ld_nodes(soup):
    nodes, invalid = [], 0
    for tag in soup.find_all('script', type='application/ld+json'):
        try:
            data = json.loads(tag.string or tag.get_text())
        except ValueError:
            invalid += 1
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                nodes.append(node)
                if '@graph' in node:
                    stack.append(node['@graph'])
    return nodes, invalid


def _node_types(node):
    value = node.get('@type', [])
    return [value] if isinstance(value, str) else [v for v in value if isinstance(v, str)]


def _check_structured_data(nodes, invalid):
    if not nodes:
        detail = 'No JSON-LD structured data found.'
        if invalid:
            detail = f'{invalid} JSON-LD block(s) found but none parsed as valid JSON.'
        return _check('structured_data', 'Structured data', FAIL, detail)

    found = sorted({t for node in nodes for t in _node_types(node)} & TARGET_SCHEMA_TYPES)
    if found:
        return _check('structured_data', 'Structured data', PASS, f'Found: {", ".join(found)}.')
    return _check('structured_data', 'Structured data', WARN,
                  'JSON-LD present, but no Article/FAQPage/HowTo/Organization/Product type.')


def _content_root(soup):
    return soup.find('main') or soup.find('article') or soup.body or soup


def _check_direct_answer(soup):
    paragraphs = [p.get_text(' ', strip=True) for p in _content_root(soup).find_all('p')]
    candidates = [text for text in paragraphs if len(text.split()) >= 10][:3]
    if not candidates:
        return _check('direct_answer', 'Direct-answer content', FAIL,
                      'No substantial paragraphs found near the top of the page.')
    if any(20 <= len(text.split()) <= 60 for text in candidates):
        return _check('direct_answer', 'Direct-answer content', PASS,
                      'Concise, self-contained paragraph near the top (heuristic).')
    return _check('direct_answer', 'Direct-answer content', WARN,
                  'Opening paragraphs are very short or very long; AI engines favor a 20-60 word direct answer.')


def _check_qa_structure(soup):
    headings = [h.get_text(' ', strip=True) for h in soup.find_all(['h2', 'h3', 'h4'])]
    questions = [h for h in headings if h.endswith('?') or QUESTION_START.match(h)]
    if len(questions) >= 2:
        return _check('qa_structure', 'Q&A structure', PASS, f'{len(questions)} question-style headings.')
    return _check('qa_structure', 'Q&A structure', WARN,
                  f'{len(questions)} question-style heading(s); FAQ-style sections help AI answer engines.')


def _check_author(soup, nodes):
    meta = soup.find('meta', attrs={'name': 'author'})
    found = (
        (meta and (meta.get('content') or '').strip())
        or soup.find(rel='author')
        or soup.find(attrs={'itemprop': 'author'})
        or soup.find(class_=AUTHOR_CLASS)
        or any(node.get('author') for node in nodes)
    )
    if found:
        return _check('author', 'Author attribution', PASS, 'Author signal found.')
    return _check('author', 'Author attribution', WARN, 'No visible author or byline (E-E-A-T signal).')


def _parse_date(value):
    if not value:
        return None
    value = value.strip()
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _page_dates(soup, nodes):
    values = []
    for tag in soup.find_all('meta'):
        key = tag.get('property') or tag.get('itemprop') or tag.get('name') or ''
        if key in ('article:published_time', 'article:modified_time', 'datePublished', 'dateModified', 'date'):
            values.append(tag.get('content'))
    values += [t.get('datetime') for t in soup.find_all('time')]
    for node in nodes:
        values += [node.get('datePublished'), node.get('dateModified')]

    limit = datetime.now(timezone.utc) + timedelta(days=1)
    return [d for d in map(_parse_date, values) if d and d <= limit]


def _check_dates(dates, last_modified):
    if dates:
        return _check('dates', 'Publish/update dates', PASS, f'{len(dates)} date signal(s) found.')
    detail = 'No publish or modified date found in the page markup.'
    if last_modified:
        detail += ' (Only an HTTP Last-Modified header is present.)'
    return _check('dates', 'Publish/update dates', WARN, detail)


def _check_freshness(dates, last_modified):
    newest = max(dates) if dates else _parse_date(last_modified)
    if not newest:
        return _check('freshness', 'Content freshness', WARN, 'No date available to judge freshness.')
    age_days = (datetime.now(timezone.utc) - newest).days
    detail = f'Most recent date is {age_days} days old.'
    if age_days <= FRESH_DAYS:
        return _check('freshness', 'Content freshness', PASS, detail)
    return _check('freshness', 'Content freshness', WARN if age_days <= STALE_DAYS else FAIL, detail)


def _check_citations(soup, final_url):
    host = urlparse(final_url).netloc.removeprefix('www.')
    external = set()
    for anchor in soup.find_all('a', href=True):
        parsed = urlparse(anchor['href'])
        if parsed.scheme in ('http', 'https') and parsed.netloc.removeprefix('www.') != host:
            external.add(anchor['href'])
    if len(external) >= 2:
        return _check('citations', 'External references', PASS, f'{len(external)} external links.')
    return _check('citations', 'External references', WARN,
                  f'{len(external)} external link(s); citing sources supports E-E-A-T.')


def _raw_word_count(soup):
    clean = copy.copy(soup)
    for tag in clean(['script', 'style', 'noscript']):
        tag.decompose()
    return len(clean.get_text(' ', strip=True).split())


def _check_js_rendering(soup, rendered_words):
    raw = _raw_word_count(soup)
    if rendered_words is None:
        if raw < 50:
            return _check('js_rendering', 'Server-rendered content', WARN,
                          f'Only {raw} words in raw HTML; content may be built by JavaScript '
                          '(headless render unavailable to confirm).')
        return _check('js_rendering', 'Server-rendered content', PASS, f'{raw} words present in raw HTML.')

    detail = f'{raw} words in raw HTML vs {rendered_words} after JavaScript runs.'
    if rendered_words < 100 or raw >= rendered_words * 0.8:
        return _check('js_rendering', 'Server-rendered content', PASS, detail)
    status = FAIL if raw < rendered_words * 0.5 else WARN
    return _check('js_rendering', 'Server-rendered content', status,
                  detail + ' Many AI crawlers do not execute JavaScript.')


def run_geo_checks(soup, final_url, response_headers, rendered_words):
    nodes, invalid = _json_ld_nodes(soup)
    dates = _page_dates(soup, nodes)
    last_modified = response_headers.get('Last-Modified')

    checks = [
        _check_llms_txt(final_url),
        _check_ai_crawlers(final_url),
        _check_structured_data(nodes, invalid),
        _check_direct_answer(soup),
        _check_qa_structure(soup),
        _check_author(soup, nodes),
        _check_dates(dates, last_modified),
        _check_freshness(dates, last_modified),
        _check_citations(soup, final_url),
        _check_js_rendering(soup, rendered_words),
    ]

    points = {PASS: 1, WARN: 0.5, FAIL: 0}
    score = round(100 * sum(points[c['status']] for c in checks) / len(checks))
    return {'score': score, 'checks': checks}
