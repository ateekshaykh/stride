import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import requests
from alembic import command as alembic_command
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from flask import Flask, Response, has_request_context, jsonify, redirect, render_template, request, session
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event, func, or_, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.schema import AddConstraint
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import agent
import backup
import mail
import monitoring
import pagespeed_insights
import url_safety
from performance_analyzer import SiteBlockedError, analyze_website
from rate_limit import DbRateLimiter, rate_hit_table

load_dotenv()

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///analysis_results.db')
db = SQLAlchemy(app)
# Schema changes from here on are tracked with Alembic migrations (see migrations/ and
# `python manage.py db-migrate`); prepare_database() below still upgrades a database made
# before this existed, then stamps and runs these the same way on every start.
migrate = Migrate(app, db, directory='migrations')
# The revision that migrations/versions/*_baseline.py was generated as: the schema every database
# already reaches via create_all()/_add_missing_columns()/_make_tracked_urls_unique_per_user()
# below, with nothing left to actually apply. A database that has never been stamped (every
# install from before Alembic existed, and every brand new one) is stamped here, not migrated
# through, since its tables already match this revision exactly.
BASELINE_REVISION = '6ffbe10f2f1e'


class _JsonLogFormatter(logging.Formatter):
    """One JSON object per line, so logs from several processes sharing one stdout/stderr (or
    shipped somewhere that parses logs) can be told apart and filtered on, instead of plain text
    that only reads well one process at a time."""

    def format(self, record):
        payload = {
            'time': datetime.fromtimestamp(record.created, UTC).isoformat(timespec='milliseconds'),
            'level': record.levelname,
            'logger': record.name,
            'pid': record.process,
            'message': record.getMessage(),
        }
        if has_request_context():
            payload['method'] = request.method
            payload['path'] = request.path
            try:
                user_id = _current_user_id()  # defined later in this file; resolved by the time this runs
            except Exception:
                user_id = None
            if user_id is not None:
                payload['userId'] = user_id
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def _configure_logging(environ=os.environ, root_logger=None):
    """Switches every logger to one JSON object per line when LOG_FORMAT=json (the Docker image
    sets it); otherwise leaves Python's usual plain text alone. Runs at import time, before
    anything has a chance to log or Flask installs its own default handler. `root_logger` is for
    tests, so they can check this without touching the real root logger (which pytest's own log
    capture also depends on)."""
    if environ.get('LOG_FORMAT', '').strip().lower() != 'json':
        return
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonLogFormatter())
    root_logger = root_logger if root_logger is not None else logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(logging.INFO)


_configure_logging()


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
JOB_RETENTION_DAYS = _env_int('JOB_RETENTION_DAYS', 7)            # failed and stuck jobs; 0 keeps them forever
REPORT_RETENTION_DAYS = _env_int('REPORT_RETENTION_DAYS', 30)     # finished reports (the /r/<id> links); 0 keeps forever
WEBSITE_RETENTION_DAYS = _env_int('WEBSITE_RETENTION_DAYS', 180)   # analysis history rows; 0 keeps forever
ANALYSIS_CACHE_MINUTES = _env_int('ANALYSIS_CACHE_MINUTES', 10)  # reuse a finished analysis of the same URL; 0 turns it off
JOB_STALL_MINUTES = _env_int('JOB_STALL_MINUTES', 15)  # a running job silent for this long is given up on
JOB_QUEUE_MINUTES = _env_int('JOB_QUEUE_MINUTES', 30)  # a job still waiting for a worker after this long is too
BACKUP_DIR = os.environ.get('BACKUP_DIR', '').strip()  # set it to have the database backed up automatically
BACKUP_KEEP = _env_int('BACKUP_KEEP', 7)  # how many automatic backups to keep
BACKUP_MIN_AGE_HOURS = 20  # a new automatic backup is made when the newest is older than this
COMPARE_PARALLELISM = _env_int('COMPARE_PARALLELISM', 2)  # sites a Compare analyzes at once (each may open a Chromium)
HISTORY_DEFAULT_LIMIT = 200
HISTORY_MAX_LIMIT = 1000
WEBHOOK_SECRET = os.environ.get('ALERT_WEBHOOK_SECRET', '')  # signs alert bodies when set
WEBHOOK_RETRY_DELAYS = (2, 10)  # seconds to wait before each retry of a failed alert
MAX_QUESTION_LENGTH = 2000
MAX_HISTORY_TURN_LENGTH = 4000

# Spend caps, shared by every account and client (unlike the per-client limits above, which
# only stop one caller hogging the app). Each counts actual outside calls, not requests to this
# app: a Compare of N sites can make up to N+1 OpenAI calls, and a tool-calling chat question up
# to MAX_TOOL_ROUNDS. 0 turns a cap off; both are off by default, same as before this existed.
OPENAI_CALLS_PER_DAY = _env_int('OPENAI_CALLS_PER_DAY', 0)
OPENAI_CALLS_PER_MONTH = _env_int('OPENAI_CALLS_PER_MONTH', 0)
PAGESPEED_CALLS_PER_DAY = _env_int('PAGESPEED_CALLS_PER_DAY', 0)
PAGESPEED_CALLS_PER_MONTH = _env_int('PAGESPEED_CALLS_PER_MONTH', 0)
DAY_SECONDS = 86400
MONTH_SECONDS = 30 * DAY_SECONDS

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

# Accounts. With no accounts and REQUIRE_LOGIN unset the app is open and single-user (fine on
# localhost); once an account exists, or REQUIRE_LOGIN=1, everything needs a login. Accounts are
# created from the command line (manage.py). Sessions are signed with APP_SECRET_KEY, or with a
# random key kept in the database when that is unset.
REQUIRE_LOGIN = os.environ.get('REQUIRE_LOGIN') == '1'
LOGIN_ATTEMPTS_PER_15_MIN = _env_int('LOGIN_ATTEMPTS_PER_15_MIN', 10)  # per account; per client IP it is 3x
MIN_PASSWORD_LENGTH = 10
SESSION_DAYS = 30
# Self-service password reset by email; see mail.py. Without SMTP_HOST the "forgot password"
# page tells visitors to ask an administrator instead, and set-password still always works.
PASSWORD_RESET_MINUTES = _env_int('PASSWORD_RESET_MINUTES', 60)
app.secret_key = os.environ.get('APP_SECRET_KEY') or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',  # a cross-site page cannot make the browser send the cookie on a POST
    SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE') == '1',  # set when served over https
    PERMANENT_SESSION_LIFETIME=timedelta(days=SESSION_DAYS),
)
# Reachable without logging in: the login page, password reset, static files, and a shared report (read-only).
PUBLIC_ENDPOINTS = {'login_page', 'login', 'logout', 'static', 'get_report', 'report_page', 'healthz',
                    'forgot_password_page', 'forgot_password', 'reset_password_page', 'reset_password'}
# Checked against when the email is unknown, so a wrong email takes as long to reject as a wrong password.
_DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_hex(8))

# Hits are kept in the database so every process (and a restart) shares one budget.
RateHit = rate_hit_table(db.metadata)
limiter = DbRateLimiter(RateHit, lambda: db.engine)
executor = ThreadPoolExecutor(max_workers=2)
FREQUENCY_DELTAS = {'daily': timedelta(days=1), 'weekly': timedelta(weeks=1)}
SCORE_DROP_THRESHOLD = 5


def _utcnow():
    return datetime.now(UTC).replace(tzinfo=None)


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
    user_id = db.Column(db.Integer, index=True)  # the owner; None for data made before accounts existed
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


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), nullable=False, unique=True)  # stored lowercase
    password_hash = db.Column(db.String(255), nullable=False)
    # Stored in the session cookie. A new value (password change) signs every other device out, and it
    # is random so a deleted account's cookie cannot match a later account that reuses its row id.
    session_token = db.Column(db.String(64), nullable=False, default=lambda: secrets.token_hex(16))
    created_at = db.Column(db.DateTime, default=_utcnow)


class PasswordReset(db.Model):
    """A "forgot password" link. Only its hash is stored, so reading the database does not hand
    out a working link; it works once, and only until it expires."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, default=_utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime)


class AppSetting(db.Model):
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.Text, nullable=False)


class Job(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    job_type = db.Column(db.String(20), nullable=False)  # 'analyze' | 'compare'
    public_id = db.Column(db.String(24), index=True)  # unguessable id used in shareable report links
    url = db.Column(db.String(500))  # the analyzed URL (analyze jobs), used for result reuse
    user_id = db.Column(db.Integer, index=True)
    status = db.Column(db.String(20), nullable=False, default='queued')  # queued|running|done|error
    result_data = db.Column(db.Text)
    error = db.Column(db.Text)
    stage = db.Column(db.String(200))  # what a running job is doing right now
    created_at = db.Column(db.DateTime, default=_utcnow)
    # Moves whenever the job reports progress (any change to the row), so a job that has stopped moving can be
    # told apart from one that is merely slow.
    updated_at = db.Column(db.DateTime, default=_utcnow, onupdate=_utcnow)
    finished_at = db.Column(db.DateTime)


class TrackedUrl(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False)
    user_id = db.Column(db.Integer, index=True)
    frequency = db.Column(db.String(10), nullable=False)  # 'daily' | 'weekly'
    webhook_url = db.Column(db.String(500))
    last_run_at = db.Column(db.DateTime)
    last_status = db.Column(db.String(20))  # 'ok' | 'blocked' | 'error' (None before the first run)
    last_error = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=_utcnow)
    __table_args__ = (db.UniqueConstraint('user_id', 'url', name='uq_tracked_user_url'),)


# Columns added after the first release. create_all() creates missing tables but never alters
# existing ones, so databases made by an older version get these added at startup.
ADDED_COLUMNS = {
    'website': [('report_id', 'VARCHAR(24)'), ('user_id', 'INTEGER')],
    'job': [('stage', 'VARCHAR(200)'), ('public_id', 'VARCHAR(24)'), ('url', 'VARCHAR(500)'), ('user_id', 'INTEGER'),
            ('updated_at', 'TIMESTAMP')],  # not DATETIME: Postgres has no such type (SQLite treats them alike)
    'tracked_url': [('last_status', 'VARCHAR(20)'), ('last_error', 'TEXT'), ('user_id', 'INTEGER')],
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
            except (OperationalError, ProgrammingError) as exc:
                # Two processes can start together (the debug reloader restarts quickly when
                # several files change) and both see the column as missing; the loser of that
                # race has nothing left to do. Any other database error is real. SQLite says
                # "duplicate column", Postgres "already exists".
                message = str(exc).lower()
                if 'duplicate column' not in message and 'already exists' not in message:
                    raise


def _make_tracked_urls_unique_per_user(engine):
    """Databases from before accounts forbid two rows with the same url; accounts need each user to
    be able to track the same site. SQLite cannot drop a constraint, so its table is rebuilt; other
    databases (tested against Postgres) can just drop the old one."""
    if not sa_inspect(engine).has_table('tracked_url'):
        return
    if engine.dialect.name == 'sqlite':
        _rebuild_sqlite_tracked_url_table(engine)
    else:
        _drop_old_tracked_url_unique_constraint(engine)


def _rebuild_sqlite_tracked_url_table(engine):
    with engine.begin() as connection:
        # A UNIQUE (url) constraint shows up as a unique index (sqlite_autoindex_...) on that one column.
        unique_on_url = False
        for index in connection.execute(text('PRAGMA index_list(tracked_url)')).mappings():
            if index['unique']:
                columns = [r['name'] for r in connection.execute(text(f"PRAGMA index_info('{index['name']}')")).mappings()]
                unique_on_url = unique_on_url or columns == ['url']
        if not unique_on_url:
            return
        old_columns = [r['name'] for r in connection.execute(text('PRAGMA table_info(tracked_url)')).mappings()]
        connection.execute(text('ALTER TABLE tracked_url RENAME TO tracked_url_old'))
        TrackedUrl.__table__.create(connection)
        shared = ', '.join(c.name for c in TrackedUrl.__table__.columns if c.name in old_columns)
        # `shared` is column names taken from the model, never user input.
        connection.execute(text(f'INSERT INTO tracked_url ({shared}) SELECT {shared} FROM tracked_url_old'))  # noqa: S608
        connection.execute(text('DROP TABLE tracked_url_old'))


def _drop_old_tracked_url_unique_constraint(engine):
    # Unlike SQLite, a server database can alter a constraint in place: find one covering exactly
    # the url column (not the (user_id, url) pair the current model declares) and replace it.
    constraints = sa_inspect(engine).get_unique_constraints('tracked_url')
    old_unique = [c['name'] for c in constraints if c['column_names'] == ['url'] and c['name']]
    if not old_unique:
        return
    has_new_constraint = any(set(c['column_names']) == {'user_id', 'url'} for c in constraints)
    new_constraint = next(c for c in TrackedUrl.__table__.constraints if isinstance(c, db.UniqueConstraint))
    with engine.begin() as connection:
        for name in old_unique:
            # `name` is a constraint name read back from the database's own catalog, never user input.
            connection.execute(text(f'ALTER TABLE tracked_url DROP CONSTRAINT "{name}"'))
        if not has_new_constraint:
            connection.execute(AddConstraint(new_constraint))


def _prune_old_data(now=None):
    """Deletes old jobs and very old analysis history so the database cannot grow forever.
    Finished reports (the shareable links, each holding a full result) are kept REPORT_RETENTION_DAYS;
    failed and stuck jobs only JOB_RETENTION_DAYS. Returns how many rows of each kind were removed.
    A retention of 0 days keeps that data."""
    now = now or _utcnow()
    removed = {'jobs': 0, 'analyses': 0}
    if JOB_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=JOB_RETENTION_DAYS)
        removed['jobs'] += (Job.query.filter(Job.created_at < cutoff, Job.status != 'done')
                            .delete(synchronize_session=False))
    if REPORT_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=REPORT_RETENTION_DAYS)
        removed['jobs'] += (Job.query.filter(Job.created_at < cutoff, Job.status == 'done')
                            .delete(synchronize_session=False))
    if WEBSITE_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=WEBSITE_RETENTION_DAYS)
        old_ids = db.session.query(Website.id).filter(Website.created_at < cutoff)
        for child in (SlowResource, Check, Recommendation):
            child.query.filter(child.website_id.in_(old_ids)).delete(synchronize_session=False)
        removed['analyses'] = Website.query.filter(Website.created_at < cutoff).delete(synchronize_session=False)
    db.session.commit()
    return removed


def _run_backup():
    """Makes an automatic backup if BACKUP_DIR is set and the newest one is more than about a day old.
    Checked every few hours, so a process that was down at the usual time catches up, and several processes
    sharing a database do not each make their own (the first to notice does, and the rest see it)."""
    if not BACKUP_DIR:
        return None
    with app.app_context():
        try:
            age = backup.newest_backup_age(BACKUP_DIR)
            if age is not None and age < BACKUP_MIN_AGE_HOURS * 3600:
                return None
            path = backup.create_backup(backup.database_path(db.engine), BACKUP_DIR, keep=BACKUP_KEEP)
            app.logger.info('Backed up the database to %s', path)
            return path
        except Exception:
            app.logger.exception('The scheduled backup failed')
            return None


def _run_prune():
    with app.app_context():
        try:
            _prune_old_data()
            limiter.prune()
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


INTERRUPTED_MESSAGE = ('This analysis was interrupted (the server restarted or stopped responding while it ran). '
                       'Please run it again.')

# Jobs this process has accepted and not finished. If the process is told to stop, these are the ones whose
# work is about to be lost, so they can be failed at once instead of being left "running".
_jobs_in_flight = set()
_jobs_in_flight_lock = threading.Lock()


def _expect_job(job_id):
    with _jobs_in_flight_lock:
        _jobs_in_flight.add(job_id)


def _job_finished(job_id):
    with _jobs_in_flight_lock:
        _jobs_in_flight.discard(job_id)


def _fail_stalled_jobs(now=None):
    """Marks jobs nobody is working on any more as failed, so the page and shared links stop saying
    "running". A job counts as dead when it has shown no sign of life (no progress, no change at all) for
    JOB_STALL_MINUTES (JOB_QUEUE_MINUTES if it never started). It is one UPDATE, so several processes can
    run it at once, and a job another process is really working on is left alone because it keeps moving."""
    now = now or _utcnow()
    last_sign = func.coalesce(Job.updated_at, Job.created_at)
    stalled = or_(
        (Job.status == 'running') & (last_sign < now - timedelta(minutes=JOB_STALL_MINUTES)),
        (Job.status == 'queued') & (last_sign < now - timedelta(minutes=JOB_QUEUE_MINUTES)),
    )
    count = (Job.query.filter(stalled)
             .update({'status': 'error', 'error': INTERRUPTED_MESSAGE, 'stage': None, 'finished_at': now,
                      'updated_at': now}, synchronize_session=False))
    db.session.commit()
    if count:
        app.logger.warning('Marked %s stalled job(s) as interrupted', count)
    return count


def _run_fail_stalled():
    with app.app_context():
        try:
            _fail_stalled_jobs()
        except Exception:
            db.session.rollback()
            app.logger.exception('Checking for stalled jobs failed')


def interrupt_my_jobs():
    """Fails, right now, every job this process has accepted and not finished. Used when the process is
    told to stop (a deploy, `docker stop`), so people see the failure at once, not when the sweep notices."""
    with _jobs_in_flight_lock:
        ids = list(_jobs_in_flight)
    if not ids:
        return 0
    now = _utcnow()
    with app.app_context():
        count = (Job.query.filter(Job.id.in_(ids), Job.status.in_(('queued', 'running')))
                 .update({'status': 'error', 'error': INTERRUPTED_MESSAGE, 'stage': None, 'finished_at': now,
                          'updated_at': now}, synchronize_session=False))
        db.session.commit()
    return count


def shutdown_now(exit_process=os._exit):
    """What to do when the process is told to stop (SIGTERM from `docker stop` or a deploy): fail the jobs this
    process was running, so people are told straight away, send any pending error reports, and exit. It does
    not wait for running analyses, which Docker would kill after its grace period anyway."""
    try:
        interrupted = interrupt_my_jobs()
        if interrupted:
            app.logger.warning('Shutting down; %s running job(s) marked as interrupted', interrupted)
    except Exception:
        app.logger.exception('Could not mark running jobs as interrupted while shutting down')
    with contextlib.suppress(Exception):  # monitoring is optional and must not hold up a shutdown
        import sentry_sdk
        sentry_sdk.flush(timeout=2)
    logging.shutdown()
    exit_process(0)


def _job_progress(job, prefix=''):
    """Returns a callback that records what a running job is doing, for the UI to show."""
    def report(stage):
        job.stage = (prefix + stage)[:200]
        db.session.commit()
    return report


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
    call. One global budget, not per account or address: see OPENAI_CALLS_PER_DAY above."""
    if per_day > 0 and limiter.hit(f'{bucket}-day', per_day, DAY_SECONDS) is not None:
        return True
    return per_month > 0 and limiter.hit(f'{bucket}-month', per_month, MONTH_SECONDS) is not None


def _openai_budget_ok():
    return not _spend_capped('openai-calls', OPENAI_CALLS_PER_DAY, OPENAI_CALLS_PER_MONTH)


def _pagespeed_budget_ok():
    return not _spend_capped('pagespeed-calls', PAGESPEED_CALLS_PER_DAY, PAGESPEED_CALLS_PER_MONTH)


# Wired in once: agent.py and pagespeed_insights.py check this before an actual OpenAI/PageSpeed
# call, but don't know about the database or this app's config, so they just call back here.
agent.spend_ok = _openai_budget_ok
pagespeed_insights.spend_ok = _pagespeed_budget_ok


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


def _current_user():
    """The signed-in account for this request, or None."""
    if not has_request_context():
        return None
    # Cached on the request (not on flask.g, which outlives a request when an app context is already open).
    if 'wpa.user' not in request.environ:
        request.environ['wpa.user'] = None
        uid = session.get('uid')
        if uid is not None:
            user = db.session.get(User, uid)
            if user and hmac.compare_digest(str(session.get('sv', '')), user.session_token):
                request.environ['wpa.user'] = user
    return request.environ['wpa.user']


def _current_user_id():
    user = _current_user()
    return user.id if user else None


# Error monitoring is off unless SENTRY_DSN is set (see monitoring.py for what is, and is not, sent).
MONITORING_ON = monitoring.init_monitoring()


@app.before_request
def _tag_monitoring_account():
    monitoring.tag_user(_current_user_id())


def _auth_enabled():
    return REQUIRE_LOGIN or db.session.query(User.id).first() is not None


def _is_authenticated():
    return not _auth_enabled() or _current_user() is not None


def _page_context(viewer):
    user = _current_user()
    return {'viewer': viewer, 'auth_enabled': _auth_enabled(), 'user_email': user.email if user else None}


# What the browser may load and do on these pages. Scripts come only from this site (there are no inline
# scripts, so an injected <script> or event handler does not run); styles may be inline because the page's
# stylesheet is inline and the scripts set style attributes; nothing may frame the page or send a form
# elsewhere.
CONTENT_SECURITY_POLICY = '; '.join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "connect-src 'self'",
    "font-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
SECURITY_HEADERS = {
    'Content-Security-Policy': CONTENT_SECURITY_POLICY,
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',  # for browsers that predate frame-ancestors
    'Referrer-Policy': 'same-origin',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=(), payment=(), usb=()',
    'Cross-Origin-Opener-Policy': 'same-origin',
}


@app.after_request
def _add_security_headers(response):
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if os.environ.get('COOKIE_SECURE') == '1' or request.is_secure:
        # The operator says this is served over https, so tell browsers never to use http for it.
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    if request.endpoint != 'static':
        # Pages and API answers hold one account's data; no shared cache may keep them.
        response.headers.setdefault('Cache-Control', 'no-store')
    return response


@app.before_request
def _reject_cross_site_writes():
    # SameSite cookies already keep other sites from acting as the user; an Origin that is not
    # this site is refused as well, whether or not a login is configured.
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        origin = request.headers.get('Origin')
        if origin and urlsplit(origin).netloc != request.host:
            return jsonify({'error': 'Cross-site request refused.'}), 403


@app.before_request
def _require_login():
    if _is_authenticated() or request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if request.method == 'GET' and request.path == '/':
        return redirect('/login')
    return jsonify({'error': 'Please sign in.', 'login': '/login'}), 401


def _safe_next(target):
    # Only paths on this site, never an absolute or protocol-relative address.
    if isinstance(target, str) and target.startswith('/') and not target.startswith('//') and '\\' not in target:
        return target
    return '/'


def _login_page(error=None, status=200, target='/', email=''):
    response = app.make_response(render_template('login.html', error=error, next=target, email=email))
    response.status_code = status
    return response


def normalize_email(email):
    return (email or '').strip().lower()


def _signed_in_as(user):
    session.clear()  # a fresh session, so nothing from before the login carries over
    session['uid'] = user.id
    session['sv'] = user.session_token
    session.permanent = True


@app.route('/login', methods=['GET'])
def login_page():
    if _is_authenticated() and _auth_enabled():
        return redirect(_safe_next(request.args.get('next')))
    return _login_page(target=_safe_next(request.args.get('next')))


@app.route('/login', methods=['POST'])
def login():
    target = _safe_next(request.form.get('next'))
    email = normalize_email(request.form.get('email'))
    password = request.form.get('password', '')
    # Both an account's attempts and a client's attempts are limited, so guessing one account from
    # many addresses, or many accounts from one address, is slowed alike.
    waits = [limiter.hit(f'login-acct:{email}', LOGIN_ATTEMPTS_PER_15_MIN, 900),
             limiter.hit(f'login-ip:{request.remote_addr}', LOGIN_ATTEMPTS_PER_15_MIN * 3, 900)]
    retry_after = max((w for w in waits if w is not None), default=None)
    if retry_after is not None:
        response = _login_page(f'Too many attempts. Try again in about {max(1, round(retry_after / 60))} minute(s).',
                               429, target, email)
        response.headers['Retry-After'] = str(retry_after)
        return response
    user = User.query.filter_by(email=email).first()
    # An unknown email still costs one hash check, so the response time does not reveal which emails exist.
    password_ok = check_password_hash(user.password_hash if user else _DUMMY_PASSWORD_HASH, password)
    if user and password_ok:
        _signed_in_as(user)
        return redirect(target)
    return _login_page('That email and password do not match.', 401, target, email)


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect('/login')


def _hash_reset_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _create_password_reset(user):
    """Invalidates that account's older links, then returns a fresh one-time token (its hash,
    not the token itself, is stored)."""
    PasswordReset.query.filter(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None)) \
        .update({'used_at': _utcnow()}, synchronize_session=False)
    token = secrets.token_urlsafe(32)
    db.session.add(PasswordReset(user_id=user.id, token_hash=_hash_reset_token(token),
                                 expires_at=_utcnow() + timedelta(minutes=PASSWORD_RESET_MINUTES)))
    db.session.commit()
    return token


def _valid_password_reset(token):
    reset = PasswordReset.query.filter_by(token_hash=_hash_reset_token(token)).first()
    if reset is None or reset.used_at is not None or reset.expires_at < _utcnow():
        return None
    return reset


def _forgot_page(error=None, sent=False, email='', status=200):
    response = app.make_response(render_template('forgot.html', error=error, sent=sent, email=email,
                                                  minutes=PASSWORD_RESET_MINUTES))
    response.status_code = status
    return response


@app.route('/forgot', methods=['GET'])
def forgot_password_page():
    if _is_authenticated() and _auth_enabled():
        return redirect('/')
    return _forgot_page()


@app.route('/forgot', methods=['POST'])
def forgot_password():
    email = normalize_email(request.form.get('email'))
    # Both the account and the client's address are limited, same as sign-in, so this cannot be
    # used to spam one account with links or to probe many addresses quickly.
    waits = [limiter.hit(f'forgot-acct:{email}', LOGIN_ATTEMPTS_PER_15_MIN, 900),
             limiter.hit(f'forgot-ip:{request.remote_addr}', LOGIN_ATTEMPTS_PER_15_MIN * 3, 900)]
    retry_after = max((w for w in waits if w is not None), default=None)
    if retry_after is not None:
        response = _forgot_page(f'Too many attempts. Try again in about {max(1, round(retry_after / 60))} minute(s).',
                                email=email, status=429)
        response.headers['Retry-After'] = str(retry_after)
        return response
    if not mail.is_configured():
        # Checked before looking up the account, so this message never reveals whether the
        # address has one; it is shown the same way for every address.
        return _forgot_page('Password reset by email is not set up here; ask an administrator to reset it '
                            '(python manage.py set-password).', email=email)
    user = User.query.filter_by(email=email).first() if email else None
    if user is not None:
        token = _create_password_reset(user)
        link = f"{request.url_root.rstrip('/')}/reset/{token}"
        body = (f'Open this link to choose a new password for {user.email}. It works once, and only for '
               f'{PASSWORD_RESET_MINUTES} minutes:\n\n{link}\n\nIf you did not ask for this, ignore this email.')
        try:
            mail.send(user.email, 'Reset your password', body)
        except Exception:
            app.logger.exception('Sending a password reset email to %s failed', user.email)
    # Same response whether or not the address has an account, so this page cannot be used to
    # find out who does.
    return _forgot_page(sent=True, email=email)


@app.route('/reset/<token>', methods=['GET'])
def reset_password_page(token):
    valid = _valid_password_reset(token) is not None
    return render_template('reset.html', token=token, valid=valid, error=None, min_length=MIN_PASSWORD_LENGTH)


@app.route('/reset/<token>', methods=['POST'])
def reset_password(token):
    reset = _valid_password_reset(token)
    if reset is None:
        return render_template('reset.html', token=token, valid=False, error=None,
                               min_length=MIN_PASSWORD_LENGTH), 400

    def page(error, status):
        response = app.make_response(render_template('reset.html', token=token, valid=True, error=error,
                                                      min_length=MIN_PASSWORD_LENGTH))
        response.status_code = status
        return response

    new = request.form.get('new', '')
    if len(new) < MIN_PASSWORD_LENGTH:
        return page(f'Use at least {MIN_PASSWORD_LENGTH} characters.', 400)
    if new != request.form.get('confirm', ''):
        return page('The two passwords do not match.', 400)
    user = db.session.get(User, reset.user_id)
    user.password_hash = generate_password_hash(new)
    user.session_token = secrets.token_hex(16)  # every other signed-in device is signed out
    reset.used_at = _utcnow()
    db.session.commit()
    _signed_in_as(user)
    return redirect('/account')


@app.route('/account', methods=['GET'])
def account_page():
    user = _current_user()
    if user is None:
        return redirect('/')  # no accounts yet (open mode); nothing to manage
    return render_template('account.html', email=user.email, message=None, error=None,
                           min_length=MIN_PASSWORD_LENGTH)


@app.route('/account/password', methods=['POST'])
def change_password():
    user = _current_user()
    if user is None:
        return redirect('/')

    def page(error=None, message=None, status=200):
        response = app.make_response(render_template('account.html', email=user.email, message=message,
                                                     error=error, min_length=MIN_PASSWORD_LENGTH))
        response.status_code = status
        return response

    if limiter.hit(f'login-acct:{user.email}', LOGIN_ATTEMPTS_PER_15_MIN, 900) is not None:
        return page('Too many attempts. Try again in a few minutes.', status=429)
    if not check_password_hash(user.password_hash, request.form.get('current', '')):
        return page('The current password is not right.', status=401)
    new = request.form.get('new', '')
    if len(new) < MIN_PASSWORD_LENGTH:
        return page(f'Use at least {MIN_PASSWORD_LENGTH} characters.', status=400)
    if new != request.form.get('confirm', ''):
        return page('The two new passwords do not match.', status=400)
    user.password_hash = generate_password_hash(new)
    user.session_token = secrets.token_hex(16)  # every other signed-in device is signed out
    db.session.commit()
    _signed_in_as(user)
    return page(message='Password changed. Your other devices were signed out.')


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


@app.route('/healthz', methods=['GET'])
def healthz():
    """For uptime monitors and the container health check: answers 200 only if the database does."""
    try:
        db.session.execute(text('SELECT 1'))
    except Exception:
        app.logger.exception('Health check: the database did not answer')
        return jsonify({'status': 'unavailable'}), 503
    return jsonify({'status': 'ok'})


@app.route('/', methods=['GET'])
def home():
    return render_template('index.html', **_page_context(viewer=False))


def _persist_analysis(url, result, progress=None, report_id=None, user_id=None):
    headers = result['headers']
    vitals = result['coreWebVitals']
    pagespeed = result['pagespeed'] or {}
    field_metrics = pagespeed.get('fieldMetrics', {})
    seo = result['seo']
    geo = result['geo']
    website = Website(
        url=url,
        report_id=report_id,
        user_id=user_id,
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
    try:
        _do_analyze_job(job_id, url)
    finally:
        _job_finished(job_id)


def _do_analyze_job(job_id, url):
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
                _website, recommendations = _persist_analysis(url, result, progress, report_id=job.public_id, user_id=job.user_id)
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


def _saving_progress(label, show_progress):
    """A progress callback that names the site being saved. A function of its own so each call gets
    its own label (a closure inside the loop would see only the last one)."""
    return lambda stage: show_progress(f'{label}: {stage}')


def _analyze_sites(job, urls):
    """Analyzes the sites a few at a time and returns one entry per URL, in the order given.

    Only the worker threads fetch and measure; everything that touches the database (progress,
    saving results) stays on this thread, because a database session is not thread safe."""
    stages = {}  # url index -> what that site is doing now; written by worker threads
    stages_lock = threading.Lock()
    finished = set()
    shown = [None]

    def show_progress(extra=None):
        with stages_lock:
            parts = [stages[i] for i in sorted(stages) if i not in finished]
        text = ' | '.join(parts + ([extra] if extra else []))[:200]
        if text and text != shown[0]:
            shown[0] = text
            job.stage = text
            db.session.commit()

    def analyze_one(index, url):
        host = urlsplit(url).hostname

        def report(stage):
            with stages_lock:
                stages[index] = f'Site {index + 1} of {len(urls)} ({host}): {stage}'

        try:
            return analyze_website(url, allow_partial=True, progress=report)
        except requests.RequestException as exc:
            return exc  # handed back rather than raised: one site we cannot read must not sink the rest

    results = [None] * len(urls)
    pool = ThreadPoolExecutor(max_workers=max(1, min(COMPARE_PARALLELISM, len(urls))))
    try:
        futures = {pool.submit(analyze_one, index, url): index for index, url in enumerate(urls)}
        pending = set(futures)
        while pending:
            done, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
            for future in done:
                index = futures[future]
                url = urls[index]
                finished.add(index)
                outcome = future.result()  # an unexpected failure ends the whole job, as it always did
                if isinstance(outcome, requests.RequestException):
                    results[index] = {'url': url, 'error': _friendly_error(outcome)}
                    continue
                if not outcome.get('partial'):
                    label = f'Site {index + 1} of {len(urls)} ({urlsplit(url).hostname})'
                    _website, recommendations = _persist_analysis(
                        url, outcome, _saving_progress(label, show_progress), user_id=job.user_id)
                    outcome['recommendations'] = recommendations
                results[index] = {'url': url, 'result': outcome}
            show_progress()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # on failure, stop starting sites we no longer need
    return results


def _run_compare_job(job_id, urls):
    try:
        _do_compare_job(job_id, urls)
    finally:
        _job_finished(job_id)


def _do_compare_job(job_id, urls):
    with app.app_context():
        job = db.session.get(Job, job_id)
        job.status = 'running'
        db.session.commit()
        try:
            results = _analyze_sites(job, urls)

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
    job = Job(job_type=job_type, status='queued', public_id=secrets.token_urlsafe(9), url=url,
              user_id=_current_user_id())
    db.session.add(job)
    db.session.commit()
    return job


def _job_ref(job):
    return {'jobId': job.id, 'reportId': job.public_id, 'status': job.status}


def _is_complete(result):
    """Whether an analysis is worth showing again instead of re-running. A partial result (the site
    blocked our scanner) or one where PageSpeed failed might come out whole on the next try, so those
    are never reused."""
    if result.get('partial'):
        return False
    pagespeed = result.get('pagespeed')
    return not (isinstance(pagespeed, dict) and pagespeed.get('error'))


def _recent_analysis(url):
    """A complete analysis of this exact URL from the last few minutes, if there is one."""
    if ANALYSIS_CACHE_MINUTES <= 0:
        return None
    cutoff = _utcnow() - timedelta(minutes=ANALYSIS_CACHE_MINUTES)
    candidates = (Job.query
                  .filter(Job.job_type == 'analyze', Job.url == url, Job.status == 'done', Job.finished_at > cutoff,
                          Job.user_id == _current_user_id())
                  .order_by(Job.id.desc()).limit(5).all())
    for job in candidates:
        try:
            if _is_complete(json.loads(job.result_data or '{}')):
                return job
        except ValueError:
            continue
    return None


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
    _expect_job(job.id)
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
    _expect_job(job.id)
    executor.submit(_run_compare_job, job.id, urls)
    return jsonify(_job_ref(job)), 202


def _job_payload(job):
    response = {**_job_ref(job), 'type': job.job_type}
    if job.status in ('queued', 'running') and job.stage:
        response['stage'] = job.stage
    if job.status == 'done':
        response['result'] = json.loads(job.result_data)
        if REPORT_RETENTION_DAYS > 0:  # when the link stops working, so the page can say so
            response['expiresAt'] = ((job.created_at or _utcnow()) + timedelta(days=REPORT_RETENTION_DAYS)).isoformat()
    elif job.status == 'error':
        response['error'] = job.error
    return response


@app.route('/jobs/<int:job_id>', methods=['GET'])
def get_job(job_id):
    job = db.session.get(Job, job_id)
    if not job or job.user_id != _current_user_id():  # someone else's job looks the same as none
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
    # The same page as '/'; its script sees the /r/<id> address and loads that report. Someone who
    # is not signed in gets the read-only version: the report and nothing else.
    return render_template('index.html', **_page_context(viewer=not _is_authenticated()))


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
    rows = Website.query.filter_by(user_id=_current_user_id()).order_by(Website.id.desc()).limit(limit).all()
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

        previous = (Website.query.filter_by(url=tracked.url, user_id=tracked.user_id)
                    .order_by(Website.id.desc()).first())
        try:
            result = analyze_website(tracked.url)
            website, _recommendations = _persist_analysis(tracked.url, result, user_id=tracked.user_id)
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
            delta = FREQUENCY_DELTAS[tracked.frequency]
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


@app.route('/tracked', methods=['GET'])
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
    mine = TrackedUrl.query.filter_by(user_id=_current_user_id())
    if mine.filter_by(url=url).first():
        return jsonify({'error': 'This URL is already tracked.'}), 400
    if MAX_TRACKED_URLS > 0 and mine.count() >= MAX_TRACKED_URLS:
        return jsonify({'error': f'You can track up to {MAX_TRACKED_URLS} URLs. Untrack one first.'}), 400
    limited = _rate_limited('track', TRACK_LIMIT_PER_HOUR, 1, 'tracked URLs added')
    if limited:
        return limited

    tracked = TrackedUrl(url=url, frequency=frequency, webhook_url=webhook_url, user_id=_current_user_id())
    db.session.add(tracked)
    db.session.commit()
    return jsonify({'id': tracked.id}), 201


def _owned_tracked(tracked_id):
    tracked = db.session.get(TrackedUrl, tracked_id)
    return tracked if tracked and tracked.user_id == _current_user_id() else None


@app.route('/tracked/<int:tracked_id>', methods=['DELETE'])
def delete_tracked(tracked_id):
    tracked = _owned_tracked(tracked_id)
    if not tracked:
        return jsonify({'error': 'Not found.'}), 404
    db.session.delete(tracked)
    db.session.commit()
    return jsonify({'deleted': True})


@app.route('/tracked/<int:tracked_id>/run-now', methods=['POST'])
def run_tracked_now(tracked_id):
    tracked = _owned_tracked(tracked_id)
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


def security_warning(host=None):
    """With no accounts the app is open; say so when it can be reached from elsewhere."""
    host = host if host is not None else server_settings()['host']
    if host in LOOPBACK_HOSTS:
        return None
    with app.app_context():
        if _auth_enabled():
            return None
    return (f'WARNING: listening on {host} with no accounts and REQUIRE_LOGIN unset; anyone who can reach '
            'this port can run analyses and see every report. Create an account: python manage.py create-user EMAIL')


def should_start_scheduler(debug, environ=os.environ):
    """The debug reloader runs this file in a watcher process and a child process; only the
    child (marked by WERKZEUG_RUN_MAIN) should run the scheduler, or crawls happen twice."""
    return not debug or environ.get('WERKZEUG_RUN_MAIN') == 'true'


# ---- account management (used by manage.py; needs an app context)

class AccountError(ValueError):
    """A request the account commands refuse, with a message fit to show."""


def create_user(email, password):
    """Adds an account. The first one also takes over everything made while the app was open and
    single-user, so existing tracked URLs, history and reports are not orphaned."""
    email = normalize_email(email)
    if '@' not in email or ' ' in email or len(email) > 255:
        raise AccountError('That does not look like an email address.')
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AccountError(f'Use a password of at least {MIN_PASSWORD_LENGTH} characters.')
    if User.query.filter_by(email=email).first():
        raise AccountError(f'{email} already has an account.')
    is_first = db.session.query(User.id).first() is None
    user = User(email=email, password_hash=generate_password_hash(password))
    db.session.add(user)
    db.session.flush()
    claimed = 0
    if is_first:
        for model in (Website, TrackedUrl, Job):
            claimed += model.query.filter(model.user_id.is_(None)).update({'user_id': user.id}, synchronize_session=False)
    db.session.commit()
    return user, claimed


def set_user_password(email, password):
    user = User.query.filter_by(email=normalize_email(email)).first()
    if not user:
        raise AccountError(f'No account for {email}.')
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AccountError(f'Use a password of at least {MIN_PASSWORD_LENGTH} characters.')
    user.password_hash = generate_password_hash(password)
    user.session_token = secrets.token_hex(16)  # signs the account out everywhere
    PasswordReset.query.filter(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None)) \
        .update({'used_at': _utcnow()}, synchronize_session=False)
    db.session.commit()


def delete_user(email):
    """Removes the account and everything it owns. Returns how many analyses were deleted."""
    user = User.query.filter_by(email=normalize_email(email)).first()
    if not user:
        raise AccountError(f'No account for {email}.')
    owned = db.session.query(Website.id).filter(Website.user_id == user.id)
    for child in (SlowResource, Check, Recommendation):
        child.query.filter(child.website_id.in_(owned)).delete(synchronize_session=False)
    analyses = Website.query.filter(Website.user_id == user.id).delete(synchronize_session=False)
    TrackedUrl.query.filter(TrackedUrl.user_id == user.id).delete(synchronize_session=False)
    Job.query.filter(Job.user_id == user.id).delete(synchronize_session=False)
    PasswordReset.query.filter(PasswordReset.user_id == user.id).delete(synchronize_session=False)
    db.session.delete(user)
    db.session.commit()
    return analyses


def _use_stored_secret_key():
    """Sessions need a key that survives restarts. APP_SECRET_KEY wins; otherwise a random one is
    generated once and kept in the database."""
    if os.environ.get('APP_SECRET_KEY'):
        return
    setting = db.session.get(AppSetting, 'secret_key')
    if setting is None:
        try:
            db.session.add(AppSetting(key='secret_key', value=secrets.token_hex(32)))
            db.session.commit()
        except IntegrityError:  # another process starting at the same moment stored one first
            db.session.rollback()
        setting = db.session.get(AppSetting, 'secret_key')
    app.secret_key = setting.value


def _run_migrations():
    """Brings the schema to the latest Alembic revision (see migrations/). A database with no
    alembic_version table yet — every install from before Alembic existed, and every brand new
    one — is stamped at BASELINE_REVISION first, since create_all()/_add_missing_columns()/
    _make_tracked_urls_unique_per_user() above already brought it to exactly that schema; any
    revision added after baseline is then applied for real, the same as on a database that was
    already being tracked.

    Calls `alembic.command` directly rather than flask_migrate's own stamp()/upgrade(): those
    wrap every error (including a race against another process, which prepare_database() below
    is built to tolerate) in a bare sys.exit(1), which is right for a CLI but would take the
    whole server down here."""
    config = migrate.get_config()
    if not sa_inspect(db.engine).has_table('alembic_version'):
        alembic_command.stamp(config, BASELINE_REVISION)
    alembic_command.upgrade(config, 'head')


def prepare_database():
    """Creates and upgrades the schema. Safe to run in several processes starting together: a step
    another process has just done is tolerated rather than failing the start."""
    with app.app_context():
        for step in (db.create_all, lambda: _add_missing_columns(db.engine),
                     lambda: _make_tracked_urls_unique_per_user(db.engine), _run_migrations):
            try:
                step()
            except (OperationalError, IntegrityError, ProgrammingError) as exc:
                message = str(exc).lower()
                if not any(phrase in message for phrase in
                           ('already exists', 'no such table', 'duplicate', 'unique constraint')):
                    raise
                app.logger.info('Schema step already done by another process: %s', exc)
        _use_stored_secret_key()
        _fail_stalled_jobs()  # whatever a previous run of the server left half done
        _prune_old_data()


def start_scheduler():
    scheduler = BackgroundScheduler()
    scheduler.add_job(_run_due_scheduled_crawls, 'interval', minutes=60)
    scheduler.add_job(_run_prune, 'interval', hours=24)
    scheduler.add_job(_run_fail_stalled, 'interval', minutes=5)
    if BACKUP_DIR:
        scheduler.add_job(_run_backup, 'interval', hours=6, next_run_time=datetime.now(UTC))
    scheduler.start()
    return scheduler


def main():
    prepare_database()

    settings = server_settings()
    if settings['warning']:
        print(settings['warning'])
    if security_warning(settings['host']):
        print(security_warning(settings['host']))
    app.debug = settings['debug']

    if should_start_scheduler(settings['debug']):
        start_scheduler()

    app.run(debug=settings['debug'], host=settings['host'], port=settings['port'])


if __name__ == '__main__':
    main()
