"""The Security page: which devices are signed in (and signing one out), and two-factor sign-in."""
from flask import Blueprint, redirect, render_template, request, session
from werkzeug.security import check_password_hash

import config
import totp
from accounts import (
    _current_user,
    current_session_id,
    describe_device,
    end_session,
    issue_recovery_codes,
    recovery_codes_left,
    revoke_sessions,
    turn_off_two_factor,
    two_factor_enabled,
    verify_second_factor,
)
from core import app, db
from models import LoginSession, limiter

account_security = Blueprint('account_security', __name__)

ISSUER = 'Website Performance Analyzer'


def _when(moment):
    return f'{moment:%Y-%m-%d %H:%M} UTC' if moment else 'never'


def _security_page(user, error=None, message=None, status=200):
    current = current_session_id()
    rows = LoginSession.query.filter_by(user_id=user.id).order_by(LoginSession.last_seen_at.desc()).all()
    sessions = [{'id': row.id, 'device': describe_device(row.user_agent), 'current': row.id == current,
                 'created': _when(row.created_at), 'last_seen': _when(row.last_seen_at)} for row in rows]
    response = app.make_response(render_template(
        'security.html', email=user.email, error=error, message=message, sessions=sessions,
        two_factor=two_factor_enabled(user), codes_left=recovery_codes_left(user)))
    response.status_code = status
    return response


def _password_attempt_refused(user):
    """An error for the page if too many password tries were made or this one is wrong, otherwise None.
    Shares the sign-in budget, so these forms cannot be used to guess the password more freely than the login can."""
    if limiter.hit(f'login-acct:{user.email}', config.LOGIN_ATTEMPTS_PER_15_MIN, 900) is not None:
        return 'Too many attempts. Try again in a few minutes.', 429
    if not check_password_hash(user.password_hash, request.form.get('current', '')):
        return 'The password is not right.', 401
    return None


def _code_attempt_refused(user):
    """Same for the authenticator code (or a recovery code) that some of these forms also ask for."""
    if limiter.hit(f'totp-acct:{user.id}', config.LOGIN_ATTEMPTS_PER_15_MIN, 900) is not None:
        return 'Too many attempts. Try again in a few minutes.', 429
    if not verify_second_factor(user, request.form.get('code', '')):
        return 'That code is not right, or it was already used.', 401
    return None


@account_security.route('/account/security', methods=['GET'])
def security_page():
    user = _current_user()
    if user is None:
        return redirect('/')
    return _security_page(user)


@account_security.route('/account/sessions/<int:session_id>/revoke', methods=['POST'])
def revoke_session(session_id):
    user = _current_user()
    if user is None:
        return redirect('/')
    if session_id == current_session_id():
        return _security_page(user, 'That is this device. Use Sign out on the account page instead.', status=400)
    if not end_session(session_id, user.id):
        return _security_page(user, 'That device was already signed out.', status=404)
    return _security_page(user, message='That device was signed out.')


@account_security.route('/account/sessions/revoke-others', methods=['POST'])
def revoke_other_sessions():
    user = _current_user()
    if user is None:
        return redirect('/')
    count = revoke_sessions(user.id, keep=current_session_id())
    return _security_page(user, message=f'Signed out {count} other device{"" if count == 1 else "s"}.')


# ---- two-factor sign-in

@account_security.route('/account/2fa/start', methods=['POST'])
def start_two_factor():
    user = _current_user()
    if user is None:
        return redirect('/')
    if two_factor_enabled(user):
        return _security_page(user, 'Two-factor sign-in is already on.', status=400)
    refused = _password_attempt_refused(user)
    if refused:
        return _security_page(user, error=refused[0], status=refused[1])
    session.pop('totp_setup', None)  # a fresh key every time setup is started
    return _setup_page(user)


def _setup_page(user, error=None, status=200):
    # Kept in the signed cookie until the first code proves the app has it; nothing is saved before that.
    secret = session.get('totp_setup') or totp.new_secret()
    session['totp_setup'] = secret
    response = app.make_response(render_template(
        'twofactor_setup.html', error=error, key=' '.join(secret[i:i + 4] for i in range(0, len(secret), 4)),
        uri=totp.provisioning_uri(secret, user.email, ISSUER)))
    response.status_code = status
    return response


@account_security.route('/account/2fa/enable', methods=['POST'])
def enable_two_factor():
    user = _current_user()
    if user is None:
        return redirect('/')
    if two_factor_enabled(user):
        return _security_page(user, 'Two-factor sign-in is already on.', status=400)
    secret = session.get('totp_setup')
    if not secret:
        return _security_page(user, 'Start the setup again.', status=400)
    if limiter.hit(f'totp-acct:{user.id}', config.LOGIN_ATTEMPTS_PER_15_MIN, 900) is not None:
        return _setup_page(user, 'Too many attempts. Try again in a few minutes.', 429)
    step = totp.verify(secret, request.form.get('code', ''))
    if step is None:
        return _setup_page(user, 'That code is not right. Check the app, and that your phone shows the right time.',
                           401)
    user.totp_secret = secret
    user.totp_last_step = step
    db.session.commit()
    session.pop('totp_setup', None)
    # The point is to make a stolen password or session worthless, so every other device signs in again.
    revoke_sessions(user.id, keep=current_session_id())
    return render_template('recovery_codes.html', codes=issue_recovery_codes(user),
                           message='Two-factor sign-in is on. Your other devices were signed out.')


@account_security.route('/account/2fa/disable', methods=['POST'])
def disable_two_factor():
    user = _current_user()
    if user is None:
        return redirect('/')
    if not two_factor_enabled(user):
        return _security_page(user, 'Two-factor sign-in is not on.', status=400)
    refused = _password_attempt_refused(user) or _code_attempt_refused(user)
    if refused:
        return _security_page(user, error=refused[0], status=refused[1])
    turn_off_two_factor(user)
    return _security_page(user, message='Two-factor sign-in is off.')


@account_security.route('/account/2fa/recovery-codes', methods=['POST'])
def new_recovery_codes():
    user = _current_user()
    if user is None:
        return redirect('/')
    if not two_factor_enabled(user):
        return _security_page(user, 'Two-factor sign-in is not on.', status=400)
    refused = _password_attempt_refused(user) or _code_attempt_refused(user)
    if refused:
        return _security_page(user, error=refused[0], status=refused[1])
    return render_template('recovery_codes.html', codes=issue_recovery_codes(user),
                           message='Your old recovery codes no longer work.')
