"""Sign in, sign out, forgotten and changed passwords."""
import hashlib
import json
import secrets
import time
from datetime import timedelta

from flask import Blueprint, Response, abort, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

import config
import disposable
import limits
import mail
from accounts import (
    _auth_enabled,
    _current_user,
    _is_authenticated,
    _signed_in_as,
    current_session_id,
    delete_account,
    end_session,
    export_account,
    normalize_email,
    revoke_sessions,
    signup_available,
    two_factor_enabled,
    verify_second_factor,
    would_leave_the_app_open,
)
from core import app, db
from models import PasswordReset, SignupRequest, User, _utcnow, limiter

auth = Blueprint('auth', __name__)

# Checked against when the email is unknown, so a wrong email takes as long to reject as a wrong password.
_DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_hex(8))


def _safe_next(target):
    # Only paths on this site, never an absolute or protocol-relative address.
    if isinstance(target, str) and target.startswith('/') and not target.startswith('//') and '\\' not in target:
        return target
    return '/'


def _login_page(error=None, status=200, target='/', email='', notice=None):
    response = app.make_response(render_template('login.html', error=error, notice=notice, next=target, email=email,
                                                signup=signup_available()))
    response.status_code = status
    return response


@auth.route('/login', methods=['GET'])
def login_page():
    if _is_authenticated() and _auth_enabled():
        return redirect(_safe_next(request.args.get('next')))
    notice = None
    if request.args.get('deleted') == '1':
        notice = 'Your account and its data were deleted.'
    elif request.args.get('reset') == '1':
        notice = 'Password changed. Sign in with your new password.'
    return _login_page(target=_safe_next(request.args.get('next')), notice=notice)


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
        if two_factor_enabled(user):
            # The password alone is not enough: nothing is signed in until the second step is done. The
            # (signed) cookie only says which account is waiting, and for how long.
            session.clear()
            session['pending_2fa'] = {'uid': user.id, 'at': time.time(), 'next': target}
            return redirect('/login/2fa')
        _signed_in_as(user)
        return redirect(target)
    return _login_page('That email and password do not match.', 401, target, email)


PENDING_TWO_FACTOR_SECONDS = 300  # how long after the password the code may be entered


def _pending_two_factor():
    """The account that gave the right password and is waiting to give its code, with its details, or (None, None)."""
    pending = session.get('pending_2fa')
    if not isinstance(pending, dict) or time.time() - float(pending.get('at', 0)) > PENDING_TWO_FACTOR_SECONDS:
        return None, None
    user = db.session.get(User, pending.get('uid'))
    return (user, pending) if user is not None and two_factor_enabled(user) else (None, None)


def _two_factor_page(error=None, status=200):
    response = app.make_response(render_template('login_2fa.html', error=error))
    response.status_code = status
    return response


@auth.route('/login/2fa', methods=['GET'])
def login_2fa_page():
    user, _pending = _pending_two_factor()
    if user is None:
        return redirect('/login')
    return _two_factor_page()


@auth.route('/login/2fa', methods=['POST'])
def login_2fa():
    user, pending = _pending_two_factor()
    if user is None:
        return redirect('/login')
    # A six-digit code is easy to guess if tries are free, so both the account and the client are limited.
    waits = [limiter.hit(f'totp-acct:{user.id}', config.LOGIN_ATTEMPTS_PER_15_MIN, 900),
             limiter.hit(f'totp-ip:{request.remote_addr}', config.LOGIN_ATTEMPTS_PER_15_MIN * 3, 900)]
    retry_after = max((w for w in waits if w is not None), default=None)
    if retry_after is not None:
        response = _two_factor_page(
            f'Too many attempts. Try again in about {max(1, round(retry_after / 60))} minute(s).', 429)
        response.headers['Retry-After'] = str(retry_after)
        return response
    if not verify_second_factor(user, request.form.get('code', '')):
        return _two_factor_page('That code is not right, or it was already used.', 401)
    _signed_in_as(user)
    return redirect(_safe_next(pending.get('next')))


@auth.route('/logout', methods=['POST'])
def logout():
    user = _current_user()
    if user is not None:
        end_session(current_session_id(), user.id)  # this device stops working at once, not just in the browser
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
    reset.used_at = _utcnow()
    db.session.commit()
    revoke_sessions(user.id)  # every signed-in device is signed out
    if two_factor_enabled(user):
        # Whoever can read this person's email must not get past the second step by resetting the password.
        return redirect('/login?reset=1')
    _signed_in_as(user)
    return redirect('/account')


@auth.route('/account', methods=['GET'])
def account_page():
    user = _current_user()
    if user is None:
        return redirect('/')  # no accounts yet (open mode); nothing to manage
    return render_template('account.html', email=user.email, message=None, error=None,
                           min_length=config.MIN_PASSWORD_LENGTH, two_factor=two_factor_enabled(user))


@auth.route('/account/password', methods=['POST'])
def change_password():
    user = _current_user()
    if user is None:
        return redirect('/')

    def page(error=None, message=None, status=200):
        response = app.make_response(render_template('account.html', email=user.email, message=message,
                                                     error=error, min_length=config.MIN_PASSWORD_LENGTH,
                                                     two_factor=two_factor_enabled(user)))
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
    db.session.commit()
    revoke_sessions(user.id)  # every other signed-in device is signed out
    _signed_in_as(user)
    return page(message='Password changed. Your other devices were signed out.')


def _account_page(user, error=None, message=None, status=200):
    response = app.make_response(render_template('account.html', email=user.email, message=message, error=error,
                                                  min_length=config.MIN_PASSWORD_LENGTH,
                                                  two_factor=two_factor_enabled(user)))
    response.status_code = status
    return response


@auth.route('/account/export', methods=['GET'])
def export_account_data():
    user = _current_user()
    if user is None:
        return redirect('/')
    limited = limits._rate_limited('export', 5, 1, 'data exports')  # a full export reads everything the account owns
    if limited:
        return limited
    body = json.dumps(export_account(user), indent=2, default=str)
    return Response(body, mimetype='application/json',
                    headers={'Content-Disposition': 'attachment; filename="website-analyzer-account-data.json"'})


@auth.route('/account/delete', methods=['POST'])
def delete_my_account():
    user = _current_user()
    if user is None:
        return redirect('/')
    if limiter.hit(f'login-acct:{user.email}', config.LOGIN_ATTEMPTS_PER_15_MIN, 900) is not None:
        return _account_page(user, 'Too many attempts. Try again in a few minutes.', status=429)
    if not check_password_hash(user.password_hash, request.form.get('current', '')):
        return _account_page(user, 'The password is not right, so nothing was deleted.', status=401)
    if two_factor_enabled(user) and not verify_second_factor(user, request.form.get('code', '')):
        return _account_page(user, 'The authentication code is not right, so nothing was deleted.', status=401)
    if request.form.get('confirm') != 'yes':
        return _account_page(user, 'Tick the box to confirm that you want to delete the account.', status=400)
    if would_leave_the_app_open(user):
        return _account_page(user, 'This is the only account, and deleting it would leave the app open to anyone '
                                   'who can reach it. Create another account first, or set REQUIRE_LOGIN=1.',
                             status=400)
    email = user.email  # the row is gone after this
    delete_account(user)
    session.clear()
    _send_deletion_notice(email)
    return redirect('/login?deleted=1')


def _send_deletion_notice(email):
    """Tells the address the account was deleted, so someone who did not do it themselves (a stolen session
    plus a guessed password) finds out. Best effort: the account is already gone, so a mail problem is only logged."""
    if not mail.is_configured():
        return
    body = (f'The account for {email} was deleted, together with its analyses, reports and tracked URLs.\n\n'
            'If that was you, there is nothing more to do. Backups the app keeps are cleaned of it too; copies the administrator '
            'stored elsewhere may still hold it, and they can tell you more about that.\n\n'
            'If it was not you, someone had your password: contact the administrator.')
    try:
        mail.send(email, 'Your account was deleted', body)
    except Exception:
        app.logger.exception('Sending the account deletion notice to %s failed', email)


# ---- open sign-up: register with an email and password, then follow the link we email

def _signup_page(error=None, sent=False, email='', status=200):
    response = app.make_response(render_template('signup.html', error=error, sent=sent, email=email,
                                                  min_length=config.MIN_PASSWORD_LENGTH,
                                                  available=signup_available(), hours=config.SIGNUP_CONFIRM_HOURS))
    response.status_code = status
    return response


def _create_signup_request(email, password):
    """Replaces any earlier pending sign-up for this address with one carrying this password, and returns the
    one-time token for its link (only the token's hash is stored)."""
    SignupRequest.query.filter(SignupRequest.email == email, SignupRequest.used_at.is_(None)) \
        .update({'used_at': _utcnow()}, synchronize_session=False)
    token = secrets.token_urlsafe(32)
    db.session.add(SignupRequest(email=email, password_hash=generate_password_hash(password),
                                 token_hash=_hash_reset_token(token),
                                 expires_at=_utcnow() + timedelta(hours=config.SIGNUP_CONFIRM_HOURS)))
    db.session.commit()
    return token


def _valid_signup_request(token):
    pending = SignupRequest.query.filter_by(token_hash=_hash_reset_token(token)).first()
    if pending is None or pending.used_at is not None or pending.expires_at < _utcnow():
        return None
    return pending


def _looks_like_an_email(email):
    return '@' in email and ' ' not in email and len(email) <= 255


@auth.route('/signup', methods=['GET'])
def signup_page():
    if not config.OPEN_SIGNUP:
        abort(404)
    if _is_authenticated() and _auth_enabled():
        return redirect('/')
    return _signup_page()


@auth.route('/signup', methods=['POST'])
def signup():
    if not config.OPEN_SIGNUP:
        abort(404)
    email = normalize_email(request.form.get('email'))
    password = request.form.get('password', '')
    if not signup_available():
        # Without email there is no way to confirm an address, and an unconfirmed account would let anyone
        # spend the API budget under any name, so nothing is created.
        return _signup_page('Sign-up needs email to confirm addresses and is not set up here. '
                            'Ask an administrator.', email=email, status=503)
    # Limited per client and per address, so this cannot be used to create accounts in bulk or to fill
    # someone's inbox with links. (Behind a reverse proxy set TRUSTED_PROXY_COUNT, or every visitor shares
    # the proxy's address and one budget.)
    waits = [limiter.hit(f'signup-ip:{request.remote_addr}', config.SIGNUP_LIMIT_PER_HOUR, 3600),
             limiter.hit(f'signup-addr:{email}', 3, 3600)]
    retry_after = max((w for w in waits if w is not None), default=None)
    if retry_after is not None:
        response = _signup_page(f'Too many attempts. Try again in about {max(1, round(retry_after / 60))} minute(s).',
                                email=email, status=429)
        response.headers['Retry-After'] = str(retry_after)
        return response
    if not _looks_like_an_email(email):
        return _signup_page('That does not look like an email address.', email=email, status=400)
    if request.form.get('agree') != '1':
        return _signup_page('Please agree to the terms of service and the privacy policy to create an account.',
                            email=email, status=400)
    if disposable.is_disposable(email):
        return _signup_page('Please use a permanent email address: temporary-mail services cannot be used to sign up.',
                            email=email, status=400)
    if len(password) < config.MIN_PASSWORD_LENGTH:
        return _signup_page(f'Use a password of at least {config.MIN_PASSWORD_LENGTH} characters.', email=email,
                            status=400)
    if password != request.form.get('confirm', ''):
        return _signup_page('The two passwords do not match.', email=email, status=400)

    if User.query.filter_by(email=email).first() is None:
        token = _create_signup_request(email, password)
        link = f"{request.url_root.rstrip('/')}/signup/confirm/{token}"
        body = (f'Open this link to finish creating your account for {email}. It works once, and only for '
                f'{config.SIGNUP_CONFIRM_HOURS} hours:\n\n{link}\n\nIf you did not ask for this, ignore this email; '
                'no account is created unless the link is opened.')
        try:
            mail.send(email, 'Confirm your email address', body)
        except Exception:
            app.logger.exception('Sending a sign-up confirmation email to %s failed', email)
    # Same response whether or not the address already has an account, so this page cannot be used to
    # find out who does.
    return _signup_page(sent=True, email=email)


@auth.route('/signup/confirm/<token>', methods=['GET'])
def signup_confirm_page(token):
    # Opening the link only shows a button: email scanners that fetch links in advance must not be able to
    # use up the link, or create the account, on the person's behalf.
    if not config.OPEN_SIGNUP:
        abort(404)
    pending = _valid_signup_request(token)
    return render_template('confirm.html', token=token, valid=pending is not None,
                           email=pending.email if pending else None)


@auth.route('/signup/confirm/<token>', methods=['POST'])
def signup_confirm(token):
    if not config.OPEN_SIGNUP:
        abort(404)
    pending = _valid_signup_request(token)
    if pending is None:
        return render_template('confirm.html', token=token, valid=False, email=None), 400
    if User.query.filter_by(email=pending.email).first() is not None:
        pending.used_at = _utcnow()
        db.session.commit()
        return render_template('confirm.html', token=token, valid=False, email=None), 400
    # Never claims the data made while the app was single-user: only the first account made from the
    # command line (manage.py create-user) takes that over.
    user = User(email=pending.email, password_hash=pending.password_hash)
    db.session.add(user)
    pending.used_at = _utcnow()
    db.session.commit()
    _signed_in_as(user)
    return redirect('/')
