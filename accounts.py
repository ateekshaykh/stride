"""Who is signed in, and creating, re-passwording and deleting accounts (used by the sign-in pages and manage.py)."""
import hmac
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
    owned = db.session.query(Website.id).filter(Website.user_id == user.id)
    for child in (SlowResource, Check, Recommendation):
        child.query.filter(child.website_id.in_(owned)).delete(synchronize_session=False)
    analyses = Website.query.filter(Website.user_id == user.id).delete(synchronize_session=False)
    TrackedUrl.query.filter(TrackedUrl.user_id == user.id).delete(synchronize_session=False)
    Job.query.filter(Job.user_id == user.id).delete(synchronize_session=False)
    PasswordReset.query.filter(PasswordReset.user_id == user.id).delete(synchronize_session=False)
    SignupRequest.query.filter(SignupRequest.email == user.email).delete(synchronize_session=False)
    db.session.delete(user)
    db.session.commit()
    return analyses
