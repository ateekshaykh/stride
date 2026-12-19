"""Jev, TypeSafe AI's decision model (https://docs.typesafe.ai). It writes no text: it is given some data and a set of
typed questions about it, and answers each with a probability (a yes/no question) or a pick from a list. One request can
carry any number of questions, and each is answered on its own. What this app asks is in content_checks.py; without a
TYPESAFE_API_KEY, or when a call fails, ask() returns None and the caller does without."""
import base64
import logging
import os
from collections.abc import Callable
from typing import Any

import requests

logger = logging.getLogger(__name__)

URL = 'https://api.typesafe.ai/v1/systemone'
DEFAULT_MODEL = 'jev-1.16.0'  # a fixed version, not "jev-latest": the pass and warn thresholds are only good for one model
TIMEOUT_SECONDS = 10.0
IMAGE_TIMEOUT_SECONDS = 20.0
# Images are a beta that TypeSafe may change: a request carrying one opts in with this header.
IMAGES_HEADER = 'TypeSafe-Danger-Zone-Images'

# A global spend cap, set by limits.py (see TYPESAFE_CALLS_PER_DAY/_MONTH there); None means uncapped.
spend_ok: Callable[[], bool] | None = None


def is_configured() -> bool:
    return bool(os.environ.get('TYPESAFE_API_KEY'))


def model() -> str:
    return os.environ.get('JEV_MODEL') or DEFAULT_MODEL


def label() -> str:
    """The model as people read it, "Jev 1.16". Only answers carrying the same label are comparable."""
    name = model().removeprefix('jev-')
    return f'Jev {name.removesuffix(".0")}'


def is_judgment(detail: object) -> bool:
    """Whether a check's detail says a model judged it, rather than code measuring or counting something."""
    return str(detail or '').startswith('AI judgment')


def noul(instructions: str) -> dict[str, Any]:
    """A yes/no question, answered with the probability that the answer is yes."""
    return {'type': 'noul', 'instructions': instructions}


def choice(instructions: str, options: dict[str, str]) -> dict[str, Any]:
    """A pick from `options` (name to description), answered with a probability for each."""
    return {'type': 'choice', 'instructions': instructions, 'criteria': options}


def ask(state: dict[str, Any], questions: dict[str, Any], images: dict[str, bytes] | None = None) -> dict[str, Any] | None:
    """The answers by question name, or None when Jev could not be asked or did not answer. One call, however many
    questions there are. `images` are JPEGs by reference: the model sees each where its reference is written."""
    if not is_configured() or (spend_ok is not None and not spend_ok()):
        return None
    payload: dict[str, Any] = {'model': model(), 'state': state, 'questions': questions}
    headers = {'Authorization': f'Bearer {os.environ["TYPESAFE_API_KEY"]}'}
    if images:
        payload['assets'] = {ref: {'type': 'image', 'format': 'jpg', 'data_base64': base64.b64encode(data).decode()}
                             for ref, data in images.items()}
        headers[IMAGES_HEADER] = 'true'
    try:
        response = requests.post(URL, json=payload, timeout=IMAGE_TIMEOUT_SECONDS if images else TIMEOUT_SECONDS,
                                 headers=headers)
        response.raise_for_status()
        answers = response.json()['answers']
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        # Only the class and status: a message can carry parts of the request.
        logger.warning('Jev request failed: %s status=%s', type(exc).__name__,
                       getattr(getattr(exc, 'response', None), 'status_code', None))
        return None
    return answers if isinstance(answers, dict) else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if 0 <= value <= 1 else None


def probability(answers: dict[str, Any] | None, name: str) -> float | None:
    """The answer to a yes/no question, or None when there is no usable one."""
    answer = (answers or {}).get(name)
    return _number(answer.get('noul')) if isinstance(answer, dict) else None


def picked(answers: dict[str, Any] | None, name: str) -> tuple[str, float] | None:
    """The option chosen and its probability, or None when there is no usable answer."""
    answer = (answers or {}).get(name)
    if not isinstance(answer, dict):
        return None
    option, spread = answer.get('choice'), answer.get('probabilities')
    if not isinstance(option, str) or not isinstance(spread, dict):
        return None
    chance = _number(spread.get(option))
    return None if chance is None else (option, chance)
