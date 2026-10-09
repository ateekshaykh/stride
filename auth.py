"""Sign in, sign out, forgotten and changed passwords."""
import hashlib
import secrets
from datetime import timedelta

from flask import Blueprint, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

import config
import mail
from accounts import _auth_enabled, _current_user, _is_authenticated, _signed_in_as, normalize_email
from core import app, db
from models import PasswordReset, User, _utcnow, limiter

auth = Blueprint('auth', __name__)

# Checked against when the email is unknown, so a wrong email takes as long to reject as a wrong password.
_DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_hex(8))


def _safe_next(target):
    # Only paths on this site, never an absolute or protocol-relative address.
    if isinstance(target, str) and target.startswith('/') and not target.startswith('//') and '\\' not in target:
        return target
    return '/'


def _login_page(error=None, status=200, target='/', email=''):
    response = app.make_response(render_template('login.html', error=error, next=target, email=email))
    response.status_code = status
    return response


@auth.route('/login', methods=['GET'])
def login_page():
    if _is_authenticated() and _auth_enabled():
        return redirect(_safe_next(request.args.get('next')))
    return _login_page(target=_safe_next(request.args.get('next')))


@auth.route('/login', methods=['POST'])
def login():
    target = _safe_next(request.form.get('next'))
    email = normalize_email(request.form.get('email'))
    password = request.form.get('password', '')
    # Both an account's attempts and a client's attempts are limited, so guessing one account from
    # many addresses, or many accounts from one address, is slowed alike.
    waits = [limiter.hit(f'login-acct:{email}', config.LOGIN_ATTEMPTS_PER_15_MIN, 900),
             limiter.hit(f'login-ip:{request.remote_addr}', config.LOGIN_ATTEMPTS_PER_15_MIN * 3, 900)]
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


@auth.route('/logout', methods=['POST'])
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
                                 expires_at=_utcnow() + timedelta(minutes=config.PASSWORD_RESET_MINUTES)))
    db.session.commit()
    return token


def _valid_password_reset(token):
    reset = PasswordReset.query.filter_by(token_hash=_hash_reset_token(token)).first()
    if reset is None or reset.used_at is not None or reset.expires_at < _utcnow():
        return None
    return reset


def _forgot_page(error=None, sent=False, email='', status=200):
    response = app.make_response(render_template('forgot.html', error=error, sent=sent, email=email,
                                                  minutes=config.PASSWORD_RESET_MINUTES))
    response.status_code = status
    return response


@auth.route('/forgot', methods=['GET'])
def forgot_password_page():
    if _is_authenticated() and _auth_enabled():
        return redirect('/')
    return _forgot_page()


@auth.route('/forgot', methods=['POST'])
def forgot_password():
    email = normalize_email(request.form.get('email'))
    # Both the account and the client's address are limited, same as sign-in, so this cannot be
    # used to spam one account with links or to probe many addresses quickly.
    waits = [limiter.hit(f'forgot-acct:{email}', config.LOGIN_ATTEMPTS_PER_15_MIN, 900),
             limiter.hit(f'forgot-ip:{request.remote_addr}', config.LOGIN_ATTEMPTS_PER_15_MIN * 3, 900)]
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
               f'{config.PASSWORD_RESET_MINUTES} minutes:\n\n{link}\n\nIf you did not ask for this, ignore this email.')
        try:
            mail.send(user.email, 'Reset your password', body)
        except Exception:
            app.logger.exception('Sending a password reset email to %s failed', user.email)
    # Same response whether or not the address has an account, so this page cannot be used to
    # find out who does.
    return _forgot_page(sent=True, email=email)


@auth.route('/reset/<token>', methods=['GET'])
def reset_password_page(token):
    valid = _valid_password_reset(token) is not None
    return render_template('reset.html', token=token, valid=valid, error=None, min_length=config.MIN_PASSWORD_LENGTH)


@auth.route('/reset/<token>', methods=['POST'])
def reset_password(token):
    reset = _valid_password_reset(token)
    if reset is None:
        return render_template('reset.html', token=token, valid=False, error=None,
                               min_length=config.MIN_PASSWORD_LENGTH), 400

    def page(error, status):
        response = app.make_response(render_template('reset.html', token=token, valid=True, error=error,
                                                      min_length=config.MIN_PASSWORD_LENGTH))
        response.status_code = status
        return response

    new = request.form.get('new', '')
    if len(new) < config.MIN_PASSWORD_LENGTH:
        return page(f'Use at least {config.MIN_PASSWORD_LENGTH} characters.', 400)
    if new != request.form.get('confirm', ''):
        return page('The two passwords do not match.', 400)
    user = db.session.get(User, reset.user_id)
    user.password_hash = generate_password_hash(new)
    user.session_token = secrets.token_hex(16)  # every other signed-in device is signed out
    reset.used_at = _utcnow()
    db.session.commit()
    _signed_in_as(user)
    return redirect('/account')


@auth.route('/account', methods=['GET'])
def account_page():
    user = _current_user()
    if user is None:
        return redirect('/')  # no accounts yet (open mode); nothing to manage
    return render_template('account.html', email=user.email, message=None, error=None,
                           min_length=config.MIN_PASSWORD_LENGTH)


@auth.route('/account/password', methods=['POST'])
def change_password():
    user = _current_user()
    if user is None:
        return redirect('/')

    def page(error=None, message=None, status=200):
        response = app.make_response(render_template('account.html', email=user.email, message=message,
                                                     error=error, min_length=config.MIN_PASSWORD_LENGTH))
        response.status_code = status
        return response

    if limiter.hit(f'login-acct:{user.email}', config.LOGIN_ATTEMPTS_PER_15_MIN, 900) is not None:
        return page('Too many attempts. Try again in a few minutes.', status=429)
    if not check_password_hash(user.password_hash, request.form.get('current', '')):
        return page('The current password is not right.', status=401)
    new = request.form.get('new', '')
    if len(new) < config.MIN_PASSWORD_LENGTH:
        return page(f'Use at least {config.MIN_PASSWORD_LENGTH} characters.', status=400)
    if new != request.form.get('confirm', ''):
        return page('The two new passwords do not match.', status=400)
    user.password_hash = generate_password_hash(new)
    user.session_token = secrets.token_hex(16)  # every other signed-in device is signed out
    db.session.commit()
    _signed_in_as(user)
    return page(message='Password changed. Your other devices were signed out.')
