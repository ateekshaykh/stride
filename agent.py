import json
import logging
import os
import threading
from collections.abc import Callable
from typing import Any, cast

from openai import OpenAI
from openai.types.chat import ChatCompletionFunctionToolParam, ChatCompletionMessageFunctionToolCall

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
checks and an automated accessibility audit. The checks are already marked pass/warn/fail; the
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
everything passed, return an empty list."""

COMPARE_SYSTEM_PROMPT = """You are a website performance and SEO/GEO/AEO advisor. You are
given summary metrics for two or more websites that were just analyzed. Write a short
comparative summary (plain text, a few short paragraphs or a bullet list) explaining which
site is ahead on performance, SEO, and AI-search-readiness (GEO/AEO), and what the
trailing site(s) would need to fix to catch up. Only use the numbers given to you.
Some entries may be marked "unavailable" (the site could not be analyzed) or "partial" (only
some metrics could be collected). Say so plainly; never guess at missing numbers."""

CHAT_SYSTEM_PROMPT = """You are a website performance and SEO/GEO/AEO advisor with access
to this tool's analysis history through function calls. Always call a tool to look up real
stored data before answering a question about a specific site; never invent metrics or
scores. If no analysis exists yet for a URL the user asks about, say so and suggest they
analyze it first instead of guessing."""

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


def _evidence_catalogue(analysis: dict[str, Any]) -> dict[str, str]:
    """Everything a recommendation may cite: the checks that failed or warned, and the performance measurements."""
    catalogue = dict(METRIC_EVIDENCE)
    for group in ('seo', 'geo', 'a11y'):
        for check in (analysis.get(group) or {}).get('checks') or []:
            if isinstance(check, dict) and check.get('status') != 'pass' and check.get('id'):
                catalogue[str(check['id'])] = str(check.get('label') or check['id'])
    return catalogue


def normalize_recommendations(recommendations: list[Any], analysis: dict[str, Any]) -> list[Any]:
    """Checks what the model said against the data and puts the quick wins first.

    `evidence` keeps only ids the analysis really has (a made-up one is dropped) and becomes [{id, label}] so the page can
    name them. `impactLevel` and `effort` must be one of high/medium/low or they are dropped. When any recommendation
    carries both, the list is ranked by impact divided by effort, so a high-impact, low-effort fix comes before a
    high-impact, high-effort one, ties keep the model's order, and the priorities are renumbered 1, 2, 3...
    A list with none of these fields comes back as it was."""
    catalogue = _evidence_catalogue(analysis)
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
        ids = list(dict.fromkeys(ids))[:MAX_EVIDENCE]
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
        'geo': analysis['geo'],
        'accessibility': analysis.get('a11y'),  # automated axe findings; None when the audit could not run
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
                {'role': 'user', 'content': json.dumps(summaries, default=str)},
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
            return message.content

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
            messages.append({
                'role': 'tool',
                'tool_call_id': tool_call.id,
                'content': json.dumps(result, default=str),
            })

    return "I wasn't able to finish looking that up in time — try rephrasing your question."
