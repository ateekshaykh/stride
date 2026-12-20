"""Tracked URLs: the routes that manage them, the scheduled crawl, regression detection and webhook alerts."""
import hashlib
import hmac
import json
import os
import re
import time
from urllib.parse import urlsplit

import requests
from flask import Blueprint, jsonify, request
from sqlalchemy import or_

import a11y_checks
import budgets
import chat_alerts
import competitors
import config
import limits
import page_problem
import performance_analyzer
import url_safety
from accounts import _current_user_id
from core import app, db
from geo_checks import weighted_score
from jobs import AccountDeleted, _friendly_error, _persist_analysis, executor, ignoring_deleted_rows
from models import TrackedUrl, Website, _utcnow
from performance_analyzer import SiteBlockedError

tracking = Blueprint('tracking', __name__)


# The one scored check judged by an AI model. The same page asked twice has moved by up to 15 points, enough to cross the
# pass mark, so a smaller fall than this is not news.
JUDGED = re.compile(r'^AI judgment \((?P<model>[^)]*)\): (?P<percent>\d+)% likely')
JUDGEMENT_NOISE = 20


def _direct_answer_really_fell(before, now):
    """Whether two runs of the direct-answer check can be compared, and differ by more than the model's own wobble. A run
    judged by one model and a run judged by another, or by counting words, say nothing about the page changing."""
    old, new = JUDGED.match(before or ''), JUDGED.match(now or '')
    if not old and not new:
        return True  # both counted words, which gives the same answer for the same page
    if not old or not new or old['model'] != new['model']:
        return False
    return int(old['percent']) - int(new['percent']) >= JUDGEMENT_NOISE


# What "External references" said when it counted any outside link. It counts fewer now, so a run from before says nothing
# about whether a page lost its references.
OLD_REFERENCES = re.compile(r'^\d+ external link')


def _rule_changed(before, now):
    """Whether one of two results of a check comes from the old way of counting references and the other does not."""
    return bool(OLD_REFERENCES.match(before or '')) != bool(OLD_REFERENCES.match(now or ''))


def _incomparable(check_id, before, now):
    """Whether a check that got worse between two runs says nothing about the page having changed."""
    if check_id == 'direct_answer':
        return not _direct_answer_really_fell(before, now)
    return check_id == 'citations' and _rule_changed(before, now)


def _geo_checks(website):
    return [c for c in website.checks if c.category == 'geo']


def _scored_checks_changed(previous, current):
    """Whether the two runs' GEO scores count different checks, as they do when the page was taken for another kind."""
    return {c.check_id for c in _geo_checks(previous)} != {c.check_id for c in _geo_checks(current)}


def _geo_scores_to_compare(previous, current):
    """(before, now): the two GEO scores as an alert should see them. A check that only one run was scored on is taken out
    of both, and one that got worse without the page having changed (a judgment that only wobbled, a rule that was
    changed) is put back as it was, so that neither can carry the score past the alert threshold on its own."""
    before, after = _geo_checks(previous), _geo_checks(current)
    shared = {c.check_id for c in before} & {c.check_id for c in after}
    priors = {c.check_id: c for c in before}
    put_back = {c.check_id: priors[c.check_id].status for c in after
                if c.check_id in priors and STATUS_RANK.get(c.status, 0) > STATUS_RANK.get(priors[c.check_id].status, 0)
                and _incomparable(c.check_id, priors[c.check_id].detail, c.detail)}
    changed = _scored_checks_changed(previous, current)
    if not shared or not (changed or put_back):
        return previous.geo_score, current.geo_score
    old = previous.geo_score
    if changed:
        old = weighted_score([{'id': c.check_id, 'status': c.status} for c in before if c.check_id in shared])
    new = weighted_score([{'id': c.check_id, 'status': put_back.get(c.check_id, c.status)}
                          for c in after if c.check_id in shared])
    return old, new


def _checks_by_id(checks):
    """The checks by id, the worse result where there are two: older runs saved a partly failing accessibility rule both
    as a problem and as a pass."""
    found = {}
    for check in checks:
        kept = found.get(check.check_id)
        if kept is None or STATUS_RANK.get(check.status, 0) > STATUS_RANK.get(kept.status, 0):
            found[check.check_id] = check
    return found


def _a11y_scores_to_compare(previous, current):
    """(before, now): the two accessibility scores as an alert should see them. An earlier run that counted such a rule
    as a pass too has its score worked out again, so that the recount is not taken for the page getting worse."""
    rows = [c for c in previous.checks if c.category == 'a11y']
    if len(rows) == len(_checks_by_id(rows)):
        return previous.a11y_score, current.a11y_score
    return a11y_checks.stored_score(rows), current.a11y_score


def _newly_over_budget(budget, previous, current):
    """budgets.new_breaches, without an AI-search limit that broke only because different checks were scored, or because
    the way of counting references changed, or an accessibility limit that only a recount took the score under."""
    broken = budgets.new_breaches(budget, previous, current)
    if previous is None:
        return broken
    a11y_before, _ = _a11y_scores_to_compare(previous, current)
    broken = [item for item in broken
              if not (item['key'] == 'a11y' and a11y_before is not None and a11y_before < item['limit'])]
    references = {c.check_id: c.detail for c in _geo_checks(previous) if c.check_id == 'citations'}
    recounted = any(c.check_id in references and _rule_changed(references[c.check_id], c.detail)
                    for c in _geo_checks(current))
    if _scored_checks_changed(previous, current) or recounted:
        before, now = _geo_scores_to_compare(previous, current)
        if before is not None and now is not None and now >= before:
            broken = [item for item in broken if item['key'] != 'geo']
    return broken


def _detect_regression(previous, current):
    if not previous:
        return None

    issues = []
    for label, prev_val, cur_val in (
        ('SEO score', previous.seo_score, current.seo_score),
        ('GEO score', previous.geo_score, current.geo_score),
        ('PageSpeed score', previous.pagespeed_score, current.pagespeed_score),
        ('Accessibility score', previous.a11y_score, current.a11y_score),
    ):
        if prev_val is None or cur_val is None:
            continue
        judged_before, judged_on, note = prev_val, cur_val, ''
        if label == 'GEO score':
            judged_before, judged_on = _geo_scores_to_compare(previous, current)
            if _scored_checks_changed(previous, current):  # the stored scores are not like for like
                prev_val, cur_val, note = judged_before, judged_on, ' on the checks both runs were scored on'
        elif label == 'Accessibility score':
            judged_before, judged_on = _a11y_scores_to_compare(previous, current)
            prev_val = judged_before
        if judged_on < judged_before - config.SCORE_DROP_THRESHOLD:
            issues.append(f'{label} dropped from {prev_val} to {cur_val}{note}')

    before = _checks_by_id(previous.checks)
    for check in current.checks:
        if check.category == 'content':
            continue  # advice on wording, links and alt text: shown in the report, never alerted on
        prior = before.get(check.check_id)
        if prior is None or prior.status != 'pass' or check.status not in ('warn', 'fail'):
            continue
        if _incomparable(check.check_id, prior.detail, check.detail):
            continue
        issues.append(f'{check.label} regressed from pass to {check.status}')

    return issues or None


STATUS_RANK = {'pass': 0, 'warn': 1, 'fail': 2}
MAX_REASONS = 4
WORSE_BY = 1.2  # a measurement counts as worse once it is 20% higher


def _seconds(value):
    return f'{value:.1f} s'


def _milliseconds(value):
    return f'{value:.0f} ms'


def _size(value):
    return f'{value / 1_000_000:.1f} MB' if value >= 1_000_000 else f'{value / 1000:.0f} KB'


# (label, attribute on Website, how to show it): for each, higher is worse.
PERFORMANCE_MEASURES = (
    ('Largest Contentful Paint', 'lcp', _milliseconds), ('Load time', 'load_time', _seconds),
    ('Time to first byte', 'ttfb', _seconds), ('Interaction to Next Paint', 'inp', _milliseconds),
    ('Layout shift', 'cls', lambda v: f'{v:.2f}'), ('Total weight', 'total_weight', _size),
    ('Requests', 'request_count', lambda v: f'{v:.0f}'),
)


def _worse_checks(previous, current, category):
    before = _checks_by_id(c for c in previous.checks if c.category == category)
    changes = []
    for check in current.checks:
        if check.category != category or check.check_id not in before:
            continue  # a check that is new has nothing to compare with
        prior = before[check.check_id]
        if check.check_id == 'citations' and _rule_changed(prior.detail, check.detail):
            continue
        if STATUS_RANK.get(check.status, 0) > STATUS_RANK.get(prior.status, 0):
            changes.append(f'{check.label} {prior.status} → {check.status}')
    return changes


def _worse_measures(previous, current):
    changes = []
    for label, attribute, show in PERFORMANCE_MEASURES:
        before, now = getattr(previous, attribute), getattr(current, attribute)
        if before and now is not None and now > before * WORSE_BY:
            changes.append(f'{label} {show(before)} → {show(now)}')
    return changes


def _reason(label, changes, nothing):
    if not changes:
        return f'{label}: {nothing}'
    shown = ', '.join(changes[:MAX_REASONS])
    more = len(changes) - MAX_REASONS
    return f'{label}: {shown}' + (f' and {more} more' if more > 0 else '')


def _explain_regression(previous, current):
    """Plain sentences saying what changed between two runs behind each score that dropped past the threshold:
    which checks got worse for the SEO and GEO scores, which measurements got slower or heavier for PageSpeed.
    Empty when no score dropped (a lone check regression already names itself)."""
    if not previous:
        return []
    reasons = []

    def dropped(before, now):
        return before is not None and now is not None and now < before - config.SCORE_DROP_THRESHOLD

    if dropped(previous.seo_score, current.seo_score):
        reasons.append(_reason('Why SEO fell', _worse_checks(previous, current, 'seo'), 'no check changed status'))
    if dropped(*_geo_scores_to_compare(previous, current)):
        reasons.append(_reason('Why AI search fell', _worse_checks(previous, current, 'geo'), 'no check changed status'))
    if dropped(*_a11y_scores_to_compare(previous, current)):
        reasons.append(_reason('Why accessibility fell', _worse_checks(previous, current, 'a11y'), 'no check changed status'))
    if dropped(previous.pagespeed_score, current.pagespeed_score):
        reasons.append(_reason('Why PageSpeed fell', _worse_measures(previous, current),
                               'no measurement got notably worse (Google may have scored the page differently)'))
    return reasons


def _last_real_run(run):
    """The newest earlier run of the same URL that saw the page itself, or None."""
    return (Website.query.filter(Website.url == run.url, Website.user_id == run.user_id, Website.id < run.id,
                                 Website.problem_json.is_(None)).order_by(Website.id.desc()).first())


def _crawl_issues(budget, previous, current):
    """(what to alert about, why a score fell) after a scheduled crawl."""
    gone = page_problem.is_sure(current.problem)
    if gone and _last_real_run(current) is not None:
        # The page that was there has gone. The scores are of what took its place, so they are not compared, and it is
        # said once, not at every crawl.
        if previous is not None and page_problem.is_sure(previous.problem):
            return [], []
        return [f'The page now looks like {page_problem.SHORT_NAMES[current.problem["kind"]]}, not the page being tracked'], []
    if not gone and previous is not None and page_problem.is_sure(previous.problem):
        previous = _last_real_run(current)  # back again: compare with the page, not with what stood in for it
    issues = (_detect_regression(previous, current) or []) + [
        budgets.issue_text(item) for item in _newly_over_budget(budget, previous, current)]
    return issues, _explain_regression(previous, current)


def _webhook_headers(body, now=None):
    headers = {'Content-Type': 'application/json'}
    if config.WEBHOOK_SECRET:
        timestamp = str(int(now if now is not None else time.time()))
        digest = hmac.new(config.WEBHOOK_SECRET.encode(), f'{timestamp}.'.encode() + body, hashlib.sha256).hexdigest()
        headers['X-WPA-Timestamp'] = timestamp
        headers['X-WPA-Signature'] = f'sha256={digest}'
    return headers


def _send_webhook_alert(webhook_url, tracked_url, website, issues, why=()):
    if not webhook_url:
        return
    payload = {
        'url': tracked_url,
        'issues': issues,
        'seoScore': website.seo_score,
        'geoScore': website.geo_score,
        'pagespeedScore': website.pagespeed_score,
        'a11yScore': getattr(website, 'a11y_score', None),
        'analyzedAt': _utcnow().isoformat(),
    }
    if why:
        payload['why'] = list(why)  # what changed behind each score that dropped (see _explain_regression)
    chat = chat_alerts.kind_of(webhook_url)
    if chat:  # Slack and Discord take a plain message, not our JSON, and have no use for our signature
        body = json.dumps(chat_alerts.body_for(chat, payload)).encode()
        headers = {'Content-Type': 'application/json'}
    else:
        body = json.dumps(payload).encode()
        headers = _webhook_headers(body)
    delays = (0,) + tuple(config.WEBHOOK_RETRY_DELAYS)
    for attempt, delay in enumerate(delays, start=1):
        if delay:
            time.sleep(delay)
        try:
            response = requests.post(webhook_url, data=body, headers=headers, timeout=10)
        except requests.RequestException as exc:
            failure = str(exc)
        else:
            status = response.status_code
            if status < 400:
                return
            failure = f'HTTP {status}'
            if status < 500 and status != 429:
                break  # the receiver rejected it; sending the same thing again will not help
        app.logger.warning('Webhook alert to %s failed (attempt %s of %s): %s',
                           urlsplit(webhook_url).hostname, attempt, len(delays), failure)


def _record_crawl_outcome(tracked, status, error=None):
    # last_run_at moves even on failure, so a broken URL is retried on schedule, not every cycle.
    tracked.last_run_at = _utcnow()
    tracked.last_status = status
    tracked.last_error = error
    db.session.commit()


@ignoring_deleted_rows
def _crawl_tracked_url(tracked_id):
    with app.app_context():
        tracked = db.session.get(TrackedUrl, tracked_id)
        if not tracked:
            return

        previous = (Website.query.filter_by(url=tracked.url, user_id=tracked.user_id)
                    .order_by(Website.id.desc()).first())
        try:
            result = performance_analyzer.analyze_website(tracked.url)
            website, _recommendations = _persist_analysis(tracked.url, result, user_id=tracked.user_id)
        except AccountDeleted:
            db.session.rollback()
            return
        except requests.RequestException as exc:
            db.session.rollback()
            status = 'blocked' if isinstance(exc, SiteBlockedError) else 'error'
            _record_crawl_outcome(tracked, status, _friendly_error(exc))
            return
        except Exception:
            db.session.rollback()
            app.logger.exception('Crawling %s failed', tracked.url)
            _record_crawl_outcome(tracked, 'error', 'Something went wrong while analyzing this URL.')
            return

        _record_crawl_outcome(tracked, 'ok')

        issues, why = _crawl_issues(budgets.load(tracked), previous, website)
        if issues:
            webhook_url = tracked.webhook_url or os.environ.get('ALERT_WEBHOOK_URL')
            _send_webhook_alert(webhook_url, tracked.url, website, issues, why=why)

        competitors.crawl_competitors(tracked.id)  # the sites compared with this one, on the same schedule


def _claim_crawl(tracked_id, delta, now):
    """Marks a tracked URL as being crawled now, but only if it is still due. The check and the update
    are one statement, so when several processes run the scheduler exactly one of them wins each crawl."""
    claimed = (TrackedUrl.query
               .filter(TrackedUrl.id == tracked_id,
                       or_(TrackedUrl.last_run_at.is_(None), TrackedUrl.last_run_at <= now - delta))
               .update({'last_run_at': now}, synchronize_session=False))
    db.session.commit()
    return claimed == 1


def _run_due_scheduled_crawls():
    with app.app_context():
        now = _utcnow()
        for tracked in TrackedUrl.query.all():
            delta = config.FREQUENCY_DELTAS[tracked.frequency]
            if tracked.last_run_at and now - tracked.last_run_at < delta:
                continue
            if not _claim_crawl(tracked.id, delta, now):
                continue  # another process took it
            try:
                _crawl_tracked_url(tracked.id)
            except Exception:
                # One bad URL must not stop the rest of the schedule.
                db.session.rollback()
                app.logger.exception('Scheduled crawl of %s failed', tracked.url)


@tracking.route('/tracked', methods=['GET'])
def list_tracked():
    result = []
    for tracked in TrackedUrl.query.filter_by(user_id=_current_user_id()).order_by(TrackedUrl.id.desc()).all():
        recent = (
            Website.query.filter_by(url=tracked.url, user_id=tracked.user_id)
            .order_by(Website.id.desc())
            .limit(5)
            .all()
        )
        result.append({
            'id': tracked.id,
            'url': tracked.url,
            'frequency': tracked.frequency,
            'webhookUrl': tracked.webhook_url,
            'lastRunAt': tracked.last_run_at.isoformat() if tracked.last_run_at else None,
            'lastStatus': tracked.last_status,
            'lastError': tracked.last_error,
            'budget': budgets.load(tracked),
            'budgetStatus': budgets.evaluate(budgets.load(tracked), recent[0] if recent else None),
            'scoreHistory': [
                {'seoScore': w.seo_score, 'geoScore': w.geo_score, 'pagespeedScore': w.pagespeed_score,
                 'a11yScore': w.a11y_score}
                for w in reversed(recent)
            ],
        })
    return jsonify(result)


@tracking.route('/tracked', methods=['POST'])
def add_tracked():
    data = request.get_json(silent=True) or {}
    url = (data.get('url') or '').strip()
    frequency = data.get('frequency')
    webhook_url = (data.get('webhookUrl') or '').strip() or None

    if not url or not url.startswith(('http://', 'https://')):
        return jsonify({'error': 'Please provide a valid URL starting with http:// or https://'}), 400
    url_error = url_safety.validate_public_url(url)
    if url_error:
        return jsonify({'error': url_error}), 400
    if webhook_url:
        # The server POSTs alerts to this address, so it must not be an internal one either.
        webhook_error = url_safety.validate_public_url(webhook_url)
        if webhook_error:
            return jsonify({'error': f'Webhook URL: {webhook_error}'}), 400
    if frequency not in config.FREQUENCY_DELTAS:
        return jsonify({'error': 'Frequency must be "daily" or "weekly".'}), 400
    mine = TrackedUrl.query.filter_by(user_id=_current_user_id())
    if mine.filter_by(url=url).first():
        return jsonify({'error': 'This URL is already tracked.'}), 400
    if config.MAX_TRACKED_URLS > 0 and mine.count() >= config.MAX_TRACKED_URLS:
        return jsonify({'error': f'You can track up to {config.MAX_TRACKED_URLS} URLs. Untrack one first.'}), 400
    limited = limits._rate_limited('track', config.TRACK_LIMIT_PER_HOUR, 1, 'tracked URLs added')
    if limited:
        return limited

    tracked = TrackedUrl(url=url, frequency=frequency, webhook_url=webhook_url, user_id=_current_user_id())
    db.session.add(tracked)
    db.session.commit()
    return jsonify({'id': tracked.id}), 201


def _owned_tracked(tracked_id):
    tracked = db.session.get(TrackedUrl, tracked_id)
    return tracked if tracked and tracked.user_id == _current_user_id() else None


@tracking.route('/tracked/<int:tracked_id>', methods=['DELETE'])
def delete_tracked(tracked_id):
    tracked = _owned_tracked(tracked_id)
    if not tracked:
        return jsonify({'error': 'Not found.'}), 404
    competitors.delete_for_tracked(tracked.id)
    db.session.delete(tracked)
    db.session.commit()
    return jsonify({'deleted': True})


@tracking.route('/tracked/<int:tracked_id>/run-now', methods=['POST'])
def run_tracked_now(tracked_id):
    tracked = _owned_tracked(tracked_id)
    if not tracked:
        return jsonify({'error': 'Not found.'}), 404
    blocked = limits._too_busy() or limits._rate_limited('analyze', config.ANALYZE_LIMIT_PER_HOUR, 1, 'analyses')
    if blocked:
        return blocked
    executor.submit(_crawl_tracked_url, tracked_id)
    return jsonify({'started': True}), 202
