"""Per-client rate limits, the shared OpenAI/PageSpeed/Jev spend caps, and the "too busy" check."""
from flask import jsonify, request

import agent
import config
import jev
import pagespeed_insights
from accounts import _current_user_id
from core import app
from models import Job, _utcnow, limiter


def _rate_limited(bucket, limit, cost=1, noun='requests'):
    # Limits follow the account when there is one, so sharing an office network does not share a budget.
    owner = f'user{_current_user_id()}' if _current_user_id() is not None else request.remote_addr
    retry_after = limiter.hit(f'{bucket}:{owner}', limit, 3600, cost)
    if retry_after is None:
        return None
    minutes = max(1, round(retry_after / 60))
    unit = 'minute' if minutes == 1 else 'minutes'
    response = jsonify({'error': f'Limit reached: {limit} {noun} per hour. Try again in about {minutes} {unit}.'})
    response.status_code = 429
    response.headers['Retry-After'] = str(retry_after)
    return response


def _spend_capped(bucket, per_day, per_month):
    """True once `bucket`'s daily or monthly cap (0 disables that one) has been spent for this
    call. One global budget, not per account or address: see config.OPENAI_CALLS_PER_DAY above."""
    # The count is kept in the database, and some callers are worker threads with no app context of their own
    # (PageSpeed always; Jev during a Compare), so one is opened here.
    with app.app_context():
        if per_day > 0 and limiter.hit(f'{bucket}-day', per_day, config.DAY_SECONDS) is not None:
            return True
        return per_month > 0 and limiter.hit(f'{bucket}-month', per_month, config.MONTH_SECONDS) is not None


def _openai_budget_ok():
    return not _spend_capped('openai-calls', config.OPENAI_CALLS_PER_DAY, config.OPENAI_CALLS_PER_MONTH)


def _jev_budget_ok():
    return not _spend_capped('typesafe-calls', config.TYPESAFE_CALLS_PER_DAY, config.TYPESAFE_CALLS_PER_MONTH)


def _pagespeed_budget_ok():
    return not _spend_capped('pagespeed-calls', config.PAGESPEED_CALLS_PER_DAY, config.PAGESPEED_CALLS_PER_MONTH)


# Wired in once: agent.py and pagespeed_insights.py check this before an actual OpenAI/PageSpeed
# call, but don't know about the database or this app's config, so they just call back here.
agent.spend_ok = _openai_budget_ok
pagespeed_insights.spend_ok = _pagespeed_budget_ok
jev.spend_ok = _jev_budget_ok


def _too_busy():
    if config.MAX_PENDING_JOBS <= 0:
        return None
    cutoff = _utcnow() - config.PENDING_JOB_WINDOW
    pending = Job.query.filter(Job.status.in_(('queued', 'running')), Job.created_at > cutoff).count()
    if pending < config.MAX_PENDING_JOBS:
        return None
    response = jsonify({'error': 'The analyzer is busy right now. Please try again in a few minutes.'})
    response.status_code = 503
    response.headers['Retry-After'] = '60'
    return response
