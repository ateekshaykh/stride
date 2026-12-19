"""Competitor groups: a tracked URL with up to a few other sites tracked beside it, and where it stands against them.

A competitor is crawled right after its tracked URL, on the same schedule, and each crawl is kept as a light snapshot
(scores and check statuses), not as a full analysis: it never appears in the account's own history, search or AI answers,
and no AI recommendations are written for it, so a competitor costs a crawl but no OpenAI spend (PageSpeed, if on, is still
counted against its shared cap). The comparison is plain arithmetic on the stored numbers: the score gaps, and the checks
the competitor passes where this URL does not.
"""
import json
from urllib.parse import urlsplit

import requests
from flask import Blueprint, jsonify, request

import config
import limits
import performance_analyzer
import url_safety
from accounts import _current_user_id
from core import app, db
from jobs import _friendly_error
from models import Competitor, CompetitorSnapshot, TrackedUrl, Website, _utcnow
from performance_analyzer import SiteBlockedError

competitors = Blueprint('competitors', __name__)

STATUS_RANK = {'pass': 0, 'warn': 1, 'fail': 2}
SCORES = (('seo', 'SEO', 'seo_score'), ('geo', 'AI search', 'geo_score'), ('pagespeed', 'PageSpeed', 'pagespeed_score'))
MAX_GAP_CHECKS = 5


# ---- the numbers

def _checks_of(result):
    return [{'id': c['id'], 'label': c['label'], 'status': c['status'], 'category': category}
            for category, group in (('seo', result['seo']), ('geo', result['geo'])) for c in group['checks']]


def _snapshot_from(competitor, result):
    return CompetitorSnapshot(
        competitor_id=competitor.id, user_id=competitor.user_id,
        seo_score=result['seo']['score'], geo_score=result['geo']['score'],
        pagespeed_score=(result.get('pagespeed') or {}).get('performanceScore'),
        lcp=(result.get('coreWebVitals') or {}).get('lcp'), load_time=result.get('loadTime'),
        checks_json=json.dumps(_checks_of(result)))


def _latest_snapshot(competitor_id):
    return (CompetitorSnapshot.query.filter_by(competitor_id=competitor_id)
            .order_by(CompetitorSnapshot.id.desc()).first())


def _their_checks(snapshot):
    try:
        return {c['id']: c for c in json.loads(snapshot.checks_json or '[]')}
    except ValueError:
        return {}


def gaps_against(my_checks, their_checks):
    """The checks the competitor does better on, worst first: [{'label', 'you', 'them'}]. A check that only one side
    has is left out, since it cannot be compared."""
    gaps = []
    for check_id, mine in my_checks.items():
        theirs = their_checks.get(check_id)
        if theirs is None:
            continue
        difference = STATUS_RANK.get(mine['status'], 0) - STATUS_RANK.get(theirs['status'], 0)
        if difference > 0:
            gaps.append((difference, mine['label'], mine['status'], theirs['status']))
    gaps.sort(key=lambda g: (-g[0], g[1]))
    return [{'label': label, 'you': you, 'them': them} for _, label, you, them in gaps[:MAX_GAP_CHECKS]]


def comparison_for(tracked):
    """This tracked URL's latest numbers beside each competitor's. `you` is None until it has been analyzed once;
    a competitor's `scores` is None until it has."""
    latest = (Website.query.filter_by(url=tracked.url, user_id=tracked.user_id).order_by(Website.id.desc()).first())
    my_scores = {key: getattr(latest, attribute) for key, _, attribute in SCORES} if latest else None
    my_checks = ({c.check_id: {'label': c.label, 'status': c.status} for c in latest.checks} if latest else {})
    rivals = []
    for competitor in Competitor.query.filter_by(tracked_id=tracked.id).order_by(Competitor.id).all():
        snapshot = _latest_snapshot(competitor.id)
        scores = ({key: getattr(snapshot, attribute) for key, _, attribute in SCORES} if snapshot else None)
        rival = {
            'id': competitor.id, 'url': competitor.url, 'status': competitor.last_status, 'error': competitor.last_error,
            'lastRunAt': competitor.last_run_at.isoformat() if competitor.last_run_at else None,
            'scores': scores,
            'lead': None, 'aheadOn': [],
        }
        if scores and my_scores:
            # Positive means the competitor is ahead of you on that score.
            rival['lead'] = {key: (scores[key] - my_scores[key]
                                   if scores[key] is not None and my_scores[key] is not None else None)
                             for key, _, _ in SCORES}
            rival['aheadOn'] = gaps_against(my_checks, _their_checks(snapshot))
        rivals.append(rival)
    return {'you': my_scores, 'competitors': rivals}


def summary_lines(comparison):
    """Short sentences for the digest: who leads where, and the checks to catch up on."""
    if not comparison['you']:
        return []
    lines = []
    for rival in comparison['competitors']:
        if rival['lead'] is None:
            continue
        host = urlsplit(rival['url']).netloc or rival['url']
        ahead = [f'{label} by {rival["lead"][key]}' for key, label, _ in SCORES
                 if rival['lead'][key] is not None and rival['lead'][key] > 0]
        if not ahead:
            lines.append(f'You lead {host} on every score.')
            continue
        line = f'{host} leads on {", ".join(ahead)}.'
        if rival['aheadOn']:
            line += f' It passes where you do not: {", ".join(g["label"] for g in rival["aheadOn"][:3])}.'
        lines.append(line)
    return lines


# ---- crawling

def _crawl_competitor(competitor_id):
    """Analyzes one competitor and stores a snapshot. Failures are recorded on the competitor, never raised."""
    competitor = db.session.get(Competitor, competitor_id)
    if competitor is None:
        return
    try:
        result = performance_analyzer.analyze_website(competitor.url, judge_images=False)  # only scores are kept
        db.session.add(_snapshot_from(competitor, result))
        # read, but not the real page: the numbers are kept and the row says what they are of
        status, error = 'ok', (result.get('pageProblem') or {}).get('message')
    except requests.RequestException as exc:
        db.session.rollback()
        status, error = ('blocked' if isinstance(exc, SiteBlockedError) else 'error'), _friendly_error(exc)
    except Exception:
        db.session.rollback()
        app.logger.exception('Crawling the competitor %s failed', competitor.url)
        status, error = 'error', 'Something went wrong while analyzing this site.'
    competitor = db.session.get(Competitor, competitor_id)   # the rollback may have expired it
    if competitor is None:
        return
    competitor.last_run_at, competitor.last_status, competitor.last_error = _utcnow(), status, error
    db.session.commit()


def crawl_competitors(tracked_id):
    """Crawls every competitor of one tracked URL, one after another (each opens a browser). A failure on one never
    stops the others."""
    for competitor_id in [c.id for c in Competitor.query.filter_by(tracked_id=tracked_id).order_by(Competitor.id).all()]:
        try:
            _crawl_competitor(competitor_id)
        except Exception:
            db.session.rollback()
            app.logger.exception('Crawling competitor %s failed', competitor_id)


def delete_for_tracked(tracked_id):
    """Removes a tracked URL's competitors and their snapshots (they have no meaning without it)."""
    ids = db.session.query(Competitor.id).filter(Competitor.tracked_id == tracked_id)
    CompetitorSnapshot.query.filter(CompetitorSnapshot.competitor_id.in_(ids)).delete(synchronize_session=False)
    Competitor.query.filter(Competitor.tracked_id == tracked_id).delete(synchronize_session=False)


# ---- the routes

def _owned_tracked(tracked_id):
    tracked = db.session.get(TrackedUrl, tracked_id)
    return tracked if tracked and tracked.user_id == _current_user_id() else None


def _disabled():
    if config.MAX_COMPETITORS_PER_URL > 0:
        return None
    return jsonify({'error': 'Competitor groups are turned off on this server.'}), 404


@competitors.route('/tracked/<int:tracked_id>/competitors', methods=['GET'])
def list_competitors(tracked_id):
    tracked = _owned_tracked(tracked_id)
    if not tracked:
        return jsonify({'error': 'Not found.'}), 404
    result = comparison_for(tracked)
    result['max'] = config.MAX_COMPETITORS_PER_URL
    return jsonify(result)


@competitors.route('/tracked/<int:tracked_id>/competitors', methods=['POST'])
def add_competitor(tracked_id):
    off = _disabled()
    if off:
        return off
    tracked = _owned_tracked(tracked_id)
    if not tracked:
        return jsonify({'error': 'Not found.'}), 404
    url = ((request.get_json(silent=True) or {}).get('url') or '').strip()
    if not url.startswith(('http://', 'https://')):
        return jsonify({'error': 'Please provide a valid URL starting with http:// or https://'}), 400
    url_error = url_safety.validate_public_url(url)
    if url_error:
        return jsonify({'error': url_error}), 400
    if url == tracked.url:
        return jsonify({'error': 'That is the URL you are tracking. Add a different site to compare it with.'}), 400
    mine = Competitor.query.filter_by(tracked_id=tracked.id)
    if mine.filter_by(url=url).first():
        return jsonify({'error': 'That competitor is already added.'}), 400
    if mine.count() >= config.MAX_COMPETITORS_PER_URL:
        return jsonify({'error': f'You can compare a URL with up to {config.MAX_COMPETITORS_PER_URL} competitors. '
                                 'Remove one first.'}), 400
    limited = limits._rate_limited('competitor', config.TRACK_LIMIT_PER_HOUR, 1, 'competitors added')
    if limited:
        return limited
    competitor = Competitor(tracked_id=tracked.id, user_id=tracked.user_id, url=url)
    db.session.add(competitor)
    db.session.commit()
    return jsonify({'id': competitor.id}), 201


@competitors.route('/tracked/<int:tracked_id>/competitors/<int:competitor_id>', methods=['DELETE'])
def remove_competitor(tracked_id, competitor_id):
    tracked = _owned_tracked(tracked_id)
    competitor = db.session.get(Competitor, competitor_id)
    if not tracked or not competitor or competitor.tracked_id != tracked.id:
        return jsonify({'error': 'Not found.'}), 404
    CompetitorSnapshot.query.filter_by(competitor_id=competitor.id).delete(synchronize_session=False)
    db.session.delete(competitor)
    db.session.commit()
    return jsonify({'deleted': True})

