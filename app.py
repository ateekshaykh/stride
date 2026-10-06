import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request
from werkzeug.exceptions import HTTPException
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event, inspect as sa_inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix

import agent
import url_safety
from performance_analyzer import SiteBlockedError, analyze_website
from rate_limit import RateLimiter

load_dotenv()

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///analysis_results.db')
db = SQLAlchemy(app)


@event.listens_for(Engine, 'connect')
def _configure_sqlite(dbapi_connection, _record):
    """Two job workers, the scheduler and request threads all write. WAL lets readers proceed
    during a write, and the busy timeout makes a competing writer wait instead of failing
    with "database is locked"."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA busy_timeout=15000')
        cursor.close()



def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# Abuse limits, per client IP. Set any of these to 0 in .env to turn that limit off.
ANALYZE_LIMIT_PER_HOUR = _env_int('ANALYZE_LIMIT_PER_HOUR', 20)  # a compare of N sites counts as N
ASK_LIMIT_PER_HOUR = _env_int('ASK_LIMIT_PER_HOUR', 60)
TRACK_LIMIT_PER_HOUR = _env_int('TRACK_LIMIT_PER_HOUR', 20)
MAX_PENDING_JOBS = _env_int('MAX_PENDING_JOBS', 10)
MAX_TRACKED_URLS = _env_int('MAX_TRACKED_URLS', 25)
PENDING_JOB_WINDOW = timedelta(minutes=15)  # older "running" jobs are leftovers from a restart
JOB_RETENTION_DAYS = _env_int('JOB_RETENTION_DAYS', 7)            # finished jobs hold full result JSON
WEBSITE_RETENTION_DAYS = _env_int('WEBSITE_RETENTION_DAYS', 180)   # analysis history rows; 0 keeps forever
ANALYSIS_CACHE_MINUTES = _env_int('ANALYSIS_CACHE_MINUTES', 10)  # reuse a finished analysis of the same URL; 0 turns it off
HISTORY_DEFAULT_LIMIT = 200
HISTORY_MAX_LIMIT = 1000
WEBHOOK_SECRET = os.environ.get('ALERT_WEBHOOK_SECRET', '')  # signs alert bodies when set
WEBHOOK_RETRY_DELAYS = (2, 10)  # seconds to wait before each retry of a failed alert
MAX_QUESTION_LENGTH = 2000
MAX_HISTORY_TURN_LENGTH = 4000

# Behind a reverse proxy every request arrives from the proxy's address; say how many
# proxies to trust so limits apply to the real client rather than to everyone at once.
if _env_int('TRUSTED_PROXY_COUNT', 0) > 0:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=_env_int('TRUSTED_PROXY_COUNT', 0))

# DNS rebinding: a malicious page can point its own domain at 127.0.0.1 and then talk to a
# local copy of this app from the visitor's browser. The browser still sends the page's
# domain as the Host header, so refusing unknown Host values shuts that route. Behind a
# proxy or on another machine, list the names the app is served under in ALLOWED_HOSTS.
ALLOWED_HOSTS = {'localhost', '127.0.0.1', '::1'} | {
    h.strip().lower() for h in os.environ.get('ALLOWED_HOSTS', '').split(',') if h.strip()
}

limiter = RateLimiter()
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
    report_id = db.Column(db.String(24))  # the Job report this run came from (that report is pruned sooner)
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
    public_id = db.Column(db.String(24), index=True)  # unguessable id used in shareable report links
    url = db.Column(db.String(500))  # the analyzed URL (analyze jobs), used for result reuse
    status = db.Column(db.String(20), nullable=False, default='queued')  # queued|running|done|error
    result_data = db.Column(db.Text)
    error = db.Column(db.Text)
    stage = db.Column(db.String(200))  # what a running job is doing right now
    created_at = db.Column(db.DateTime, default=_utcnow)
    finished_at = db.Column(db.DateTime)


class TrackedUrl(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False, unique=True)
    frequency = db.Column(db.String(10), nullable=False)  # 'daily' | 'weekly'
    webhook_url = db.Column(db.String(500))
    last_run_at = db.Column(db.DateTime)
    last_status = db.Column(db.String(20))  # 'ok' | 'blocked' | 'error' (None before the first run)
    last_error = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=_utcnow)


# Columns added after the first release. create_all() creates missing tables but never alters
# existing ones, so databases made by an older version get these added at startup.
ADDED_COLUMNS = {
    'website': [('report_id', 'VARCHAR(24)')],
    'job': [('stage', 'VARCHAR(200)'), ('public_id', 'VARCHAR(24)'), ('url', 'VARCHAR(500)')],
    'tracked_url': [('last_status', 'VARCHAR(20)'), ('last_error', 'TEXT')],
}


def _add_missing_columns(engine):
    inspector = sa_inspect(engine)
    for table, columns in ADDED_COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = {c['name'] for c in inspector.get_columns(table)}
        for name, column_type in columns:
            if name in existing:
                continue
            try:
                with engine.begin() as connection:
                    connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {column_type}'))
            except OperationalError as exc:
                # Two processes can start together (the debug reloader restarts quickly when
                # several files change) and both see the column as missing; the loser of that
                # race has nothing left to do. Any other database error is real.
                if 'duplicate column' not in str(exc).lower():
                    raise


def _prune_old_data(now=None):
    """Deletes finished jobs and very old analysis history so the database cannot grow forever.
    Returns how many rows of each kind were removed. A retention of 0 days keeps that data."""
    now = now or _utcnow()
    removed = {'jobs': 0, 'analyses': 0}
    if JOB_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=JOB_RETENTION_DAYS)
        removed['jobs'] = Job.query.filter(Job.created_at < cutoff).delete(synchronize_session=False)
    if WEBSITE_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=WEBSITE_RETENTION_DAYS)
        old_ids = db.session.query(Website.id).filter(Website.created_at < cutoff)
        for child in (SlowResource, Check, Recommendation):
            child.query.filter(child.website_id.in_(old_ids)).delete(synchronize_session=False)
        removed['analyses'] = Website.query.filter(Website.created_at < cutoff).delete(synchronize_session=False)
    db.session.commit()
    return removed


def _run_prune():
    with app.app_context():
        try:
            _prune_old_data()
        except Exception:
            db.session.rollback()
            app.logger.exception('Pruning old data failed')


def _friendly_error(exc):
    """A sentence a user can act on, instead of a raw requests/urllib3 exception string."""
    if isinstance(exc, SiteBlockedError):
        return str(exc)
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f'The site returned HTTP {exc.response.status_code}.'
    if isinstance(exc, requests.Timeout):
        return 'The site did not respond in time.'
    if isinstance(exc, requests.ConnectionError):
        return 'Could not connect to the site.'
    return 'The site could not be fetched.'


def _job_progress(job, prefix=''):
    """Returns a callback that records what a running job is doing, for the UI to show."""
    def report(stage):
        job.stage = (prefix + stage)[:200]
        db.session.commit()
    return report


def _rate_limited(bucket, limit, cost=1, noun='requests'):
    retry_after = limiter.hit(f'{bucket}:{request.remote_addr}', limit, 3600, cost)
    if retry_after is None:
        return None
    minutes = max(1, round(retry_after / 60))
    unit = 'minute' if minutes == 1 else 'minutes'
    response = jsonify({'error': f'Limit reached: {limit} {noun} per hour. Try again in about {minutes} {unit}.'})
    response.status_code = 429
    response.headers['Retry-After'] = str(retry_after)
    return response


def _too_busy():
    if MAX_PENDING_JOBS <= 0:
        return None
    cutoff = _utcnow() - PENDING_JOB_WINDOW
    pending = Job.query.filter(Job.status.in_(('queued', 'running')), Job.created_at > cutoff).count()
    if pending < MAX_PENDING_JOBS:
        return None
    response = jsonify({'error': 'The analyzer is busy right now. Please try again in a few minutes.'})
    response.status_code = 503
    response.headers['Retry-After'] = '60'
    return response


@app.before_request
def _reject_unexpected_host():
    try:
        hostname = urlsplit('//' + request.host).hostname
    except ValueError:
        hostname = None
    if hostname not in ALLOWED_HOSTS:
        return jsonify({'error': 'Unrecognized Host header. If this app is served under another '
                                 'name, add it to ALLOWED_HOSTS.'}), 400


@app.errorhandler(HTTPException)
def _http_error(error):
    # The page talks to this server with fetch() and parses JSON, so even a 404 or 405
    # should be JSON rather than Flask's HTML error page.
    return jsonify({'error': error.description or error.name}), error.code


@app.errorhandler(Exception)
def _unexpected_error(error):
    if app.debug:
        raise error  # keep the interactive debugger for local development
    app.logger.exception('Unhandled error on %s %s', request.method, request.path)
    return jsonify({'error': 'Something went wrong on the server. Please try again.'}), 500


@app.route('/', methods=['GET'])
def home():
    return render_template('index.html')


def _persist_analysis(url, result, progress=None, report_id=None):
    headers = result['headers']
    vitals = result['coreWebVitals']
    pagespeed = result['pagespeed'] or {}
    field_metrics = pagespeed.get('fieldMetrics', {})
    seo = result['seo']
    geo = result['geo']
    website = Website(
        url=url,
        report_id=report_id,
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

    if progress:
        progress('Writing recommendations')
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
        progress = _job_progress(job)
        try:
            result = analyze_website(url, allow_partial=True, progress=progress)
            result['url'] = url
            result['analyzedAt'] = _utcnow().isoformat()
            # Partial results (site blocked our scanner) are shown but not stored: they
            # are not comparable to full runs and would trip score-drop alerts.
            if not result.get('partial'):
                _website, recommendations = _persist_analysis(url, result, progress, report_id=job.public_id)
                result['recommendations'] = recommendations
            job.result_data = json.dumps(result, default=str)
            job.status = 'done'
        except requests.RequestException as exc:
            db.session.rollback()
            job.status = 'error'
            job.error = _friendly_error(exc)
        except Exception as exc:
            app.logger.exception('Analyze job %s for %s failed', job_id, url)
            db.session.rollback()
            job.status = 'error'
            job.error = str(exc)
        job.stage = None
        job.finished_at = _utcnow()
        db.session.commit()


def _run_compare_job(job_id, urls):
    with app.app_context():
        job = db.session.get(Job, job_id)
        job.status = 'running'
        db.session.commit()
        try:
            results = []
            for index, url in enumerate(urls, start=1):
                progress = _job_progress(job, prefix=f'Site {index} of {len(urls)} ({urlsplit(url).hostname}): ')
                try:
                    result = analyze_website(url, allow_partial=True, progress=progress)
                except requests.RequestException as exc:
                    # One site we cannot read must not sink the whole comparison.
                    db.session.rollback()
                    results.append({'url': url, 'error': _friendly_error(exc)})
                    continue
                if not result.get('partial'):
                    _website, recommendations = _persist_analysis(url, result, progress)
                    result['recommendations'] = recommendations
                results.append({'url': url, 'result': result})

            analyzed = [r for r in results if 'result' in r]
            if not analyzed:
                details = ' '.join(f"{r['url']}: {r['error']}" for r in results)
                raise RuntimeError(f'None of the sites could be analyzed. {details}')

            summary = None
            if len(analyzed) >= 2:  # a single site has nothing to be compared with
                job.stage = 'Writing the comparison'
                db.session.commit()
                summary = agent.compare_websites([_compare_entry(r) for r in results])
            job.result_data = json.dumps({'results': results, 'summary': summary}, default=str)
            job.status = 'done'
        except Exception as exc:
            app.logger.exception('Compare job %s for %s failed', job_id, urls)
            db.session.rollback()
            job.status = 'error'
            job.error = str(exc)
        job.stage = None
        job.finished_at = _utcnow()
        db.session.commit()


def _compare_entry(entry):
    """One site as the comparison summary should see it, including honesty about gaps."""
    if 'error' in entry:
        return {'url': entry['url'], 'unavailable': entry['error']}
    result = entry['result']
    summary = {
        'url': entry['url'],
        'seoScore': result['seo']['score'],
        'geoScore': result['geo']['score'],
        'pagespeedScore': (result['pagespeed'] or {}).get('performanceScore'),
        'loadTime': result['loadTime'],
        'ttfb': result['ttfb'],
    }
    if result.get('partial'):
        summary['partial'] = 'the site blocked our scanner; only some metrics are available'
    return summary


def _new_job(job_type, url=None):
    job = Job(job_type=job_type, status='queued', public_id=secrets.token_urlsafe(9), url=url)
    db.session.add(job)
    db.session.commit()
    return job


def _job_ref(job):
    return {'jobId': job.id, 'reportId': job.public_id, 'status': job.status}


def _recent_analysis(url):
    """A finished analysis of this exact URL from the last few minutes, if there is one."""
    if ANALYSIS_CACHE_MINUTES <= 0:
        return None
    cutoff = _utcnow() - timedelta(minutes=ANALYSIS_CACHE_MINUTES)
    return (Job.query
            .filter(Job.job_type == 'analyze', Job.url == url, Job.status == 'done', Job.finished_at > cutoff)
            .order_by(Job.id.desc()).first())


@app.route('/analyze', methods=['POST'])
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
    blocked = _too_busy() or _rate_limited('analyze', ANALYZE_LIMIT_PER_HOUR, 1, 'analyses')
    if blocked:
        return blocked

    job = _new_job('analyze', url)
    executor.submit(_run_analyze_job, job.id, url)
    return jsonify(_job_ref(job)), 202


@app.route('/compare', methods=['POST'])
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
    blocked = _too_busy() or _rate_limited('analyze', ANALYZE_LIMIT_PER_HOUR, len(urls), 'analyses')
    if blocked:
        return blocked

    job = _new_job('compare')
    executor.submit(_run_compare_job, job.id, urls)
    return jsonify(_job_ref(job)), 202


def _job_payload(job):
    response = {**_job_ref(job), 'type': job.job_type}
    if job.status in ('queued', 'running') and job.stage:
        response['stage'] = job.stage
    if job.status == 'done':
        response['result'] = json.loads(job.result_data)
    elif job.status == 'error':
        response['error'] = job.error
    return response


@app.route('/jobs/<int:job_id>', methods=['GET'])
def get_job(job_id):
    job = db.session.get(Job, job_id)
    if not job:
        return jsonify({'error': 'Job not found.'}), 404
    return jsonify(_job_payload(job))


@app.route('/reports/<public_id>', methods=['GET'])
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


@app.route('/r/<public_id>', methods=['GET'])
def report_page(public_id):
    # The same page as '/'; its script sees the /r/<id> address and loads that report.
    return render_template('index.html')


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
    question = data.get('question', '').strip() if isinstance(data.get('question'), str) else ''
    if not question:
        return jsonify({'error': 'Please provide a question.'}), 400
    if len(question) > MAX_QUESTION_LENGTH:
        return jsonify({'error': f'Questions are limited to {MAX_QUESTION_LENGTH} characters.'}), 400
    limited = _rate_limited('ask', ASK_LIMIT_PER_HOUR, 1, 'questions')
    if limited:
        return limited

    raw_history = data.get('history') or []
    history = [
        {'role': turn.get('role'), 'content': turn.get('content')[:MAX_HISTORY_TURN_LENGTH]}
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

    try:
        limit = int(request.args.get('limit', HISTORY_DEFAULT_LIMIT))
    except ValueError:
        limit = HISTORY_DEFAULT_LIMIT
    limit = max(1, min(limit, HISTORY_MAX_LIMIT))
    # The newest `limit` runs, shown oldest first so the chart reads left to right.
    rows = Website.query.filter_by(url=url).order_by(Website.id.desc()).limit(limit).all()[::-1]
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


def _webhook_headers(body, now=None):
    headers = {'Content-Type': 'application/json'}
    if WEBHOOK_SECRET:
        timestamp = str(int(now if now is not None else time.time()))
        digest = hmac.new(WEBHOOK_SECRET.encode(), f'{timestamp}.'.encode() + body, hashlib.sha256).hexdigest()
        headers['X-WPA-Timestamp'] = timestamp
        headers['X-WPA-Signature'] = f'sha256={digest}'
    return headers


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
    body = json.dumps(payload).encode()
    delays = (0,) + tuple(WEBHOOK_RETRY_DELAYS)
    for attempt, delay in enumerate(delays, start=1):
        if delay:
            time.sleep(delay)
        try:
            response = requests.post(webhook_url, data=body, headers=_webhook_headers(body), timeout=10)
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


def _crawl_tracked_url(tracked_id):
    with app.app_context():
        tracked = db.session.get(TrackedUrl, tracked_id)
        if not tracked:
            return

        previous = Website.query.filter_by(url=tracked.url).order_by(Website.id.desc()).first()
        try:
            result = analyze_website(tracked.url)
            website, _recommendations = _persist_analysis(tracked.url, result)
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
            try:
                _crawl_tracked_url(tracked.id)
            except Exception:
                # One bad URL must not stop the rest of the schedule.
                db.session.rollback()
                app.logger.exception('Scheduled crawl of %s failed', tracked.url)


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
            'lastStatus': tracked.last_status,
            'lastError': tracked.last_error,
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
    url_error = url_safety.validate_public_url(url)
    if url_error:
        return jsonify({'error': url_error}), 400
    if webhook_url:
        # The server POSTs alerts to this address, so it must not be an internal one either.
        webhook_error = url_safety.validate_public_url(webhook_url)
        if webhook_error:
            return jsonify({'error': f'Webhook URL: {webhook_error}'}), 400
    if frequency not in FREQUENCY_DELTAS:
        return jsonify({'error': 'Frequency must be "daily" or "weekly".'}), 400
    if TrackedUrl.query.filter_by(url=url).first():
        return jsonify({'error': 'This URL is already tracked.'}), 400
    if MAX_TRACKED_URLS > 0 and TrackedUrl.query.count() >= MAX_TRACKED_URLS:
        return jsonify({'error': f'You can track up to {MAX_TRACKED_URLS} URLs. Untrack one first.'}), 400
    limited = _rate_limited('track', TRACK_LIMIT_PER_HOUR, 1, 'tracked URLs added')
    if limited:
        return limited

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
    blocked = _too_busy() or _rate_limited('analyze', ANALYZE_LIMIT_PER_HOUR, 1, 'analyses')
    if blocked:
        return blocked
    executor.submit(_crawl_tracked_url, tracked_id)
    return jsonify({'started': True}), 202


LOOPBACK_HOSTS = ('127.0.0.1', 'localhost', '::1')


def server_settings(environ=os.environ):
    """Where to listen, whether to run in debug mode, and a warning if that combination is risky.

    Bind to localhost unless told otherwise. The Werkzeug debugger lets anyone who can reach
    it run code, so debug defaults on only for a loopback bind (handy for local development)
    and must be requested explicitly with FLASK_DEBUG=1 for anything else."""
    host = environ.get('HOST', '127.0.0.1')
    is_loopback = host in LOOPBACK_HOSTS
    debug = environ.get('FLASK_DEBUG', '1' if is_loopback else '0') == '1'
    warning = None
    if debug and not is_loopback:
        warning = f'WARNING: debug mode is on while listening on {host}; anyone who can reach this port can run code.'
    return {'host': host, 'port': int(environ.get('PORT', 8000)), 'debug': debug, 'warning': warning}


def should_start_scheduler(debug, environ=os.environ):
    """The debug reloader runs this file in a watcher process and a child process; only the
    child (marked by WERKZEUG_RUN_MAIN) should run the scheduler, or crawls happen twice."""
    return not debug or environ.get('WERKZEUG_RUN_MAIN') == 'true'


def prepare_database():
    with app.app_context():
        db.create_all()
        _add_missing_columns(db.engine)
        _prune_old_data()


def start_scheduler():
    scheduler = BackgroundScheduler()
    scheduler.add_job(_run_due_scheduled_crawls, 'interval', minutes=60)
    scheduler.add_job(_run_prune, 'interval', hours=24)
    scheduler.start()
    return scheduler


def main():
    prepare_database()

    settings = server_settings()
    if settings['warning']:
        print(settings['warning'])
    app.debug = settings['debug']

    if should_start_scheduler(settings['debug']):
        start_scheduler()

    app.run(debug=settings['debug'], host=settings['host'], port=settings['port'])


if __name__ == '__main__':
    main()
