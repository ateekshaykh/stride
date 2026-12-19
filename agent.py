import json
import logging
import os
import re
import threading
from collections.abc import Callable
from typing import Any, cast

from openai import OpenAI
from openai.types.chat import ChatCompletionFunctionToolParam, ChatCompletionMessageFunctionToolCall

import jev

logger = logging.getLogger(__name__)

# Why an AI helper had nothing to give, for the page to say plainly instead of showing an empty result that looks like
# "all clear". None means it worked (or was never asked). The reason is kept per thread, because analyses run on several.
NOT_CONFIGURED = 'not_configured'  # no OPENAI_API_KEY
SPEND_CAP = 'spend_cap'  # the shared OPENAI_CALLS_PER_DAY/_MONTH limit is used up
UNAVAILABLE = 'unavailable'  # OpenAI refused or failed the request: no credits, rate limit, outage, an unreadable reply
_state = threading.local()


def last_status() -> str | None:
    """The reason the most recent AI call on this thread produced nothing, or None."""
    return getattr(_state, 'status', None)


def reset_status() -> None:
    _state.status = None


def _failed(what: str, exc: Exception | None = None) -> None:
    """Notes that a call failed and logs the real cause for the operator (the class, HTTP status and OpenAI's error code, never
    the message, which can carry parts of a key or of the request). The user is only told that the service is unavailable."""
    _state.status = UNAVAILABLE
    logger.warning('OpenAI request for %s failed: %s status=%s code=%s', what, type(exc).__name__ if exc else 'empty reply',
                   getattr(exc, 'status_code', None), getattr(exc, 'code', None))


DEFAULT_MODEL = os.environ.get('OPENAI_MODEL', 'gpt-4o-mini')
MAX_TOOL_ROUNDS = 4

RECOMMENDATION_SYSTEM_PROMPT = """You are a website performance and SEO/GEO/AEO advisor.
You are given structured analysis data for one web page: performance metrics, Core Web
Vitals, a PageSpeed Insights score, classic SEO checks, GEO/AEO (AI-search-readiness)
checks, an automated accessibility audit and, under "content", advice about the page's wording, links and alt
text. A check there whose detail starts "AI judgment" is another AI model's reading (it can be wrong, so say "may" when
you rest on it); the rest were counted by code. The checks are already marked pass/warn/fail; the
timing measurements (ttfb, lcp, cls, inp) carry a rating under "performance.ratings": good,
needs improvement or poor, by Google's published thresholds.

Identify the most impactful problems and turn them into concrete, prioritized
recommendations. Only base recommendations on checks that failed or warned, or on a measurement
rated "needs improvement" or "poor", in the data you were given — never invent an issue the
data doesn't support, and never recommend fixing something that already passed or is rated good.

You are also told which technologies the site appears to use ("technology": platform, framework,
hosting), detected from public clues, so they can be wrong. When one is listed that matters for a
fix, give the fix in that technology's own terms (a setting or kind of plugin in WordPress, a built-in
feature in Next.js, a theme setting in Shopify, and so on) instead of generic advice. Never name a
specific plugin, setting or version you are not sure exists, and if nothing relevant is listed keep
the advice general. Never recommend switching technology.

Respond ONLY with JSON in this exact shape:
{"recommendations": [{"priority": 1, "issue": "...", "impact": "...", "fix": "...",
 "impactLevel": "high", "effort": "low", "evidence": ["title"]}]}
- impactLevel: how much fixing it would help, "high", "medium" or "low".
- effort: how much work the fix takes, "low" (a few minutes or one line), "medium" or "high".
- evidence: the "id" of each failed or warned check that this recommendation rests on, or, for
  a performance problem, one of: ttfb, loadTime, pageWeight, totalWeight, requestCount, lcp,
  cls, inp, pagespeed. Use only ids that appear in the data you were given.
Put high-impact, low-effort fixes first (1 = do this first). Return at most 8 items. If
everything passed, return an empty list.

Each warned check under "content" must appear in the evidence of some recommendation: fold it into the one on the same
subject when there is one (a title that does not say what the page is about belongs with the title check), otherwise give
it its own."""

# No "GEO" here or in what is sent: the model read it as geography and told a site to localise its content.
COMPARE_SYSTEM_PROMPT = """You are a website performance, SEO and AI-search advisor. You are
given summary metrics for two or more websites that were just analyzed. Write a short
comparative summary (plain text, a few short paragraphs or a bullet list) explaining which
site is ahead on performance (the PageSpeed score first, then load times), SEO (seoScore) and
AI-search readiness (aiSearchScore: how ready the page is to be read and quoted by AI
assistants), and where the trailing site(s) need to catch up. Scores are out of 100 and higher is better; loadTime and ttfb are in seconds and
lower is better. Each entry lists what it "leadsOn" and is "behindOn", worked out from the numbers:
say a site needs to catch up only on what its own behindOn lists. Only use the numbers given to you. They do not say why a score is low, so never
suggest what to change, not even in general words such as content, metadata or optimisation: say
which score is behind and by how much, and that the site's full report says what to fix.
Some entries may be marked "unavailable" (the site could not be analyzed) or "partial" (only
some metrics could be collected). One with "problem" was not the page asked for, such as an error page or a sign-in
form. Say so plainly; never guess at missing numbers."""

CHAT_SYSTEM_PROMPT = """You are a website performance and SEO/GEO/AEO advisor with access
to this tool's analysis history through function calls. Always call a tool to look up real
stored data before answering a question about a specific site; never invent metrics or
scores. If no analysis exists yet for a URL the user asks about, say so and suggest they
analyze it first instead of guessing.

Stored checks come in two separate lists. "measuredByCode" was measured or counted by rules. "aiOpinions" is one AI
model's reading of the wording and may be wrong: call each one that AI's opinion. No other check is an AI opinion. The
recommendations are written advice based on both lists; one marked "AI opinion:" rests on the second alone. When the
question is about wording or content, include the opinions that say something may be a problem.

End each point you make about a stored check with that check's id in square brackets, such as [title] or
[content_claims]; put two ids in one bracket when a point rests on both. Use only ids from "measuredByCode" and
"aiOpinions"; a point about a speed or size number needs none."""

TOOLS: list[ChatCompletionFunctionToolParam] = [
    {
        'type': 'function',
        'function': {
            'name': 'get_latest_analysis',
            'description': (
                'Get the most recent stored analysis (performance metrics, SEO checks, '
                'GEO/AEO checks, and recommendations) for a URL that was previously analyzed.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'url': {'type': 'string', 'description': 'The exact URL previously analyzed.'},
                },
                'required': ['url'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'list_recent_analyses',
            'description': 'List the most recently analyzed URLs with their scores.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'limit': {'type': 'integer', 'description': 'Max results, default 10, max 25.'},
                },
                'required': [],
            },
        },
    },
]

OPENAI_TIMEOUT_SECONDS = 45.0

# A global spend cap, set by limits.py (see OPENAI_CALLS_PER_DAY/_MONTH there); None means uncapped,
# which is also what every test here gets unless it sets this itself. A module attribute rather
# than a parameter so this file still doesn't need to import the app or know how the cap works.
spend_ok: Callable[[], bool] | None = None

_client: OpenAI | None = None
_client_checked = False


def _spend_allowed() -> bool:
    return spend_ok is None or spend_ok()


def is_configured() -> bool:
    """Whether an OPENAI_API_KEY is set, so recommendations, comparison summaries and Ask AI can work."""
    return bool(os.environ.get('OPENAI_API_KEY'))


def _get_client() -> OpenAI | None:
    global _client, _client_checked
    if not _client_checked:
        api_key = os.environ.get('OPENAI_API_KEY')
        # The library default is a 10-minute timeout with 2 retries; one hung request would
        # hold one of the two job workers for that long.
        _client = OpenAI(api_key=api_key, timeout=OPENAI_TIMEOUT_SECONDS, max_retries=1) if api_key else None
        _client_checked = True
    return _client


IMPACT_RANK = {'high': 3, 'medium': 2, 'low': 1}
EFFORT_RANK = {'low': 1, 'medium': 2, 'high': 3}
METRIC_EVIDENCE = {
    'ttfb': 'Time to first byte', 'loadTime': 'Load time', 'pageWeight': 'Page weight', 'totalWeight': 'Total weight',
    'requestCount': 'Requests made', 'lcp': 'Largest Contentful Paint', 'cls': 'Cumulative Layout Shift',
    'inp': 'Interaction to Next Paint', 'pagespeed': 'PageSpeed score',
}
MAX_EVIDENCE = 5
AI_OPINION = 'AI opinion: '
# Google's published limits: at or below the first is good, above the second is poor. The measurements are raw numbers, and
# a model given 9644 with no unit does not reliably see a slow page, so each one is handed over with its rating.
# Time to first byte is in seconds, as stored; LCP and INP are in milliseconds; CLS has no unit.
PERFORMANCE_THRESHOLDS = {'ttfb': (0.8, 1.8), 'lcp': (2500, 4000), 'cls': (0.1, 0.25), 'inp': (200, 500)}
PERFORMANCE_UNITS = {'ttfb': 'seconds', 'loadTime': 'seconds', 'lcp': 'milliseconds', 'inp': 'milliseconds',
                     'pageWeight': 'bytes', 'totalWeight': 'bytes'}


def performance_ratings(analysis: dict[str, Any]) -> dict[str, str]:
    """'good', 'needs improvement' or 'poor' for each timing measurement the analysis has."""
    vitals = analysis.get('coreWebVitals') or {}
    values = {'ttfb': analysis.get('ttfb'), 'lcp': vitals.get('lcp'), 'cls': vitals.get('cls'), 'inp': vitals.get('inp')}
    ratings = {}
    for name, value in values.items():
        if isinstance(value, int | float):
            good, poor = PERFORMANCE_THRESHOLDS[name]
            ratings[name] = 'good' if value <= good else 'poor' if value > poor else 'needs improvement'
    return ratings


def _judged_ids(analysis: dict[str, Any]) -> set[str]:
    """The checks a model judged, so a recommendation resting only on them can say it is an opinion."""
    return {str(check['id']) for group in ('geo', 'content')
            for check in (analysis.get(group) or {}).get('checks') or []
            if isinstance(check, dict) and check.get('id') and jev.is_judgment(check.get('detail'))}


def _evidence_catalogue(analysis: dict[str, Any]) -> dict[str, str]:
    """Everything a recommendation may cite: the checks that failed or warned, and the performance measurements."""
    catalogue = dict(METRIC_EVIDENCE)
    for group in ('seo', 'geo', 'content', 'a11y'):
        for check in (analysis.get(group) or {}).get('checks') or []:
            if isinstance(check, dict) and check.get('status') != 'pass' and check.get('id'):
                label = str(check.get('label') or check['id'])
                # the recommendation's own words state things as fact, so what it rests on says when that was an opinion
                catalogue[str(check['id'])] = f'{label} (AI judgment)' if jev.is_judgment(check.get('detail')) else label
    return catalogue


def normalize_recommendations(recommendations: list[Any], analysis: dict[str, Any]) -> list[Any]:
    """Checks what the model said against the data and puts the quick wins first.

    `evidence` keeps only ids the analysis really has (a made-up one is dropped) and becomes [{id, label}] so the page can
    name them. One resting only on checks a model judged gets "AI opinion:" before its issue: its words state things as
    fact, and they are all that is saved (the report, the export and Ask AI). `impactLevel` and `effort` must be one of
    high/medium/low or they are dropped. When any recommendation carries both, the list is ranked by impact divided by
    effort, so a high-impact, low-effort fix comes before a high-impact, high-effort one, ties keep the model's order, and
    the priorities are renumbered 1, 2, 3...
    A list with none of these fields comes back as it was."""
    catalogue, judged = _evidence_catalogue(analysis), _judged_ids(analysis)
    cleaned: list[Any] = []
    for rec in recommendations:
        if not isinstance(rec, dict):
            cleaned.append(rec)
            continue
        rec = dict(rec)
        for key, ranks in (('impactLevel', IMPACT_RANK), ('effort', EFFORT_RANK)):
            value = str(rec.get(key, '')).strip().lower()
            if value in ranks:
                rec[key] = value
            else:
                rec.pop(key, None)
        raw = rec.pop('evidence', None)
        ids = [i for i in (raw if isinstance(raw, list) else []) if isinstance(i, str) and i in catalogue]
        ids = list(dict.fromkeys(ids))
        if ids and judged.issuperset(ids):
            rec['issue'] = f'{AI_OPINION}{str(rec.get("issue", "")).removeprefix(AI_OPINION)}'
        ids = ids[:MAX_EVIDENCE]
        if ids:
            rec['evidence'] = [{'id': i, 'label': catalogue[i]} for i in ids]
        cleaned.append(rec)

    if not any(isinstance(r, dict) and 'impactLevel' in r and 'effort' in r for r in cleaned):
        return cleaned

    def worth(rec: Any) -> float:
        if not isinstance(rec, dict):
            return 0.0
        return IMPACT_RANK.get(rec.get('impactLevel', 'medium'), 2) / EFFORT_RANK.get(rec.get('effort', 'medium'), 2)

    ranked = sorted(enumerate(cleaned), key=lambda pair: (-worth(pair[1]), pair[0]))
    ordered = [rec for _, rec in ranked]
    for number, rec in enumerate((r for r in ordered if isinstance(r, dict)), start=1):
        rec['priority'] = number
    return ordered


def generate_recommendations(url: str, analysis: dict[str, Any]) -> list[Any] | None:
    """The ranked recommendations, [] when the model found nothing to fix, or None when it could not be asked or did not
    answer; last_status() then says why."""
    reset_status()
    client = _get_client()
    if client is None:
        _state.status = NOT_CONFIGURED
        return None
    if not _spend_allowed():
        _state.status = SPEND_CAP
        return None

    payload = {
        'url': url,
        'performance': {
            'ttfb': analysis['ttfb'],
            'loadTime': analysis['loadTime'],
            'pageWeight': analysis['pageWeight'],
            'totalWeight': analysis['totalWeight'],
            'requestCount': analysis['requestCount'],
            'coreWebVitals': analysis['coreWebVitals'],
            'pagespeed': analysis['pagespeed'],
            'slowResources': analysis['slowResources'],
            'units': PERFORMANCE_UNITS,
            'ratings': performance_ratings(analysis),
        },
        'seo': analysis['seo'],
        # without what was left out for this kind of page: the writer would only recommend adding it
        'geo': {key: value for key, value in analysis['geo'].items() if key != 'notScored'},
        'accessibility': analysis.get('a11y'),  # automated axe findings; None when the audit could not run
        'content': analysis.get('content'),  # wording, link and alt text advice; None when there is none
        'technology': [{'name': t['name'], 'category': t['category']} for t in analysis.get('technology') or []],
    }

    try:
        response = client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[
                {'role': 'system', 'content': RECOMMENDATION_SYSTEM_PROMPT},
                {'role': 'user', 'content': json.dumps(payload, default=str)},
            ],
            response_format={'type': 'json_object'},
            temperature=0.2,
        )
        content = response.choices[0].message.content
        if content is None:
            _failed('recommendations')
            return None
        data = json.loads(content)
    except Exception as exc:
        _failed('recommendations', exc)
        return None

    recommendations = data.get('recommendations')
    if not isinstance(recommendations, list):
        return []
    return normalize_recommendations(recommendations, analysis)


# (key as sent, what a reader calls it, whether more is better, unit)
COMPARED = (('pagespeedScore', 'PageSpeed score', True, 'points'), ('seoScore', 'SEO score', True, 'points'),
            ('aiSearchScore', 'AI-search readiness', True, 'points'), ('loadTime', 'load time', False, 'seconds'),
            ('ttfb', 'time to first byte', False, 'seconds'))


def _standings(summaries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The sites as the model sees them, each saying what it leads on and what it is behind on. Left to work that out, the
    model told the site that led on a score to catch up on it."""
    sites = [{('aiSearchScore' if key == 'geoScore' else key): value for key, value in entry.items()} for entry in summaries]
    for key, name, more_is_better, unit in COMPARED:
        having = [site for site in sites if isinstance(site.get(key), int | float)]
        if not having:
            continue
        best = (max if more_is_better else min)(site[key] for site in having)
        leaders = [site for site in having if site[key] == best]
        if len(leaders) == len(having):  # one site only, or all level
            continue
        for site in having:
            if site[key] == best:
                site.setdefault('leadsOn', []).append(name)
            else:
                gap = f'{round(abs(best - site[key]), 2):g} {unit}'
                site.setdefault('behindOn', []).append(f'{name}: {gap} behind {leaders[0]["url"]}')
    return sites


def compare_websites(summaries: list[dict[str, Any]]) -> str | None:
    reset_status()
    client = _get_client()
    if client is None:
        _state.status = NOT_CONFIGURED
        return None
    if not _spend_allowed():
        _state.status = SPEND_CAP
        return None

    try:
        response = client.chat.completions.create(
            model=DEFAULT_MODEL,
            messages=[
                {'role': 'system', 'content': COMPARE_SYSTEM_PROMPT},
                {'role': 'user', 'content': json.dumps(_standings(summaries), default=str)},
            ],
            temperature=0.3,
        )
        text = response.choices[0].message.content
        if not text:
            _failed('the comparison')
        return text or None
    except Exception as exc:
        _failed('the comparison', exc)
        return None


# The model ends a point with the id of the check it came from (see CHAT_SYSTEM_PROMPT) and code turns that into the label.
# Asked to write the label itself, it left it off opinions and put it on measurements.
_LISTS = r'(?:measuredByCode|aiOpinions|ai_opinions)'
# it sometimes writes more than the id: aiOpinions.content_claims, or (AI opinion: direct_answer)
_PREFIX = re.compile(rf'^(?:{_LISTS}|AI opinion)[ \t]*[:.][ \t]*')
_ONE_ID = rf'(?:{_PREFIX.pattern[1:]})?[a-z][\w-]*'
_IDS = rf'{_ONE_ID}(?:[ \t]*,[ \t]*{_ONE_ID})*'
_REFERENCE = re.compile(rf'[ \t]*`?(?:\[(?P<square>{_IDS})\](?!\()|\((?P<round>{_IDS})\))`?')
_LABEL = r'\((?:partly )?AI opinion\)'
_OWN_LABEL = re.compile(rf'[ \t]*{_LABEL}(?:[ \t]*,(?=[ \t]*[\[(]))?', re.IGNORECASE)
_REPEATED_LABEL = re.compile(rf'( {_LABEL})(?:[ \t]*,?[ \t]*{_LABEL})+')
# the lists' names, which mean nothing to a reader: "Measured points (from "measuredByCode")"
_LIST_NAME = re.compile(rf'[ \t]*[(\[](?:from )?["\'`]?{_LISTS}["\'`]?[)\]]', re.IGNORECASE)


def _cited(match: re.Match[str]) -> list[str]:
    return [_PREFIX.sub('', part.strip()) for part in (match['square'] or match['round']).split(',')]


def _is_reference(match: re.Match[str], known: set[str]) -> bool:
    """Whether a bracket is the model pointing at a check, rather than part of what it is saying."""
    before = match.string[match.start() - 1:match.start()]
    if before.isalnum() and match[0].startswith(('[', '(')):
        return False  # attached to a word, as in the selector input[title]
    ids = _cited(match)
    if match['round']:  # words in round brackets are ordinary writing; only what can be nothing but ids counts
        prefixed = _PREFIX.match(match['round'])
        return all(i in known and (prefixed or '_' in i) for i in ids)
    if any(i in known or i in METRIC_EVIDENCE for i in ids):
        return True
    # an id it made up: set apart, at the end of the line
    return match[0][0].isspace() and not match.string[match.end():].strip(' .')


def label_opinions(answer: str, judged: set[str], measured: set[str]) -> str:
    """The answer with each cited check id swapped for "(AI opinion)" when a model judged that check, and removed when code
    measured it. Code blocks are left alone."""
    known = judged | measured

    def swap(match: re.Match[str]) -> str:
        if not _is_reference(match, known):
            return match[0]
        ids = [i for i in _cited(match) if i in known]
        opinions = sum(i in judged for i in ids)
        if not opinions:
            return ''
        return ' (AI opinion)' if opinions == len(ids) else ' (partly AI opinion)'

    lines, in_code = [], False
    for line in answer.split('\n'):
        if line.lstrip().startswith('```'):
            in_code = not in_code
        elif not in_code:
            if any(_is_reference(m, known) and known.intersection(_cited(m)) for m in _REFERENCE.finditer(line)):
                line = _OWN_LABEL.sub('', line)  # where a check is cited, code decides the label, not the model
            line = _REPEATED_LABEL.sub(r'\1', _REFERENCE.sub(swap, _LIST_NAME.sub('', line)))
        lines.append(line)
    return '\n'.join(lines)


def answer_question(question: str, tool_impls: dict[str, Callable[..., Any]],
                    history: list[dict[str, Any]] | None = None, open_url: str | None = None) -> str | None:
    client = _get_client()
    if client is None:
        return "The AI agent isn't configured (no OPENAI_API_KEY set)."

    messages: list[Any] = [{'role': 'system', 'content': CHAT_SYSTEM_PROMPT}]
    if open_url:
        messages.append({'role': 'system', 'content': (
            f'The user has the report for {open_url} open on screen. When the question names no site, '
            'it is about this one: look up its latest analysis and answer from that.')})
    for turn in (history or []):
        if turn.get('role') in ('user', 'assistant') and turn.get('content'):
            messages.append({'role': turn['role'], 'content': turn['content']})
    messages.append({'role': 'user', 'content': question})

    judged: set[str] = set()  # ids of the checks looked up for this answer, by who judged them
    measured: set[str] = set()
    for _ in range(MAX_TOOL_ROUNDS):
        if not _spend_allowed():
            return "The AI agent has reached its spending cap for now (OPENAI_CALLS_PER_DAY/_MONTH). Try again later."
        try:
            response = client.chat.completions.create(model=DEFAULT_MODEL, messages=messages, tools=TOOLS)
        except Exception as exc:
            _failed('a chat answer', exc)
            return 'The AI service is unavailable right now, so this question could not be answered. Please try again later.'

        message = response.choices[0].message
        if not message.tool_calls:
            answer = message.content
            return label_opinions(answer, judged, measured) if answer and (judged or measured) else answer

        messages.append(message)
        for call in message.tool_calls:
            tool_call = cast(ChatCompletionMessageFunctionToolCall, call)  # TOOLS holds function tools only
            name = tool_call.function.name
            try:
                args = json.loads(tool_call.function.arguments or '{}')
            except ValueError:
                args = {}
            impl = tool_impls.get(name)
            result = impl(**args) if impl else {'error': f'Unknown tool {name}'}
            if isinstance(result, dict):
                judged.update(check['id'] for check in result.get('aiOpinions') or [])
                measured.update(check['id'] for check in result.get('measuredByCode') or [])
            messages.append({
                'role': 'tool',
                'tool_call_id': tool_call.id,
                'content': json.dumps(result, default=str),
            })

    return "I wasn't able to finish looking that up in time — try rephrasing your question."
