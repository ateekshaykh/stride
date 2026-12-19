"""What Jev reads in a page's words: the things plain code cannot measure, such as whether the title says what the page
is about. Each analyzed page gets two requests: a small one for the GEO "Direct-answer content" check (geo_checks.py),
and one that carries all the content questions. They are kept apart because the answer to a question depends on what else
is sent with it: in one shared request the GEO check changed status on 8 of 44 pages.

The content checks are advice, not measurements. They are shown as their own group, change no score, never raise an
alert, and only ever pass or warn. The page type asked with them does count: when Jev is sure enough of it, geo_checks.py
stops expecting of that kind of page what it need not have. A question Jev is unsure about is left out rather than guessed. Without a TYPESAFE_API_KEY, or when the
call fails, none of these appears; the group then holds only what code counts about links and alt text
(alt_link_checks.py)."""
import copy
from typing import Any

import jev
from geo_checks import opening_paragraphs
from seo_checks import PASS, WARN, _check

# How sure Jev has to be before anything is said. In between is "unsure", and the check is left out.
SURE_YES, SURE_NO = 0.7, 0.3
PAGE_TYPE_SURE = 0.6  # enough to say on the report what the page was read as
SCORED_TYPE_SURE = 0.7  # enough to change which checks are scored

# How much of the page is sent.
MAX_TEXT_CHARS = 6000
MAX_FIELD_CHARS = 1000
MAX_HEADINGS = 20
MIN_WORDS = 50  # below this there is too little to judge (often a page built by JavaScript)

DIRECT_ANSWER = 'The opening paragraphs say plainly what this page is about or what it offers'

PAGE_TYPES = {
    'article': 'A news story, blog post, essay or encyclopedia entry published to be read',
    'product': 'A page about one particular product or plan that can be bought or downloaded',
    'service': 'A page describing a service that a business or person offers',
    'homepage': 'The front page of a website, introducing it as a whole and linking onward',
    'listing': 'Mainly a list of many items: a category, search results or an index of posts',
    'documentation': 'Reference or how-to documentation for software or a product',
    'local_business': 'A page for one business at a physical place, with its address or opening hours',
    'other': 'Anything else, such as a sign-in form, a legal notice or an error page',
}

# (check id, label, question name, question, whether "yes" is the good answer, what yes means, what to do about it)
CHECKS = (
    ('content_title', 'Title says what the page is', 'title',
     'Does `title` say what this page in particular is about, rather than only naming the website or using a generic word '
     'such as Home or Welcome?', True, 'the title says what this page in particular is about',
     'Name the thing this page is about in its title.'),
    ('content_description', 'Meta description fits the page', 'description_matches',
     'Is `meta_description` an accurate summary of what `text` actually contains?', True,
     'the meta description matches what is on the page',
     'Rewrite the meta description to summarise what this page really says.'),
    ('content_snippet', 'Meta description gives a reason to click', 'description_reason',
     'Does `meta_description` tell a searcher something concrete that they will find or get on this page?', True,
     'the meta description promises something concrete',
     'Say in the meta description what a visitor will find: the answer, the product, the price or the steps.'),
    ('content_specific', 'Concrete details', 'specific',
     'Does `text` mostly give concrete details, such as names, places, prices, figures, dates, steps or examples, rather '
     'than general statements that could appear on any website?', True, 'the text gives concrete details',
     'Replace general statements with facts: names, numbers, places, examples.'),
    ('content_claims', 'Claims are backed up', 'claims',
     'Does `text` claim that a company, product or service is the best, the leading one or number one, or guarantee a '
     'result, without giving any source, figure or example that backs it up?', False,
     'the page makes strong claims without backing them up',
     'Back each strong claim with a source, a number or an example, or take it out.'),
    ('content_audience', 'Says who it is for', 'audience',
     'Does `text` say or make obvious what kind of reader or customer this page is meant for?', True,
     'the page makes clear who it is for', 'Say early on who this page is for.'),
)
NEEDS_DESCRIPTION = ('description_matches', 'description_reason')


def _clip(text: str, limit: int = MAX_FIELD_CHARS) -> str:
    return ' '.join(text.split())[:limit]


def body_text(soup: Any) -> str:
    """The page's own words as served, without scripts, menus and footers."""
    root = copy.copy(soup.find('main') or soup.body or soup)
    for tag in root(['script', 'style', 'noscript', 'template', 'svg', 'nav', 'footer', 'aside']):
        tag.decompose()
    return ' '.join(root.get_text(' ', strip=True).split())


def page_title(soup: Any) -> str:
    return _clip(soup.title.get_text(' ', strip=True) if soup.title else '')


def opening_state(soup: Any) -> dict[str, Any] | None:
    """What the direct-answer question is asked about, or None when the page has no paragraph worth asking about."""
    paragraphs = [_clip(text) for text in opening_paragraphs(soup)]
    return {'title': page_title(soup), 'opening_paragraphs': paragraphs} if paragraphs else None


def page_state(soup: Any) -> dict[str, Any] | None:
    """What the content questions are asked about: the title, meta description, headings and the first part of the text,
    never the address. None when there is too little text to judge."""
    text = body_text(soup)
    if len(text.split()) < MIN_WORDS:
        return None
    meta = soup.find('meta', attrs={'name': 'description'})
    headings = [_clip(h.get_text(' ', strip=True), 150) for h in soup.find_all(['h1', 'h2', 'h3'])]
    return {
        'title': page_title(soup),
        'meta_description': _clip((meta.get('content') or '') if meta else ''),
        'headings': [h for h in headings if h][:MAX_HEADINGS],
        'text': text[:MAX_TEXT_CHARS],
    }


def questions_for(state: dict[str, Any]) -> dict[str, Any]:
    """Only the questions this page can answer."""
    questions: dict[str, Any] = {'page_type': jev.choice('What kind of web page is this?', PAGE_TYPES)}
    for _id, _label, name, question, *_ in CHECKS:
        if name == 'title' and not state['title']:
            continue  # the SEO "Title tag" check already says it is missing
        if name in NEEDS_DESCRIPTION and not state['meta_description']:
            continue  # likewise for the "Meta description" check
        questions[name] = jev.noul(question)
    return questions


def direct_answer_probability(state: dict[str, Any]) -> float | None:
    """How likely it is that the page's opening says what the page is about."""
    return jev.probability(jev.ask(state, {'direct_answer': jev.noul(DIRECT_ANSWER)}), 'direct_answer')


def _judged_check(check_id: str, label: str, chance: float, yes_is_good: bool, meaning: str, advice: str) -> Any:
    """A check when Jev is sure one way or the other, else None."""
    if SURE_NO < chance < SURE_YES:
        return None
    good = (chance >= SURE_YES) == yes_is_good
    detail = f'AI judgment ({jev.label()}): {round(chance * 100)}% likely {meaning}.'
    return _check(check_id, label, PASS if good else WARN, detail if good else f'{detail} {advice}')


def content_group(answers: dict[str, Any] | None) -> dict[str, Any] | None:
    """{'pageType', 'checks'} from Jev's answers, or None when nothing could be judged. 'scoredType' is added when the
    page type is sure enough to decide which scored checks apply."""
    checks = []
    for check_id, label, name, _question, yes_is_good, meaning, advice in CHECKS:
        chance = jev.probability(answers, name)
        check = None if chance is None else _judged_check(check_id, label, chance, yes_is_good, meaning, advice)
        if check:
            checks.append(check)
    kind = jev.picked(answers, 'page_type')
    page_type = kind[0] if kind and kind[0] in PAGE_TYPES and kind[0] != 'other' and kind[1] >= PAGE_TYPE_SURE else None
    if not (checks or page_type):
        return None
    group = {'pageType': page_type, 'checks': checks}
    if page_type and kind[1] >= SCORED_TYPE_SURE:
        group['scoredType'] = page_type
    return group


def judge_page(soup: Any) -> tuple[float | None, dict[str, Any] | None]:
    """Asks Jev about a page. Returns (the direct-answer probability, the content group); either is None when there is
    nothing to go on. The scored check is asked first, so it is the one still answered at the edge of a spending cap."""
    opening, page = opening_state(soup), page_state(soup)
    probability = direct_answer_probability(opening) if opening else None
    group = content_group(jev.ask(page, questions_for(page))) if page else None
    return probability, group
