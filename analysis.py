"""Starting analyses and comparisons, reading their jobs and reports, Ask AI and score history."""
import json

from flask import Blueprint, Response, jsonify, request
from sqlalchemy import func

import agent
import budgets
import config
import jev
import limits
import url_safety
from accounts import _current_user_id
from core import db
from jobs import (
    _expect_job,
    _job_payload,
    _job_ref,
    _new_job,
    _recent_analysis,
    _run_analyze_job,
    _run_compare_job,
    executor,
)
from models import Check, Job, TrackedUrl, Website

analysis = Blueprint('analysis', __name__)


@analysis.route('/analyze', methods=['POST'])
def analyze():
    data = request.get_json(silent=True)
    url = data.get('param_name') if isinstance(data, dict) else None
    if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
        return jsonify({'error': 'Please provide a valid URL starting with http:// or https://'}), 400
    url_error = url_safety.validate_public_url(url)
    if url_error:
        return jsonify({'error': url_error}), 400
    if not data.get('refresh'):
        cached = _recent_analysis(url)
        if cached:  # no work is done, so it doesn't count against the rate limit
            return jsonify({**_job_ref(cached), 'cached': True}), 200
    blocked = limits._too_busy() or limits._rate_limited('analyze', config.ANALYZE_LIMIT_PER_HOUR, 1, 'analyses')
    if blocked:
        return blocked

    job = _new_job('analyze', url)
    _expect_job(job.id)
    executor.submit(_run_analyze_job, job.id, url)
    return jsonify(_job_ref(job)), 202


@analysis.route('/compare', methods=['POST'])
def compare():
    data = request.get_json(silent=True)
    urls = data.get('urls', []) if isinstance(data, dict) else []
    urls = [u.strip() for u in urls if isinstance(u, str) and u.strip()] if isinstance(urls, list) else []
    if not 2 <= len(urls) <= 4:
        return jsonify({'error': 'Provide between 2 and 4 URLs to compare.'}), 400
    if not all(u.startswith(('http://', 'https://')) for u in urls):
        return jsonify({'error': 'Every URL must start with http:// or https://'}), 400
    for u in urls:
        url_error = url_safety.validate_public_url(u)
        if url_error:
            return jsonify({'error': f'{u}: {url_error}'}), 400
    blocked = limits._too_busy() or limits._rate_limited('analyze', config.ANALYZE_LIMIT_PER_HOUR, len(urls), 'analyses')
    if blocked:
        return blocked

    job = _new_job('compare')
    _expect_job(job.id)
    executor.submit(_run_compare_job, job.id, urls)
    return jsonify(_job_ref(job)), 202


@analysis.route('/jobs/<int:job_id>', methods=['GET'])
def get_job(job_id):
    job = db.session.get(Job, job_id)
    if not job or job.user_id != _current_user_id():  # someone else's job looks the same as none
        return jsonify({'error': 'Job not found.'}), 404
    return jsonify(_job_payload(job))


@analysis.route('/reports/<public_id>', methods=['GET'])
def get_report(public_id):
    job = Job.query.filter_by(public_id=public_id).first()
    if not job:
        return jsonify({'error': 'Report not found. Reports are kept for a limited time.'}), 404
    payload = _job_payload(job)
    if request.args.get('download') == '1':
        name = f'report-{job.job_type}-{job.public_id}.json'
        return Response(json.dumps(payload, indent=2), mimetype='application/json',
                        headers={'Content-Disposition': f'attachment; filename="{name}"'})
    return jsonify(payload)


def _as_opinion(check):
    """A model-judged check without its percentage, which the assistant sometimes read back the wrong way round."""
    passed = check.status == 'pass'
    return {'id': check.check_id, 'label': check.label, 'opinion': 'looks fine' if passed else 'may be a problem',
            'advice': '' if passed else check.detail.partition('. ')[2]}


def _get_latest_analysis(url):
    website = (Website.query.filter_by(url=url, user_id=_current_user_id())
               .order_by(Website.id.desc()).first())
    if not website:
        return {'found': False, 'message': f'No stored analysis for {url}.'}

    return {
        'found': True,
        'url': website.url,
        'loadTime': website.load_time,
        'ttfb': website.ttfb,
        'lcp': website.lcp,
        'cls': website.cls,
        'inp': website.inp,
        'pagespeedScore': website.pagespeed_score,
        'seoScore': website.seo_score,
        'geoScore': website.geo_score,
        'a11yScore': website.a11y_score,
        # Two lists, not one with a field to say which is which: from one list the assistant took a model's opinion for a
        # measurement and the other way round.
        'measuredByCode': [
            {'id': c.check_id, 'category': c.category, 'label': c.label, 'status': c.status, 'detail': c.detail}
            for c in website.checks if not jev.is_judgment(c.detail)
        ],
        'aiOpinions': [_as_opinion(c) for c in website.checks if jev.is_judgment(c.detail)],
        'recommendations': [
            {'priority': r.priority, 'issue': r.issue, 'impact': r.impact, 'fix': r.fix}
            for r in website.recommendations
        ],
        **({'pageProblem': website.problem['message']} if website.problem else {}),
    }


def _list_recent_analyses(limit=10):
    limit = max(1, min(int(limit or 10), 25))
    rows = Website.query.filter_by(user_id=_current_user_id()).order_by(Website.id.desc()).limit(limit).all()
    return [
        {'url': w.url, 'seoScore': w.seo_score, 'geoScore': w.geo_score, 'pagespeedScore': w.pagespeed_score,
         **({'pageProblem': w.problem['message']} if w.problem else {})}
        for w in rows
    ]


@analysis.route('/ask', methods=['POST'])
def ask():
    data = request.get_json(silent=True) or {}
    question = data.get('question', '').strip() if isinstance(data.get('question'), str) else ''
    if not question:
        return jsonify({'error': 'Please provide a question.'}), 400
    if len(question) > config.MAX_QUESTION_LENGTH:
        return jsonify({'error': f'Questions are limited to {config.MAX_QUESTION_LENGTH} characters.'}), 400
    limited = limits._rate_limited('ask', config.ASK_LIMIT_PER_HOUR, 1, 'questions')
    if limited:
        return limited

    raw_history = data.get('history') or []
    history = [
        {'role': turn.get('role'), 'content': turn.get('content')[:config.MAX_HISTORY_TURN_LENGTH]}
        for turn in raw_history
        if isinstance(turn, dict) and turn.get('role') in ('user', 'assistant')
        and isinstance(turn.get('content'), str)
    ][-20:]

    # The page the user has open, so "what should I fix first?" needs no URL. Only a plain http(s) address is passed on.
    report_url = data.get('reportUrl')
    open_url = report_url.strip() if isinstance(report_url, str) and len(report_url) <= 2048 else ''
    if not open_url.startswith(('http://', 'https://')) or any(c.isspace() or ord(c) < 32 for c in open_url):
        open_url = ''

    answer = agent.answer_question(question, {
        'get_latest_analysis': _get_latest_analysis,
        'list_recent_analyses': _list_recent_analyses,
    }, history=history, open_url=open_url or None)
    return jsonify({'answer': answer})


@analysis.route('/history', methods=['GET'])
def history():
    url = (request.args.get('url') or '').strip()
    if not url:
        return jsonify({'error': 'Provide a url query parameter.'}), 400

    try:
        limit = int(request.args.get('limit', config.HISTORY_DEFAULT_LIMIT))
    except ValueError:
        limit = config.HISTORY_DEFAULT_LIMIT
    limit = max(1, min(limit, config.HISTORY_MAX_LIMIT))
    # The newest `limit` runs, shown oldest first so the chart reads left to right.
    rows = (Website.query.filter_by(url=url, user_id=_current_user_id())
            .order_by(Website.id.desc()).limit(limit).all()[::-1])
    # A run links to its full report only while that report still exists (jobs are pruned sooner).
    wanted = {w.report_id for w in rows if w.report_id}
    live = {pid for (pid,) in db.session.query(Job.public_id).filter(Job.public_id.in_(wanted))} if wanted else set()
    return jsonify([
        {
            'id': w.id,
            'reportId': w.report_id if w.report_id in live else None,
            'analyzedAt': w.created_at.isoformat() if w.created_at else None,
            'loadTime': w.load_time,
            'seoScore': w.seo_score,
            'geoScore': w.geo_score,
            'pagespeedScore': w.pagespeed_score,
            'a11yScore': w.a11y_score,
            'lcp': w.lcp,
            'cls': w.cls,
            'inp': w.inp,
            'ttfb': w.ttfb,
            'totalWeight': w.total_weight,
            'requestCount': w.request_count,
            **({'problem': w.problem['kind']} if w.problem else {}),
        }
        for w in rows
    ])


@analysis.route('/network', methods=['GET'])
def network():
    """What the browser downloaded on the newest run of a URL that recorded it, for the Dashboard's waterfall."""
    url = (request.args.get('url') or '').strip()
    if not url:
        return jsonify({'error': 'Provide a url query parameter.'}), 400
    website = (Website.query.filter(Website.user_id == _current_user_id(), Website.url == url,
                                    Website.network_json.isnot(None))
               .order_by(Website.id.desc()).first())
    if website is None:
        return jsonify(None)
    return jsonify({**json.loads(website.network_json),
                    'analyzedAt': website.created_at.isoformat() if website.created_at else None})


OVERVIEW_MAX_SITES = 100


def _overview_run(website):
    return {'seoScore': website.seo_score, 'geoScore': website.geo_score, 'pagespeedScore': website.pagespeed_score,
            'a11yScore': website.a11y_score, 'lcp': website.lcp}


@analysis.route('/overview', methods=['GET'])
def overview():
    """One line per URL this account has analyzed, the most recently analyzed first: the latest run, the one before
    it (so the page can show what moved), and how many checks the latest run fails."""
    mine = _current_user_id()
    groups = (db.session.query(Website.url, func.count(Website.id), func.max(Website.id))
              .filter(Website.user_id == mine).group_by(Website.url)
              .order_by(func.max(Website.id).desc()).limit(OVERVIEW_MAX_SITES).all())
    latest_ids = [latest_id for _url, _runs, latest_id in groups]
    latest = {w.id: w for w in Website.query.filter(Website.id.in_(latest_ids))}
    failing = dict(db.session.query(Check.website_id, func.count(Check.id))
                   .filter(Check.website_id.in_(latest_ids), Check.status == 'fail').group_by(Check.website_id).all())
    tracked = {t.url: t for t in TrackedUrl.query.filter_by(user_id=mine)}
    live = {pid for (pid,) in db.session.query(Job.public_id)
            .filter(Job.public_id.in_([w.report_id for w in latest.values() if w.report_id]))}

    sites = []
    for url, runs, latest_id in groups:
        website = latest[latest_id]
        previous = (Website.query.filter(Website.user_id == mine, Website.url == url, Website.id < latest_id)
                    .order_by(Website.id.desc()).first())
        sites.append({
            'url': url,
            'runs': runs,
            'analyzedAt': website.created_at.isoformat() if website.created_at else None,
            'reportId': website.report_id if website.report_id in live else None,
            'failingChecks': failing.get(latest_id, 0),
            'tracked': url in tracked,
            'budget': budgets.load(tracked[url]) if url in tracked else {},
            'latest': _overview_run(website),
            'previous': _overview_run(previous) if previous else None,
            **({'problem': website.problem['kind']} if website.problem else {}),
        })
    return jsonify(sites)
