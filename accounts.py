"""Who is signed in, and creating, re-passwording and deleting accounts (used by the sign-in pages and manage.py)."""
import hmac
import json
import secrets

from flask import has_request_context, request, session
from werkzeug.security import generate_password_hash

import config
import mail
from core import db
from models import (
    Check,
    Job,
    PasswordReset,
    RateHit,
    Recommendation,
    SignupRequest,
    SlowResource,
    TrackedUrl,
    User,
    Website,
    _utcnow,
)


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


def _auth_enabled():
    # Open sign-up means strangers can reach the app, so it is never left open to people with no account.
    return config.REQUIRE_LOGIN or config.OPEN_SIGNUP or db.session.query(User.id).first() is not None


def signup_available():
    """Whether the sign-up page can work: it is switched on, and email can go out to confirm addresses."""
    return config.OPEN_SIGNUP and mail.is_configured()


def _is_authenticated():
    return not _auth_enabled() or _current_user() is not None


def normalize_email(email):
    return (email or '').strip().lower()


def _signed_in_as(user):
    session.clear()  # a fresh session, so nothing from before the login carries over
    session['uid'] = user.id
    session['sv'] = user.session_token
    session.permanent = True


# ---- account management (used by manage.py; needs an app context)

class AccountError(ValueError):
    """A request the account commands refuse, with a message fit to show."""


def create_user(email, password):
    """Adds an account. The first one also takes over everything made while the app was open and
    single-user, so existing tracked URLs, history and reports are not orphaned."""
    email = normalize_email(email)
    if '@' not in email or ' ' in email or len(email) > 255:
        raise AccountError('That does not look like an email address.')
    if len(password) < config.MIN_PASSWORD_LENGTH:
        raise AccountError(f'Use a password of at least {config.MIN_PASSWORD_LENGTH} characters.')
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
    if len(password) < config.MIN_PASSWORD_LENGTH:
        raise AccountError(f'Use a password of at least {config.MIN_PASSWORD_LENGTH} characters.')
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
    return delete_account(user)


def would_leave_the_app_open(user):
    """Whether deleting this account would leave no account at all while nothing else requires a login, which
    turns the app back into the open single-user one that anyone who reaches it can use."""
    others = db.session.query(User.id).filter(User.id != user.id).first()
    return others is None and not (config.REQUIRE_LOGIN or config.OPEN_SIGNUP)


def delete_account(user):
    """Removes this account and everything it owns, including the reports it shared (their links stop
    working). Returns how many analyses were deleted."""
    owned = db.session.query(Website.id).filter(Website.user_id == user.id)
    for child in (SlowResource, Check, Recommendation):
        child.query.filter(child.website_id.in_(owned)).delete(synchronize_session=False)
    analyses = Website.query.filter(Website.user_id == user.id).delete(synchronize_session=False)
    TrackedUrl.query.filter(TrackedUrl.user_id == user.id).delete(synchronize_session=False)
    Job.query.filter(Job.user_id == user.id).delete(synchronize_session=False)
    PasswordReset.query.filter(PasswordReset.user_id == user.id).delete(synchronize_session=False)
    SignupRequest.query.filter(SignupRequest.email == user.email).delete(synchronize_session=False)
    # Rate-limit counters are keyed by account number, which a later account may reuse.
    db.session.execute(RateHit.delete().where(RateHit.c.key.like(f'%:user{user.id}')))
    db.session.delete(user)
    db.session.commit()
    return analyses


def _iso(moment):
    return moment.isoformat() if moment else None


def export_account(user):
    """Everything this app holds about one account, as plain data: the account itself (never its password hash
    or session token), every saved analysis with its checks and recommendations, tracked URLs and reports."""
    analyses = []
    for site in Website.query.filter_by(user_id=user.id).order_by(Website.id):
        analyses.append({
            'url': site.url,
            'analyzedAt': _iso(site.created_at),
            'loadTime': site.load_time,
            'ttfb': site.ttfb,
            'pageWeight': site.page_weight,
            'totalWeight': site.total_weight,
            'requestCount': site.request_count,
            'cacheControl': site.cache_control,
            'contentEncoding': site.content_encoding,
            'etag': site.etag,
            'lcp': site.lcp,
            'cls': site.cls,
            'inp': site.inp,
            'pagespeedScore': site.pagespeed_score,
            'pagespeedFieldLcp': site.pagespeed_field_lcp,
            'pagespeedFieldCls': site.pagespeed_field_cls,
            'pagespeedFieldInp': site.pagespeed_field_inp,
            'seoScore': site.seo_score,
            'geoScore': site.geo_score,
            'reportId': site.report_id,
            'slowResources': [{'url': r.url, 'loadTime': r.load_time} for r in site.slow_resources],
            'checks': [{'category': c.category, 'id': c.check_id, 'label': c.label, 'status': c.status,
                        'detail': c.detail} for c in site.checks],
            'recommendations': [{'priority': r.priority, 'issue': r.issue, 'impact': r.impact, 'fix': r.fix}
                                for r in site.recommendations],
        })
    tracked = [{'url': t.url, 'frequency': t.frequency, 'webhookUrl': t.webhook_url,
                'lastRunAt': _iso(t.last_run_at), 'lastStatus': t.last_status, 'lastError': t.last_error,
                'createdAt': _iso(t.created_at)}
               for t in TrackedUrl.query.filter_by(user_id=user.id).order_by(TrackedUrl.id)]
    reports = []
    for job in Job.query.filter_by(user_id=user.id).order_by(Job.id):
        try:
            result = json.loads(job.result_data) if job.result_data else None
        except ValueError:
            result = None
        reports.append({'reportId': job.public_id, 'type': job.job_type, 'url': job.url, 'status': job.status,
                        'error': job.error, 'createdAt': _iso(job.created_at), 'finishedAt': _iso(job.finished_at),
                        'result': result})
    return {
        'exportedAt': _iso(_utcnow()),
        'account': {'email': user.email, 'createdAt': _iso(user.created_at)},
        'analyses': analyses,
        'trackedUrls': tracked,
        'reports': reports,
    }
