import copy
import json
import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import jev
from seo_checks import FAIL, PASS, WARN, _check, _fetch_text

# The crawlers that matter for AI search, in three tiers. The tiers decide how a block is judged: keeping the "search"
# bots out removes a site from the answers built on their indexes, the "user" bots fetch a page when someone asks an
# assistant about it, and the "training" bots only collect data for model training, which many sites block on purpose
# (OpenAI, Anthropic and Google document training and search as separate settings). The names and the split follow the
# vendors' published crawler documentation, cross-checked against the MIT-licensed geo-optimizer-skill's reference.
AI_BOT_TIERS = {
    'search': ['OAI-SearchBot', 'Claude-SearchBot', 'PerplexityBot', 'Googlebot', 'Applebot', 'Bingbot',
               'DuckAssistBot', 'YouBot', 'Amazonbot', 'xAI-Bot'],
    'user': ['ChatGPT-User', 'Claude-User', 'Perplexity-User', 'Meta-ExternalFetcher', 'facebookexternalhit'],
    'training': ['GPTBot', 'ClaudeBot', 'Google-Extended', 'Google-CloudVertexBot', 'Applebot-Extended', 'cohere-ai',
                 'Bytespider', 'meta-externalagent', 'PetalBot', 'AI2Bot', 'AI2Bot-Dolma', 'CCBot'],
}
AI_CRAWLERS = [bot for tier in AI_BOT_TIERS.values() for bot in tier]
TARGET_SCHEMA_TYPES = {
    'Article', 'NewsArticle', 'BlogPosting', 'FAQPage', 'HowTo', 'Organization', 'Product',
    # what suits a page about a place or an app: LocalBusiness with its common subtypes, and software
    'LocalBusiness', 'Restaurant', 'CafeOrCoffeeShop', 'Bakery', 'BarOrPub', 'Store', 'ProfessionalService', 'Dentist',
    'Hotel', 'SoftwareApplication', 'WebApplication', 'MobileApplication',
}
QUESTION_START = re.compile(r'^(what|how|why|when|where|which|who|can|does|do|is|are|should|will)\b', re.I)
AUTHOR_CLASS = re.compile(r'author|byline', re.I)
# Jev's probability that the opening says what the page is about: at or above the first it passes, at or below the
# second it fails, and in between it warns. TypeSafe's suggested starting points, not yet tuned on real pages.
DIRECT_PASS, DIRECT_FAIL = 0.7, 0.3
FRESH_DAYS = 365
STALE_DAYS = 730


# Every check counts the same except these. llms.txt is scored but lightly: studies of hundreds of thousands of sites found
# no measurable effect on AI citations and Google does not use it, so a missing file should cost a little, not a fifth of a
# check's share (it stays a warning, and it is the one check whose value is still being argued about).
CHECK_WEIGHTS = {'llms_txt': 0.25}
POINTS = {PASS: 1, WARN: 0.5, FAIL: 0}

# What a page of a known kind is not expected to have (content_checks.py asks Jev for the kind). An article, a page of
# another kind, and a page whose kind is not known are expected to have everything.
_PUBLISHED = ('author', 'dates', 'freshness')
NOT_EXPECTED = {
    'documentation': ('author',),
    **dict.fromkeys(('homepage', 'product', 'service', 'listing', 'local_business'), _PUBLISHED),
}


def _share(checks):
    weights = [CHECK_WEIGHTS.get(c['id'], 1) for c in checks]
    return sum(POINTS[c['status']] * w for c, w in zip(checks, weights, strict=True)) / sum(weights)


def weighted_score(checks):
    """0 to 100: each check earns its status's points times its weight (1 unless listed in CHECK_WEIGHTS)."""
    return round(100 * _share(checks))


def _leave_out_unexpected(checks, page_type):
    """(scored, left out). A check this kind of page is not expected to pass is left out when it did not pass and leaving
    it out cannot lower the score, so knowing the kind never costs a page anything. One that passes still counts."""
    unexpected = [c for c in checks if c['id'] in NOT_EXPECTED.get(page_type, ()) and c['status'] != PASS]
    scored, left_out = checks, []
    for check in sorted(unexpected, key=lambda c: POINTS[c['status']]):  # fails first, which lifts the share for warnings
        if POINTS[check['status']] <= _share(scored):
            scored = [c for c in scored if c is not check]
            left_out.append(check)
    return scored, [c for c in checks if c in left_out]


def _origin(final_url):
    parsed = urlparse(final_url)
    return f'{parsed.scheme}://{parsed.netloc}'


def _check_llms_txt(final_url):
    text = _fetch_text(f'{_origin(final_url)}/llms.txt')
    if text and not text.lstrip().lower().startswith(('<!doctype', '<html')):
        return _check('llms_txt', 'llms.txt', PASS, 'llms.txt found.')
    return _check('llms_txt', 'llms.txt', WARN, 'No llms.txt found (optional guidance file for AI crawlers). '
                  'It counts for little in the score: there is no evidence yet that it changes whether AI cites a site.')


def _check_ai_crawlers(final_url):
    origin = _origin(final_url)
    robots_text = _fetch_text(f'{origin}/robots.txt')
    if robots_text is None:
        return _check('ai_crawlers', 'AI crawler access', PASS, 'No robots.txt; AI crawlers are not restricted.')

    parser = RobotFileParser()
    parser.parse(robots_text.splitlines())
    blocked = {tier: [bot for bot in bots if not parser.can_fetch(bot, f'{origin}/')] for tier, bots in AI_BOT_TIERS.items()}
    answer_blocked = blocked['search'] + blocked['user']  # what keeps a site out of AI answers
    training_note = (f' Training crawlers blocked (a choice, not scored): {", ".join(blocked["training"])}.'
                     if blocked['training'] else '')

    if not answer_blocked:
        return _check('ai_crawlers', 'AI crawler access', PASS,
                      f'AI search and assistant crawlers are allowed ({len(AI_BOT_TIERS["search"]) + len(AI_BOT_TIERS["user"])} '
                      f'checked).{training_note}')
    status = FAIL if len(blocked['search']) == len(AI_BOT_TIERS['search']) else WARN
    return _check('ai_crawlers', 'AI crawler access', status,
                  f'Blocked by robots.txt: {", ".join(answer_blocked)}.{training_note}')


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
                  'JSON-LD present, but no Article, FAQPage, HowTo, Organization, Product, LocalBusiness or '
                  'SoftwareApplication type.')


def _content_root(soup):
    return soup.find('main') or soup.find('article') or soup.body or soup


def opening_paragraphs(soup):
    """The first substantial paragraphs of the page's content, which the direct-answer check is judged on."""
    paragraphs = [p.get_text(' ', strip=True) for p in _content_root(soup).find_all('p')]
    return [text for text in paragraphs if len(text.split()) >= 10][:3]


def _check_direct_answer(soup, probability=None):
    """`probability` is Jev's that the opening says what the page is about (content_checks.py asks); without one the
    check counts words."""
    candidates = opening_paragraphs(soup)
    if not candidates:
        return _check('direct_answer', 'Direct-answer content', FAIL,
                      'No substantial paragraphs found near the top of the page.')
    if probability is not None:
        return _judged_direct_answer(probability)
    if any(20 <= len(text.split()) <= 60 for text in candidates):
        return _check('direct_answer', 'Direct-answer content', PASS,
                      'Concise, self-contained paragraph near the top (heuristic).')
    return _check('direct_answer', 'Direct-answer content', WARN,
                  'Opening paragraphs are very short or very long; AI engines favor a 20-60 word direct answer.')


def _judged_direct_answer(probability):
    status = PASS if probability >= DIRECT_PASS else FAIL if probability <= DIRECT_FAIL else WARN
    detail = f'AI judgment ({jev.label()}): {round(probability * 100)}% likely the opening says plainly what the page is about.'
    if status != PASS:
        detail += ' Open with a short paragraph that says what the page is or offers.'
    return _check('direct_answer', 'Direct-answer content', status, detail)


def faq_entries(soup):
    """(element, question, answer text) for each FAQ fold-out or definition list entry that asks something and has an
    answer. One with a heading inside it is left to the heading, so that a question is not found twice, and one in a menu
    or a footer is not the page's own."""
    for tag in soup.find_all(['summary', 'dt']):
        if tag.find(['h2', 'h3', 'h4']) or tag.find_parent(['nav', 'footer', 'aside']):
            continue
        question = ' '.join(tag.get_text(' ', strip=True).split())
        if not question.endswith('?'):
            continue
        if tag.name == 'summary':  # the rest of the fold-out is the answer
            strings = [s for s in tag.parent.find_all(string=True)
                       if tag not in s.parents and s.parent.name not in ('script', 'style', 'noscript', 'template')]
        else:
            definition = tag.find_next_sibling('dd')
            strings = [definition.get_text(' ', strip=True)] if definition else []
        answer = ' '.join(' '.join(strings).split())
        if answer:
            yield tag, question, answer


def _check_qa_structure(soup):
    headings = [' '.join(h.get_text(' ', strip=True).split()) for h in soup.find_all(['h2', 'h3', 'h4'])]
    questions = [h for h in headings if h.endswith('?') or QUESTION_START.match(h)]
    # many sites keep their questions in fold-outs rather than headings; one that repeats a heading is counted once
    folded = dict.fromkeys(question for _tag, question, _answer in faq_entries(soup) if question not in questions)
    count = len(questions) + len(folded)
    one, many = (('question in headings and FAQ fold-outs', 'questions in headings and FAQ fold-outs') if folded
                 else ('question-style heading(s)', 'question-style headings'))
    if count >= 2:
        return _check('qa_structure', 'Q&A structure', PASS, f'{count} {many}.')
    return _check('qa_structure', 'Q&A structure', WARN, f'{count} {one}; FAQ-style sections help AI answer engines.')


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
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _page_dates(soup, nodes):
    values = []
    for tag in soup.find_all('meta'):
        key = tag.get('property') or tag.get('itemprop') or tag.get('name') or ''
        if key in ('article:published_time', 'article:modified_time', 'datePublished', 'dateModified', 'date'):
            values.append(tag.get('content'))
    values += [t.get('datetime') for t in soup.find_all('time')]
    for node in nodes:
        values += [node.get('datePublished'), node.get('dateModified')]

    limit = datetime.now(UTC) + timedelta(days=1)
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
    age_days = (datetime.now(UTC) - newest).days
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


def run_geo_checks(soup, final_url, response_headers, rendered_words, direct_answer=None, page_type=None):
    """`page_type` is the kind of page, when known well enough to decide which checks are expected of it."""
    nodes, invalid = _json_ld_nodes(soup)
    dates = _page_dates(soup, nodes)
    last_modified = response_headers.get('Last-Modified')

    checks = [
        _check_llms_txt(final_url),
        _check_ai_crawlers(final_url),
        _check_structured_data(nodes, invalid),
        _check_direct_answer(soup, direct_answer),
        _check_qa_structure(soup),
        _check_author(soup, nodes),
        _check_dates(dates, last_modified),
        _check_freshness(dates, last_modified),
        _check_citations(soup, final_url),
        _check_js_rendering(soup, rendered_words),
    ]

    scored, left_out = _leave_out_unexpected(checks, page_type)
    result = {'score': weighted_score(scored), 'checks': scored}
    if left_out:
        result['notScored'] = {'pageType': page_type, 'labels': [c['label'] for c in left_out]}
    return result
