"""Whether a page that answered 200 is really the page asked for. A "page not found" that claims success (a soft 404), a
sign-in form or bot check, and a parked or unfinished site would otherwise be audited, scored and tracked like any page.

The plain case is read by code from the title and main heading. Otherwise Jev is asked once, about the title and the
first part of the text. A flag adds a warning to the report and keeps AI recommendations from being written; it changes
no score and never refuses an analysis."""
import re
from typing import Any

import jev
from content_checks import body_text, page_title

NOT_FOUND, BARRIER, PLACEHOLDER, REAL = 'not_found', 'barrier', 'placeholder', 'real'
OPTIONS = {
    REAL: 'A page with its own content, whatever the subject: an article, product, service, home page, list or documentation, '
          'including one that explains errors or sign-ins',
    NOT_FOUND: 'An error page, or a notice that what was asked for does not exist or is no longer there',
    BARRIER: 'A bot check, sign-in form, age gate or other barrier standing in front of the content',
    PLACEHOLDER: 'A placeholder: a domain for sale or parked, a web server default page, or a site that is not built yet',
}
QUESTION = 'What is a visitor shown here? Judge by `title` and `text`.'
SURE = 0.7  # enough to warn on the report
ALERT_SURE = 0.9  # enough to tell a tracked page's owner it has gone, which a wobble must never do
TEXT_CHARS = 1500
SHORT_PAGE_WORDS = 400  # an article about 404 errors says "404 Not Found" in its title too; an error page says little
NOT_FOUND_TITLE = re.compile(r'(error\s*)?404(\s*(error|page|not found))?|(page )?not found|'
                             r'(this )?page (cannot|can.?t) be found|(this )?page (does not|doesn.?t) exist', re.IGNORECASE)

MESSAGES = {
    NOT_FOUND: 'This looks like a \u201cpage not found\u201d page that was served as if it were a real one. The scores are '
               'for that page, not the one you meant. Search engines call this a soft 404: answer with status 404, or bring '
               'the page back.',
    BARRIER: 'This looks like a sign-in form, bot check or other barrier rather than the page behind it. The scores are for '
             'what stands in front.',
    PLACEHOLDER: 'This looks like a placeholder, such as a parked domain, a web server\u2019s default page or a site that is '
                 'not built yet. The scores are for the placeholder.',
}
SHORT_NAMES = {NOT_FOUND: 'a \u201cpage not found\u201d page', BARRIER: 'a sign-in or bot-check page',
               PLACEHOLDER: 'a placeholder page'}


def says_not_found(soup: Any, words: int) -> bool:
    """Whether the page's own title or main heading says it was not found, and the page says little else."""
    if words >= SHORT_PAGE_WORDS:
        return False
    heading = soup.find('h1')
    parts = re.split(r'\s[|\-\u2013\u2014\u00b7\u2022]\s', page_title(soup))
    if heading:
        parts.append(heading.get_text(' ', strip=True))
    return any(NOT_FOUND_TITLE.fullmatch(' '.join(part.split()).strip(' .!:')) for part in parts)


def check(soup: Any, words: int) -> dict[str, Any] | None:
    """{'kind', 'by', 'chance', 'message'} for a page that is not the real thing, else None. `words` is how many it shows.
    'by' is 'code' or the model that judged; without a TYPESAFE_API_KEY only code's plain case is found."""
    if says_not_found(soup, words):
        return _found(NOT_FOUND, 'code', 1.0)
    state = {'title': page_title(soup), 'text': body_text(soup)[:TEXT_CHARS]}
    if not (state['title'] or state['text']):
        return None
    picked = jev.picked(jev.ask(state, {'kind': jev.choice(QUESTION, OPTIONS)}), 'kind')
    if picked is None or picked[0] not in MESSAGES or picked[1] < SURE:
        return None
    return _found(picked[0], jev.label(), picked[1])


def _found(kind: str, by: str, chance: float) -> dict[str, Any]:
    opinion = '' if by == 'code' else f'AI judgment ({by}), which can be wrong. '
    return {'kind': kind, 'by': by, 'chance': round(chance, 2), 'message': opinion + MESSAGES[kind]}


def is_sure(problem: dict[str, Any] | None) -> bool:
    """Whether a stored flag is certain enough to act on by itself."""
    if not problem:
        return False
    return problem.get('by') == 'code' or (problem.get('chance') or 0) >= ALERT_SURE
