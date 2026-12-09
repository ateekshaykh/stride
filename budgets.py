"""Performance budgets: limits you set for a tracked URL, with an alert when a run goes past one.

A budget is a handful of limits on numbers the analyzer already measures: at most this slow, this heavy, this many
requests, or at least this good a score. It is checked after every scheduled or "Run now" crawl of the tracked URL. An
alert goes out when a limit is newly broken (the run before was within it), not on every run while it stays broken, and the
Dashboard and the digest show where each limit stands. A number the run could not measure is neither within nor over.
"""
import json

from flask import Blueprint, jsonify, request

from accounts import _current_user_id
from core import db
from models import TrackedUrl, Website

budgets = Blueprint('budgets', __name__)


def _ms(value):
    return f'{value:.0f} ms'


def _seconds(value):
    return f'{value:.1f} s'


def _kilobytes(value):
    return f'{value / 1000:.0f} KB' if value < 1_000_000 else f'{value / 1_000_000:.1f} MB'


def _plain(value):
    return f'{value:g}'


def _shown(value):
    return str(round(value))


# key: label, "max" (must stay at or under) or "min" (must stay at or over), the Website column, the unit of the limit as
# typed, the allowed range, how to show a measured value, and how many of the column's units one unit of the limit is.
METRICS = {
    'lcp': {'label': 'Largest Contentful Paint', 'kind': 'max', 'attr': 'lcp', 'unit': 'ms', 'low': 100, 'high': 60000, 'show': _ms, 'scale': 1},
    'cls': {'label': 'Cumulative Layout Shift', 'kind': 'max', 'attr': 'cls', 'unit': '', 'low': 0, 'high': 5, 'show': lambda v: f'{v:.2f}', 'scale': 1},
    'inp': {'label': 'Interaction to Next Paint', 'kind': 'max', 'attr': 'inp', 'unit': 'ms', 'low': 16, 'high': 10000, 'show': _ms, 'scale': 1},
    'loadTime': {'label': 'Load time', 'kind': 'max', 'attr': 'load_time', 'unit': 's', 'low': 0.1, 'high': 120, 'show': _seconds, 'scale': 1},
    'ttfb': {'label': 'Time to first byte', 'kind': 'max', 'attr': 'ttfb', 'unit': 's', 'low': 0.01, 'high': 30, 'show': _seconds, 'scale': 1},
    'totalWeightKb': {'label': 'Total page weight', 'kind': 'max', 'attr': 'total_weight', 'unit': 'KB', 'low': 10, 'high': 500000, 'show': _kilobytes, 'scale': 1000},
    'requests': {'label': 'Requests made', 'kind': 'max', 'attr': 'request_count', 'unit': '', 'low': 1, 'high': 2000, 'show': _shown, 'scale': 1},
    'pagespeed': {'label': 'PageSpeed score', 'kind': 'min', 'attr': 'pagespeed_score', 'unit': '', 'low': 1, 'high': 100, 'show': _shown, 'scale': 1},
    'seo': {'label': 'SEO score', 'kind': 'min', 'attr': 'seo_score', 'unit': '', 'low': 1, 'high': 100, 'show': _shown, 'scale': 1},
    'geo': {'label': 'AI search score', 'kind': 'min', 'attr': 'geo_score', 'unit': '', 'low': 1, 'high': 100, 'show': _shown, 'scale': 1},
    'a11y': {'label': 'Accessibility score', 'kind': 'min', 'attr': 'a11y_score', 'unit': '', 'low': 1, 'high': 100, 'show': _shown, 'scale': 1},
}

# Google's published thresholds for a "good" Core Web Vital: a starting point the page offers with one click.
GOOGLE_GOOD = {'lcp': 2500, 'cls': 0.1, 'inp': 200}


def catalogue():
    """What the Dashboard needs to draw the form: every limit, with its label, direction and unit."""
    return [{'key': key, 'label': m['label'], 'kind': m['kind'], 'unit': m['unit'], 'low': m['low'], 'high': m['high']}
            for key, m in METRICS.items()]


def validate(limits):
    """(clean limits, None) or (None, message). A blank or missing value means "no limit" and is left out."""
    if not isinstance(limits, dict):
        return None, 'Limits must be a set of numbers.'
    clean = {}
    for key, value in limits.items():
        if key not in METRICS:
            return None, f'Unknown limit: {key}.'
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        meta = METRICS[key]
        try:
            number = float(value) if not isinstance(value, bool) else None
        except (TypeError, ValueError):
            number = None
        if number is None or number != number or number in (float('inf'), float('-inf')):
            return None, f'{meta["label"]}: please enter a number.'
        if not meta['low'] <= number <= meta['high']:
            return None, f'{meta["label"]}: use a value from {meta["low"]:g} to {meta["high"]:g}{(" " + meta["unit"]) if meta["unit"] else ""}.'
        clean[key] = int(number) if number == int(number) else number
    return clean, None


def load(tracked):
    """The limits saved for a tracked URL, ignoring anything unreadable."""
    try:
        data = json.loads(tracked.budget_json or '{}')
    except ValueError:
        return {}
    return {k: v for k, v in data.items() if k in METRICS and isinstance(v, (int, float))} if isinstance(data, dict) else {}


def _limit_text(key, limit):
    meta = METRICS[key]
    text = f'{limit:g}{(" " + meta["unit"]) if meta["unit"] else ""}'
    return f'at most {text}' if meta['kind'] == 'max' else f'at least {text}'


def evaluate(budget, website):
    """Where each limit stands for one run: a list of {key, label, limit, limitText, actual, actualText, over}. `over`
    is True/False, or None when the run has no measurement for it (or there is no run yet)."""
    result = []
    for key, limit in budget.items():
        meta = METRICS[key]
        value = getattr(website, meta['attr'], None) if website is not None else None
        over = None
        if value is not None:
            limit_in_column_units = limit * meta['scale']
            over = value > limit_in_column_units if meta['kind'] == 'max' else value < limit_in_column_units
        result.append({'key': key, 'label': meta['label'], 'kind': meta['kind'], 'limit': limit, 'limitText': _limit_text(key, limit),
                       'actual': value, 'actualText': meta['show'](value) if value is not None else None, 'over': over})
    return result


def new_breaches(budget, previous, current):
    """Limits broken by `current` that the run before it (if any) was within."""
    before = {item['key']: item['over'] for item in evaluate(budget, previous)} if previous is not None else {}
    return [item for item in evaluate(budget, current) if item['over'] and not before.get(item['key'])]


def issue_text(item):
    """One alert line for a broken limit."""
    if item['kind'] == 'max':
        return f'Over budget: {item["label"]} is {item["actualText"]} ({item["limitText"]})'
    return f'Under budget: {item["label"]} is {item["actualText"]} ({item["limitText"]})'


def current_breaches(tracked):
    """Every limit the latest run of a tracked URL is outside of, for the digest."""
    budget = load(tracked)
    if not budget:
        return []
    latest = Website.query.filter_by(url=tracked.url, user_id=tracked.user_id).order_by(Website.id.desc()).first()
    return [item for item in evaluate(budget, latest) if item['over']]


# ---- the routes

def _owned(tracked_id):
    tracked = db.session.get(TrackedUrl, tracked_id)
    return tracked if tracked and tracked.user_id == _current_user_id() else None


@budgets.route('/budget-metrics', methods=['GET'])
def budget_metrics():
    return jsonify({'metrics': catalogue(), 'googleGood': GOOGLE_GOOD})


@budgets.route('/tracked/<int:tracked_id>/budget', methods=['PUT'])
def save_budget(tracked_id):
    tracked = _owned(tracked_id)
    if not tracked:
        return jsonify({'error': 'Not found.'}), 404
    limits, problem = validate((request.get_json(silent=True) or {}).get('limits'))
    if problem:
        return jsonify({'error': problem}), 400
    tracked.budget_json = json.dumps(limits) if limits else None
    db.session.commit()
    latest = Website.query.filter_by(url=tracked.url, user_id=tracked.user_id).order_by(Website.id.desc()).first()
    return jsonify({'budget': limits, 'status': evaluate(limits, latest)})
