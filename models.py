"""The database tables, and the rate-limit table with the limiter that uses it."""
import json
import secrets
from datetime import UTC, datetime

from core import db
from rate_limit import DbRateLimiter, rate_hit_table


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
    a11y_score = db.Column(db.Integer)  # the accessibility audit; None when it could not run, and for older analyses
    user_id = db.Column(db.Integer, index=True)  # the owner; None for data made before accounts existed
    report_id = db.Column(db.String(24))  # the Job report this run came from (that report is pruned sooner)
    created_at = db.Column(db.DateTime, default=_utcnow)
    network_json = db.Column(db.Text)  # what the headless browser downloaded (see browser_metrics); None for older analyses
    problem_json = db.Column(db.Text)  # set when this was not the page asked for, such as a soft 404 (page_problem.py)

    @property
    def problem(self):
        """{'kind', 'by', 'chance', 'message'} when the run saw something other than the page, else None."""
        try:
            value = json.loads(self.problem_json or 'null')
        except ValueError:
            return None
        return value if isinstance(value, dict) else None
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
    # No longer used: sign-in cookies now point at a LoginSession row (one per device). Kept only so an existing
    # database needs no table rebuild.
    session_token = db.Column(db.String(64), nullable=False, default=lambda: secrets.token_hex(16))
    totp_secret = db.Column(db.String(64))  # base32; set once two-factor sign-in is switched on (see totp.py)
    totp_last_step = db.Column(db.Integer)  # the last accepted 30-second step, so a code cannot be used twice
    created_at = db.Column(db.DateTime, default=_utcnow)


class LoginSession(db.Model):
    """One signed-in device. The cookie holds this row's id and a random secret (only its hash is stored), so a
    session can be listed and ended on its own, and ending it takes effect at once."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.DateTime, default=_utcnow)
    last_seen_at = db.Column(db.DateTime, default=_utcnow)
    user_agent = db.Column(db.String(200))  # what the browser called itself, to recognise the device


class RecoveryCode(db.Model):
    """A one-time code that stands in for the authenticator app. Only its hash is stored."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    code_hash = db.Column(db.String(64), nullable=False)
    used_at = db.Column(db.DateTime)


class PasswordReset(db.Model):
    """A "forgot password" link. Only its hash is stored, so reading the database does not hand
    out a working link; it works once, and only until it expires."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, default=_utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime)


class SignupRequest(db.Model):
    """A sign-up waiting for its email link to be followed. The account does not exist until then, so
    nobody can claim an address they do not own, and the password chosen is the one the link carries.
    Only the link's hash is stored, it works once, and only until it expires."""
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), nullable=False, index=True)  # stored lowercase
    password_hash = db.Column(db.String(255), nullable=False)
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
    budget_json = db.Column(db.Text)  # performance limits as JSON, e.g. {"lcp": 2500} (see budgets.py)
    last_run_at = db.Column(db.DateTime)
    last_status = db.Column(db.String(20))  # 'ok' | 'blocked' | 'error' (None before the first run)
    last_error = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=_utcnow)
    __table_args__ = (db.UniqueConstraint('user_id', 'url', name='uq_tracked_user_url'),)


class Competitor(db.Model):
    """A site tracked next to one of an account's tracked URLs, to see where it stands (see competitors.py). It is
    crawled right after that URL, on the same schedule."""
    id = db.Column(db.Integer, primary_key=True)
    tracked_id = db.Column(db.Integer, db.ForeignKey('tracked_url.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, index=True)  # the tracked URL's owner, kept here so deleting an account is one step
    url = db.Column(db.String(255), nullable=False)
    last_run_at = db.Column(db.DateTime)
    last_status = db.Column(db.String(20))  # 'ok' | 'blocked' | 'error' (None before the first run)
    last_error = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=_utcnow)
    __table_args__ = (db.UniqueConstraint('tracked_id', 'url', name='uq_competitor_tracked_url'),)


class CompetitorSnapshot(db.Model):
    """What one crawl of a competitor found: the three scores and the status of each check. Deliberately not a Website
    row, so a competitor never shows up in the account's own history, search or AI answers."""
    id = db.Column(db.Integer, primary_key=True)
    competitor_id = db.Column(db.Integer, db.ForeignKey('competitor.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, index=True)
    created_at = db.Column(db.DateTime, default=_utcnow)
    seo_score = db.Column(db.Integer)
    geo_score = db.Column(db.Integer)
    pagespeed_score = db.Column(db.Integer)
    lcp = db.Column(db.Float)
    load_time = db.Column(db.Float)
    checks_json = db.Column(db.Text)  # [{"id", "label", "status", "category"}, ...]


class VisibilityBrand(db.Model):
    """A brand whose presence in AI answers is tracked (see visibility.py)."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, index=True)
    name = db.Column(db.String(100), nullable=False)
    url = db.Column(db.String(500), nullable=False)
    domain = db.Column(db.String(255), nullable=False)
    aliases = db.Column(db.Text)  # other names, one per line
    enabled = db.Column(db.Boolean, nullable=False, default=True)  # checked weekly
    last_run_at = db.Column(db.DateTime)  # when the latest run started
    last_status = db.Column(db.String(10))  # 'running' | 'ok' | 'failed' (None before the first run)
    created_at = db.Column(db.DateTime, default=_utcnow)


class VisibilityQuestion(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    brand_id = db.Column(db.Integer, db.ForeignKey('visibility_brand.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, index=True)
    text = db.Column(db.String(300), nullable=False)


class VisibilityRun(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    brand_id = db.Column(db.Integer, db.ForeignKey('visibility_brand.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, index=True)
    created_at = db.Column(db.DateTime, default=_utcnow)
    asked = db.Column(db.Integer, nullable=False)
    answered = db.Column(db.Integer, nullable=False)
    mentioned = db.Column(db.Integer, nullable=False, default=0)
    cited = db.Column(db.Integer, nullable=False, default=0)
    names_ok = db.Column(db.Boolean, nullable=False, default=True)  # False: who else was named could not be worked out


class VisibilityAnswer(db.Model):
    """One question of one run, kept as asked and answered, so anyone can check the result."""
    id = db.Column(db.Integer, primary_key=True)
    run_id = db.Column(db.Integer, db.ForeignKey('visibility_run.id'), nullable=False, index=True)
    brand_id = db.Column(db.Integer, db.ForeignKey('visibility_brand.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, index=True)
    question = db.Column(db.String(300), nullable=False)
    model = db.Column(db.String(100))
    answer = db.Column(db.Text)
    error = db.Column(db.Text)
    mentioned = db.Column(db.Boolean, nullable=False, default=False)
    cited = db.Column(db.Boolean, nullable=False, default=False)
    sources_json = db.Column(db.Text)
    others_json = db.Column(db.Text)
    others_roles_json = db.Column(db.Text)  # how the answer treats each of those names (brand_role.py)
    page_json = db.Column(db.Text)  # whether the brand's own site answers the question (page_answers.py)
    role_json = db.Column(db.Text)  # how the answer treats the brand, when it names it (brand_role.py)


class DigestSetting(db.Model):
    """How one account wants its summary of tracked URLs delivered (see digest.py). One row per account."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, unique=True)
    frequency = db.Column(db.String(10), nullable=False, default='off')  # 'off' | 'daily' | 'weekly'
    by_email = db.Column(db.Boolean, nullable=False, default=False)  # to the account's own address
    webhook_url = db.Column(db.String(500))  # a Slack or Discord incoming webhook
    last_sent_at = db.Column(db.DateTime)  # also set when the digest is switched on, so the first one is a period later


# Hits are kept in the database so every process (and a restart) shares one budget.
RateHit = rate_hit_table(db.metadata)
limiter = DbRateLimiter(RateHit, lambda: db.engine)
