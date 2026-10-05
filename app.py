import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from flask_sqlalchemy import SQLAlchemy

import agent
from performance_analyzer import SiteBlockedError, analyze_website

load_dotenv()

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///analysis_results.db'
db = SQLAlchemy(app)

executor = ThreadPoolExecutor(max_workers=2)
FREQUENCY_DELTAS = {'daily': timedelta(days=1), 'weekly': timedelta(weeks=1)}
SCORE_DROP_THRESHOLD = 5


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Website(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False)
    load_time = db.Column(db.Float, nullable=False)
    ttfb = db.Column(db.Float, nullable=False)
    page_weight = db.Column(db.Integer, nullable=False)
    total_weight = db.Column(db.Integer, nullable=False)
    request_count = db.Column(db.Integer, nullable=False)
    cache_control = db.Column(db.String(255))
    content_encoding = db.Column(db.String(50))
    etag = db.Column(db.String(255))
    lcp = db.Column(db.Float)
    cls = db.Column(db.Float)
    inp = db.Column(db.Float)
    pagespeed_score = db.Column(db.Integer)
    pagespeed_field_lcp = db.Column(db.Float)
    pagespeed_field_cls = db.Column(db.Float)
    pagespeed_field_inp = db.Column(db.Float)
    seo_score = db.Column(db.Integer)
    geo_score = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, default=_utcnow)
    slow_resources = db.relationship('SlowResource', backref='website', lazy=True)
    checks = db.relationship('Check', backref='website', lazy=True)
    recommendations = db.relationship('Recommendation', backref='website', lazy=True)


class SlowResource(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False)
    load_time = db.Column(db.Float, nullable=False)
    website_id = db.Column(db.Integer, db.ForeignKey('website.id'), nullable=False)


class Check(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(10), nullable=False)
    check_id = db.Column(db.String(50), nullable=False)
    label = db.Column(db.String(100), nullable=False)
    status = db.Column(db.String(10), nullable=False)
    detail = db.Column(db.Text)
    website_id = db.Column(db.Integer, db.ForeignKey('website.id'), nullable=False)


class Recommendation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    priority = db.Column(db.Integer, nullable=False)
    issue = db.Column(db.String(255), nullable=False)
    impact = db.Column(db.Text)
    fix = db.Column(db.Text)
    website_id = db.Column(db.Integer, db.ForeignKey('website.id'), nullable=False)


class Job(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    job_type = db.Column(db.String(20), nullable=False)  # 'analyze' | 'compare'
    status = db.Column(db.String(20), nullable=False, default='queued')  # queued|running|done|error
    result_data = db.Column(db.Text)
    error = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=_utcnow)
    finished_at = db.Column(db.DateTime)


class TrackedUrl(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False, unique=True)
    frequency = db.Column(db.String(10), nullable=False)  # 'daily' | 'weekly'
    webhook_url = db.Column(db.String(500))
    last_run_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=_utcnow)


@app.route('/', methods=['GET'])
def home():
    return render_template('index.html')


def _persist_analysis(url, result):
    headers = result['headers']
    vitals = result['coreWebVitals']
    pagespeed = result['pagespeed'] or {}
    field_metrics = pagespeed.get('fieldMetrics', {})
    seo = result['seo']
    geo = result['geo']
    website = Website(
        url=url,
        load_time=result['loadTime'],
        ttfb=result['ttfb'],
        page_weight=result['pageWeight'],
        total_weight=result['totalWeight'],
        request_count=result['requestCount'],
        cache_control=headers.get('cacheControl'),
        content_encoding=headers.get('contentEncoding'),
        etag=headers.get('etag'),
        lcp=vitals.get('lcp'),
        cls=vitals.get('cls'),
        inp=vitals.get('inp'),
        pagespeed_score=pagespeed.get('performanceScore'),
        pagespeed_field_lcp=field_metrics.get('lcp'),
        pagespeed_field_cls=field_metrics.get('cls'),
        pagespeed_field_inp=field_metrics.get('inp'),
        seo_score=seo['score'],
        geo_score=geo['score'],
    )
    db.session.add(website)
    for resource in result['slowResources']:
        db.session.add(SlowResource(url=resource['url'], load_time=resource['loadTime'], website=website))
    for category, group in (('seo', seo), ('geo', geo)):
        for check in group['checks']:
            db.session.add(Check(
                category=category,
                check_id=check['id'],
                label=check['label'],
                status=check['status'],
                detail=check['detail'],
                website=website,
            ))

    recommendations = agent.generate_recommendations(url, result) or []
    for rec in recommendations:
        db.session.add(Recommendation(
            priority=rec.get('priority', 0),
            issue=str(rec.get('issue', ''))[:255],
            impact=rec.get('impact'),
            fix=rec.get('fix'),
            website=website,
        ))

    db.session.commit()
    return website, recommendations


def _run_analyze_job(job_id, url):
    with app.app_context():
        job = db.session.get(Job, job_id)
        job.status = 'running'
        db.session.commit()
        try:
            result = analyze_website(url, allow_partial=True)
            # Partial results (site blocked our scanner) are shown but not stored: they
            # are not comparable to full runs and would trip score-drop alerts.
            if not result.get('partial'):
                _website, recommendations = _persist_analysis(url, result)
                result['recommendations'] = recommendations
            job.result_data = json.dumps(result, default=str)
            job.status = 'done'
        except Exception as exc:
            job.status = 'error'
            job.error = str(exc)
        job.finished_at = _utcnow()
        db.session.commit()


def _run_compare_job(job_id, urls):
    with app.app_context():
        job = db.session.get(Job, job_id)
        job.status = 'running'
        db.session.commit()
        try:
            results = []
            for url in urls:
                try:
                    result = analyze_website(url)
                except SiteBlockedError as exc:
                    # Say which site, since the comparison stops at the first one.
                    raise RuntimeError(f'{url}: {exc}') from exc
                _website, recommendations = _persist_analysis(url, result)
                result['recommendations'] = recommendations
                results.append({'url': url, 'result': result})

            summary = agent.compare_websites([
                {
                    'url': r['url'],
                    'seoScore': r['result']['seo']['score'],
                    'geoScore': r['result']['geo']['score'],
                    'pagespeedScore': (r['result']['pagespeed'] or {}).get('performanceScore'),
                    'loadTime': r['result']['loadTime'],
                    'ttfb': r['result']['ttfb'],
                }
                for r in results
            ])
            job.result_data = json.dumps({'results': results, 'summary': summary}, default=str)
            job.status = 'done'
        except Exception as exc:
            job.status = 'error'
            job.error = str(exc)
        job.finished_at = _utcnow()
        db.session.commit()


@app.route('/analyze', methods=['POST'])
def analyze():
    url = request.get_json(silent=True) and request.get_json().get('param_name')
    if not url or not url.startswith(('http://', 'https://')):
        return jsonify({'error': 'Please provide a valid URL starting with http:// or https://'}), 400

    job = Job(job_type='analyze', status='queued')
    db.session.add(job)
    db.session.commit()
    executor.submit(_run_analyze_job, job.id, url)
    return jsonify({'jobId': job.id, 'status': job.status}), 202


@app.route('/compare', methods=['POST'])
def compare():
    urls = (request.get_json(silent=True) or {}).get('urls', [])
    urls = [u.strip() for u in urls if isinstance(u, str) and u.strip()]
    if not 2 <= len(urls) <= 4:
        return jsonify({'error': 'Provide between 2 and 4 URLs to compare.'}), 400
    if not all(u.startswith(('http://', 'https://')) for u in urls):
        return jsonify({'error': 'Every URL must start with http:// or https://'}), 400

    job = Job(job_type='compare', status='queued')
    db.session.add(job)
    db.session.commit()
    executor.submit(_run_compare_job, job.id, urls)
    return jsonify({'jobId': job.id, 'status': job.status}), 202


@app.route('/jobs/<int:job_id>', methods=['GET'])
def get_job(job_id):
    job = db.session.get(Job, job_id)
    if not job:
        return jsonify({'error': 'Job not found.'}), 404

    response = {'jobId': job.id, 'status': job.status}
    if job.status == 'done':
        response['result'] = json.loads(job.result_data)
    elif job.status == 'error':
        response['error'] = job.error
    return jsonify(response)


def _get_latest_analysis(url):
    website = Website.query.filter_by(url=url).order_by(Website.id.desc()).first()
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
        'checks': [
            {'category': c.category, 'id': c.check_id, 'label': c.label, 'status': c.status, 'detail': c.detail}
            for c in website.checks
        ],
        'recommendations': [
            {'priority': r.priority, 'issue': r.issue, 'impact': r.impact, 'fix': r.fix}
            for r in website.recommendations
        ],
    }


def _list_recent_analyses(limit=10):
    limit = max(1, min(int(limit or 10), 25))
    rows = Website.query.order_by(Website.id.desc()).limit(limit).all()
    return [
        {'url': w.url, 'seoScore': w.seo_score, 'geoScore': w.geo_score, 'pagespeedScore': w.pagespeed_score}
        for w in rows
    ]


@app.route('/ask', methods=['POST'])
def ask():
    data = request.get_json(silent=True) or {}
    question = (data.get('question') or '').strip()
    if not question:
        return jsonify({'error': 'Please provide a question.'}), 400

    raw_history = data.get('history') or []
    history = [
        {'role': turn.get('role'), 'content': turn.get('content')}
        for turn in raw_history
        if isinstance(turn, dict) and turn.get('role') in ('user', 'assistant')
        and isinstance(turn.get('content'), str)
    ][-20:]

    answer = agent.answer_question(question, {
        'get_latest_analysis': _get_latest_analysis,
        'list_recent_analyses': _list_recent_analyses,
    }, history=history)
    return jsonify({'answer': answer})


@app.route('/history', methods=['GET'])
def history():
    url = (request.args.get('url') or '').strip()
    if not url:
        return jsonify({'error': 'Provide a url query parameter.'}), 400

    rows = Website.query.filter_by(url=url).order_by(Website.id.asc()).all()
    return jsonify([
        {
            'id': w.id,
            'analyzedAt': w.created_at.isoformat() if w.created_at else None,
            'loadTime': w.load_time,
            'seoScore': w.seo_score,
            'geoScore': w.geo_score,
            'pagespeedScore': w.pagespeed_score,
        }
        for w in rows
    ])


def _detect_regression(previous, current):
    if not previous:
        return None

    issues = []
    for label, prev_val, cur_val in (
        ('SEO score', previous.seo_score, current.seo_score),
        ('GEO score', previous.geo_score, current.geo_score),
        ('PageSpeed score', previous.pagespeed_score, current.pagespeed_score),
    ):
        if prev_val is not None and cur_val is not None and cur_val < prev_val - SCORE_DROP_THRESHOLD:
            issues.append(f'{label} dropped from {prev_val} to {cur_val}')

    previous_status_by_check = {c.check_id: c.status for c in previous.checks}
    for check in current.checks:
        prev_status = previous_status_by_check.get(check.check_id)
        if prev_status == 'pass' and check.status in ('warn', 'fail'):
            issues.append(f'{check.label} regressed from pass to {check.status}')

    return issues or None


def _send_webhook_alert(webhook_url, tracked_url, website, issues):
    if not webhook_url:
        return
    payload = {
        'url': tracked_url,
        'issues': issues,
        'seoScore': website.seo_score,
        'geoScore': website.geo_score,
        'pagespeedScore': website.pagespeed_score,
        'analyzedAt': _utcnow().isoformat(),
    }
    try:
        requests.post(webhook_url, json=payload, timeout=10)
    except requests.RequestException:
        pass


def _crawl_tracked_url(tracked_id):
    with app.app_context():
        tracked = db.session.get(TrackedUrl, tracked_id)
        if not tracked:
            return

        previous = Website.query.filter_by(url=tracked.url).order_by(Website.id.desc()).first()
        try:
            result = analyze_website(tracked.url)
        except requests.RequestException:
            tracked.last_run_at = _utcnow()
            db.session.commit()
            return

        website, _recommendations = _persist_analysis(tracked.url, result)
        tracked.last_run_at = _utcnow()
        db.session.commit()

        issues = _detect_regression(previous, website)
        if issues:
            webhook_url = tracked.webhook_url or os.environ.get('ALERT_WEBHOOK_URL')
            _send_webhook_alert(webhook_url, tracked.url, website, issues)


def _run_due_scheduled_crawls():
    with app.app_context():
        now = _utcnow()
        for tracked in TrackedUrl.query.all():
            delta = FREQUENCY_DELTAS[tracked.frequency]
            if tracked.last_run_at and now - tracked.last_run_at < delta:
                continue
            _crawl_tracked_url(tracked.id)


@app.route('/tracked', methods=['GET'])
def list_tracked():
    result = []
    for tracked in TrackedUrl.query.order_by(TrackedUrl.id.desc()).all():
        recent = (
            Website.query.filter_by(url=tracked.url)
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
            'scoreHistory': [
                {'seoScore': w.seo_score, 'geoScore': w.geo_score, 'pagespeedScore': w.pagespeed_score}
                for w in reversed(recent)
            ],
        })
    return jsonify(result)


@app.route('/tracked', methods=['POST'])
def add_tracked():
    data = request.get_json(silent=True) or {}
    url = (data.get('url') or '').strip()
    frequency = data.get('frequency')
    webhook_url = (data.get('webhookUrl') or '').strip() or None

    if not url or not url.startswith(('http://', 'https://')):
        return jsonify({'error': 'Please provide a valid URL starting with http:// or https://'}), 400
    if frequency not in FREQUENCY_DELTAS:
        return jsonify({'error': 'Frequency must be "daily" or "weekly".'}), 400
    if TrackedUrl.query.filter_by(url=url).first():
        return jsonify({'error': 'This URL is already tracked.'}), 400

    tracked = TrackedUrl(url=url, frequency=frequency, webhook_url=webhook_url)
    db.session.add(tracked)
    db.session.commit()
    return jsonify({'id': tracked.id}), 201


@app.route('/tracked/<int:tracked_id>', methods=['DELETE'])
def delete_tracked(tracked_id):
    tracked = db.session.get(TrackedUrl, tracked_id)
    if not tracked:
        return jsonify({'error': 'Not found.'}), 404
    db.session.delete(tracked)
    db.session.commit()
    return jsonify({'deleted': True})


@app.route('/tracked/<int:tracked_id>/run-now', methods=['POST'])
def run_tracked_now(tracked_id):
    tracked = db.session.get(TrackedUrl, tracked_id)
    if not tracked:
        return jsonify({'error': 'Not found.'}), 404
    executor.submit(_crawl_tracked_url, tracked_id)
    return jsonify({'started': True}), 202


if __name__ == '__main__':
    with app.app_context():
        db.create_all()

    # Avoid starting the scheduler twice under Flask's debug reloader, which
    # runs this file in both a watcher process and a child process.
    if not app.debug or os.environ.get('WERKZEUG_RUN_MAIN') == 'true':
        scheduler = BackgroundScheduler()
        scheduler.add_job(_run_due_scheduled_crawls, 'interval', minutes=60)
        scheduler.start()

    app.run(debug=True, port=int(os.environ.get("PORT", 8000)))
