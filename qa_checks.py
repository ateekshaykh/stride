"""Whether a page's question headings are real questions with an answer under them. Code finds headings shaped like
questions, and FAQ fold-outs and definition lists, with the text under each; Jev judges them, in one request per page.

This is advice in the "Content quality" group, like content_checks.py: it changes no score and never raises an alert.
The scored "Q&A structure" check (geo_checks.py) still counts question-shaped headings; Jev was not reliable enough about
sales headings ("Which is the right fit for you?") for its verdict to decide a score. Without a TYPESAFE_API_KEY, or when
the call fails, there is no such item."""
import re
from typing import Any

from bs4 import NavigableString, Tag

import jev
from geo_checks import QUESTION_START, _check_qa_structure
from seo_checks import PASS, WARN, _check

MAX_HEADINGS = 10
HEADING_CHARS = 160
TEXT_CHARS = 600
MAX_STRINGS = 200  # enough text to fill TEXT_CHARS, without walking to the end of a long page for every heading
SURE, SURE_NOT = 0.7, 0.3
NAMED = 3  # unanswered headings quoted in the detail
HEADING_TAGS = ('h1', 'h2', 'h3', 'h4')
NOT_TEXT = ('script', 'style', 'noscript', 'template')
# A heading that pitches to the visitor ("Need a VPN for your team?") is not a question they came with. Jev is often sure
# it is one, so code leaves these out before it is asked.
PITCH = re.compile(r'(need|looking (for|to)|ready (to|for)|want|interested in|searching for|(have|got) (a )?questions?|'
                   r'still (have|got|need|not sure|unsure|looking|wondering))\b', re.IGNORECASE)

REAL_QUESTION = ('Would someone search for what `sections[{0}].heading` asks? Count direct questions and "How to ..." or '
                 '"How X works" headings. Do not count slogans, feedback or contact prompts, list labels, or titles about '
                 'the company such as "How we work".')
ANSWERED = 'Does `sections[{0}].text` itself answer `sections[{0}].heading`, rather than only introducing or linking to it?'


def _clean(strings: list[str]) -> str:
    return ' '.join(' '.join(strings).split())[:TEXT_CHARS]


def _under(heading: Any) -> str:
    """The words from a heading to the next one of the same or a higher level, so that subsections are part of the answer."""
    level, found = int(heading.name[1]), []
    for node in heading.next_elements:
        if isinstance(node, Tag) and node.name in HEADING_TAGS and int(node.name[1]) <= level:
            break
        if (isinstance(node, NavigableString) and heading not in node.parents and node.parent is not None
                and node.parent.name not in NOT_TEXT and not node.find_parent(['nav', 'footer'])):
            found.append(str(node))
            if len(found) >= MAX_STRINGS:
                break
    return _clean(found)


def _text_for(tag: Any, heading: str) -> str:
    """What stands as the answer to this heading, or '' when the element is not one that asks a question."""
    if tag.name == 'summary':  # a FAQ fold-out: the rest of it is the answer
        if not heading.endswith('?') or tag.parent is None:
            return ''
        return _clean([s for s in tag.parent.find_all(string=True)
                       if tag not in s.parents and s.parent is not None and s.parent.name not in NOT_TEXT])
    if tag.name == 'dt':
        answer = tag.find_next_sibling('dd')
        return _clean([answer.get_text(' ', strip=True)]) if answer is not None and heading.endswith('?') else ''
    return _under(tag) if heading.endswith('?') or QUESTION_START.match(heading) else ''


def sections(soup: Any) -> list[dict[str, str]]:
    """[{'heading', 'text'}] for the page's question-like headings that have text under them, at most MAX_HEADINGS, those
    ending in "?" first."""
    found, seen = [], set()
    for tag in soup.find_all(['h2', 'h3', 'h4', 'summary', 'dt']):
        heading = ' '.join(tag.get_text(' ', strip=True).split())[:HEADING_CHARS]
        if not heading or heading in seen or PITCH.match(heading) or tag.find_parent(['nav', 'footer', 'aside']):
            continue
        text = _text_for(tag, heading)
        if text:
            seen.add(heading)
            found.append({'heading': heading, 'text': text})
    return sorted(found, key=lambda s: not s['heading'].endswith('?'))[:MAX_HEADINGS]


def chances(found: list[dict[str, str]]) -> list[tuple[float | None, float | None]] | None:
    """(real question, answered) as probabilities for each section, or None when Jev could not be asked."""
    questions: dict[str, Any] = {}
    for i in range(len(found)):
        questions[f'real{i}'] = jev.noul(REAL_QUESTION.format(i))
        questions[f'answered{i}'] = jev.noul(ANSWERED.format(i))
    reply = jev.ask({'sections': found}, questions)
    if reply is None:
        return None
    return [(jev.probability(reply, f'real{i}'), jev.probability(reply, f'answered{i}')) for i in range(len(found))]


def counts(real: float | None, answered: float | None) -> bool:
    """Whether a heading is, surely enough, a real question with its answer."""
    return real is not None and answered is not None and real >= SURE and answered >= SURE


def _could_count(real: float | None, answered: float | None) -> bool:
    """Whether, for all Jev can tell, a heading may yet be a real question with its answer."""
    return real is not None and answered is not None and real > SURE_NOT and answered > SURE_NOT


def advice_check(soup: Any) -> Any:
    """The "Questions are answered" item, or None when there is nothing to say: no key, no question-like heading, no reply,
    or a model too unsure to say either way."""
    if not jev.is_configured():
        return None
    found = sections(soup)
    judged = chances(found) if found else None
    if judged is None or all(real is None for real, _answered in judged):
        return None
    good = sum(counts(*pair) for pair in judged)
    unanswered = [section['heading'][:80] for section, (real, answered) in zip(found, judged, strict=True)
                  if real is not None and answered is not None and real >= SURE and answered <= SURE_NOT]
    summary = (f'AI judgment ({jev.label()}): {good} of {len(found)} question-like heading{"" if len(found) == 1 else "s"} '
               f'{"is a real question" if good == 1 else "are real questions"} answered right below.')
    # The scored "Q&A structure" check reads only how headings are worded, so the two can disagree; say why when they do.
    scored_passes = _check_qa_structure(soup)['status'] == PASS
    why_scored_passes = (' \u201cQ&A structure\u201d passes because it looks at how headings are worded, not at what is under '
                         'them.' if scored_passes else '')
    if unanswered:
        named = ', '.join(f'"{heading}"' for heading in unanswered[:NAMED])
        more = f' and {len(unanswered) - NAMED} more' if len(unanswered) > NAMED else ''
        return _check('content_answers', 'Questions are answered', WARN,
                      f'{summary} Nothing under {named}{more} answers what it asks. Answer each one right below its heading.'
                      f'{why_scored_passes}')
    if good >= 2:
        if not scored_passes:  # only fold-outs and definition lists can do this: it does not count them
            summary += (' \u201cQ&A structure\u201d still warns: it counts only h2 to h4 headings, not FAQ fold-outs or '
                        'lists.')
        return _check('content_answers', 'Questions are answered', PASS, summary)
    if good + sum(_could_count(*pair) and not counts(*pair) for pair in judged) >= 2:
        return None
    return _check('content_answers', 'Questions are answered', WARN,
                  f'{summary} Put the questions readers ask in headings and answer each one right below.'
                  f'{why_scored_passes}')
