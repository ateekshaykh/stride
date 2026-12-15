"""Jev, TypeSafe AI's decision model (https://docs.typesafe.ai). It writes no text: it is asked whether a statement is
true and answers with a probability from 0 to 1. Used for the GEO "Direct-answer content" check; without a
TYPESAFE_API_KEY, or when a call fails, that check falls back to counting words (geo_checks.py)."""
import logging
import os
from collections.abc import Callable

import requests

logger = logging.getLogger(__name__)

URL = 'https://api.typesafe.ai/v1/systemone'
DEFAULT_MODEL = 'jev-1.14.0'  # a fixed version, not "jev-latest": the pass and fail thresholds are only good for one model
TIMEOUT_SECONDS = 10.0
MAX_PARAGRAPH_CHARS = 1000

DIRECT_ANSWER = 'The opening paragraphs say plainly what this page is about or what it offers'

# A global spend cap, set by limits.py (see TYPESAFE_CALLS_PER_DAY/_MONTH there); None means uncapped.
spend_ok: Callable[[], bool] | None = None


def is_configured() -> bool:
    return bool(os.environ.get('TYPESAFE_API_KEY'))


def direct_answer_probability(title: str, paragraphs: list[str]) -> float | None:
    """How likely it is that the page's opening says what the page is about, or None when Jev could not be asked or did
    not give a usable answer."""
    if not is_configured() or (spend_ok is not None and not spend_ok()):
        return None
    payload = {
        'model': os.environ.get('JEV_MODEL') or DEFAULT_MODEL,
        'state': {'title': title[:MAX_PARAGRAPH_CHARS],
                  'opening_paragraphs': [text[:MAX_PARAGRAPH_CHARS] for text in paragraphs]},
        'questions': {'direct_answer': {'type': 'noul', 'instructions': DIRECT_ANSWER}},
    }
    try:
        response = requests.post(URL, json=payload, timeout=TIMEOUT_SECONDS,
                                 headers={'Authorization': f'Bearer {os.environ["TYPESAFE_API_KEY"]}'})
        response.raise_for_status()
        probability = float(response.json()['answers']['direct_answer']['noul'])
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        # Only the class and status: a message can carry parts of the request.
        logger.warning('Jev request failed: %s status=%s', type(exc).__name__,
                       getattr(getattr(exc, 'response', None), 'status_code', None))
        return None
    return probability if 0 <= probability <= 1 else None
