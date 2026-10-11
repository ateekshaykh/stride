"""Signed-in devices (listing and ending them) and two-factor sign-in."""
import base64
import re
from datetime import timedelta

import pytest

import totp

PASSWORD = 'correct horse battery'
CHROME = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'
PHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile Safari/604.1'


def make_user(app_ctx, email='alice@example.com'):
    return app_ctx.create_user(email, PASSWORD)[0]


def sign_in(app_ctx, email='alice@example.com', agent=CHROME):
    client = app_ctx.app.test_client()
    response = client.post('/login', data={'email': email, 'password': PASSWORD}, headers={'User-Agent': agent})
    assert response.status_code == 302
    return client


def signed_in(client):
    return client.get('/tracked').status_code == 200


def enable_two_factor(app_ctx, user):
    """Switches two-factor on directly, returning the secret and the recovery codes."""
    secret = totp.new_secret()
    user.totp_secret = secret
    app_ctx.db.session.commit()
    return secret, app_ctx.issue_recovery_codes(user)


def code_for(secret, steps_ahead=0):
    return totp._code_for_step(secret, totp.current_step() + steps_ahead)


# ---- the code itself

def test_the_code_matches_the_rfc_6238_test_vector():
    secret = base64.b32encode(b'12345678901234567890').decode()
    assert totp.code_now(secret, now=59) == '287082'  # 94287082 in the RFC, last six digits
    assert totp.code_now(secret, now=1111111109) == '081804'


def test_a_code_is_accepted_a_step_either_side_but_not_further():
    secret = totp.new_secret()
    now = 1_000_000_000
    for ahead, ok in ((-2, False), (-1, True), (0, True), (1, True), (2, False)):
        code = totp._code_for_step(secret, totp.current_step(now) + ahead)
        assert (totp.verify(secret, code, now=now) is not None) is ok, ahead


def test_a_code_cannot_be_used_twice_or_after_a_later_one():
    secret, now = totp.new_secret(), 1_000_000_000
    step = totp.verify(secret, totp.code_now(secret, now), now=now)
    assert totp.verify(secret, totp.code_now(secret, now), last_step=step, now=now) is None
    earlier = totp._code_for_step(secret, step - 1)
    assert totp.verify(secret, earlier, last_step=step, now=now) is None


@pytest.mark.parametrize('bad', ['', '12345', '1234567', 'abcdef', None])
def test_codes_of_the_wrong_shape_are_refused(bad):
    assert totp.verify(totp.new_secret(), bad) is None


def test_spaces_in_a_typed_code_are_ignored():
    secret = totp.new_secret()
    code = totp.code_now(secret)
    assert totp.verify(secret, f'{code[:3]} {code[3:]}') is not None


def test_recovery_codes_are_distinct_and_matched_loosely():
    codes = totp.new_recovery_codes()
    assert len(set(codes)) == 8 and all(re.fullmatch(r'[a-z2-9]{5}-[a-z2-9]{5}', c) for c in codes)
    assert totp.hash_recovery_code(codes[0].upper()) == totp.hash_recovery_code(codes[0].replace('-', ' '))


def test_the_provisioning_address_names_the_account_and_issuer():
    uri = totp.provisioning_uri('ABCDEFGH', 'a@b.example', 'My App')
    assert uri.startswith('otpauth://totp/My%20App%3Aa%40b.example?secret=ABCDEFGH&issuer=My%20App')


# ---- devices

def test_each_sign_in_is_its_own_session_with_the_device_named(app_ctx):
    make_user(app_ctx)
    laptop, phone = sign_in(app_ctx), sign_in(app_ctx, agent=PHONE)
    page = laptop.get('/account/security').get_data(as_text=True)
    assert 'Chrome on Windows' in page and 'Safari on iOS' in page and 'This device' in page
    assert app_ctx.LoginSession.query.count() == 2
    assert signed_in(laptop) and signed_in(phone)


def test_the_secret_in_the_cookie_is_stored_only_as_a_hash(app_ctx):
    make_user(app_ctx)
    client = sign_in(app_ctx)
    with client.session_transaction() as flask_session:
        secret = flask_session['sv']
    assert app_ctx.LoginSession.query.one().token_hash != secret


def test_ending_another_device_signs_it_out_at_once_and_keeps_this_one(app_ctx):
    make_user(app_ctx)
    laptop, phone = sign_in(app_ctx), sign_in(app_ctx, agent=PHONE)
    other_id = next(s.id for s in app_ctx.LoginSession.query if s.user_agent == PHONE)
    assert laptop.post(f'/account/sessions/{other_id}/revoke').status_code == 200
    assert not signed_in(phone) and signed_in(laptop)


def test_this_device_cannot_be_ended_from_the_list(app_ctx):
    make_user(app_ctx)
    laptop = sign_in(app_ctx)
    this_id = app_ctx.LoginSession.query.one().id
    assert laptop.post(f'/account/sessions/{this_id}/revoke').status_code == 400
    assert signed_in(laptop)


def test_nobody_can_end_someone_elses_session(app_ctx):
    make_user(app_ctx), make_user(app_ctx, 'bob@example.com')
    alice, bob = sign_in(app_ctx), sign_in(app_ctx, 'bob@example.com')
    bobs = app_ctx.LoginSession.query.filter_by(user_id=app_ctx.User.query.filter_by(email='bob@example.com').one().id).one()
    assert alice.post(f'/account/sessions/{bobs.id}/revoke').status_code == 404
    assert signed_in(bob)


def test_sign_out_all_other_devices(app_ctx):
    make_user(app_ctx)
    laptop, phone, tablet = sign_in(app_ctx), sign_in(app_ctx, agent=PHONE), sign_in(app_ctx)
    response = laptop.post('/account/sessions/revoke-others')
    assert b'Signed out 2 other devices' in response.data
    assert signed_in(laptop) and not signed_in(phone) and not signed_in(tablet)


def test_signing_out_ends_the_session_not_just_the_cookie(app_ctx):
    make_user(app_ctx)
    laptop = sign_in(app_ctx)
    stolen = laptop.get_cookie('session')
    laptop.post('/logout')
    assert app_ctx.LoginSession.query.count() == 0
    thief = app_ctx.app.test_client()
    thief.set_cookie('session', stolen.value)
    assert not signed_in(thief)  # the copied cookie is worthless once the session is ended


def test_a_session_idle_for_longer_than_a_cookie_lasts_is_refused(app_ctx):
    make_user(app_ctx)
    laptop = sign_in(app_ctx)
    row = app_ctx.LoginSession.query.one()
    row.last_seen_at = app_ctx._utcnow() - timedelta(days=app_ctx.config.SESSION_DAYS + 1)
    app_ctx.db.session.commit()
    assert not signed_in(laptop)
    assert app_ctx.LoginSession.query.count() == 0


def test_last_seen_is_refreshed_but_not_on_every_request(app_ctx):
    make_user(app_ctx)
    laptop = sign_in(app_ctx)
    row = app_ctx.LoginSession.query.one()
    recent = app_ctx._utcnow() - timedelta(minutes=1)
    row.last_seen_at = recent
    app_ctx.db.session.commit()
    laptop.get('/tracked')
    assert app_ctx.db.session.get(app_ctx.LoginSession, row.id).last_seen_at == recent  # too soon to rewrite
    row.last_seen_at = app_ctx._utcnow() - timedelta(minutes=10)
    app_ctx.db.session.commit()
    laptop.get('/tracked')
    assert app_ctx.db.session.get(app_ctx.LoginSession, row.id).last_seen_at > recent


def test_a_cookie_with_a_wrong_secret_is_refused(app_ctx):
    make_user(app_ctx)
    laptop = sign_in(app_ctx)
    with laptop.session_transaction() as flask_session:
        flask_session['sv'] = 'not the secret'
    assert not signed_in(laptop)


def test_the_security_page_needs_an_account(client, app_ctx):
    assert client.get('/account/security').status_code == 302  # open single-user mode
    make_user(app_ctx)
    assert client.get('/account/security').status_code == 401


def test_deleting_an_account_removes_its_sessions_and_codes(app_ctx):
    alice, _bob = make_user(app_ctx), make_user(app_ctx, 'bob@example.com')
    sign_in(app_ctx), sign_in(app_ctx, 'bob@example.com')
    enable_two_factor(app_ctx, alice)
    app_ctx.delete_user('alice@example.com')
    assert {s.user_id for s in app_ctx.LoginSession.query} == {_bob.id}
    assert app_ctx.RecoveryCode.query.count() == 0


@pytest.mark.parametrize('agent, name', [
    (CHROME, 'Chrome on Windows'), (PHONE, 'Safari on iOS'), ('Mozilla/5.0 (X11; Linux x86_64) Firefox/121.0',
                                                              'Firefox on Linux'),
    ('Mozilla/5.0 (Windows NT 10.0) Chrome/120.0 Edg/120.0', 'Edge on Windows'), ('curl/8.0', 'Unknown device'),
    (None, 'Unknown device')])
def test_devices_get_readable_names(app_ctx, agent, name):
    assert app_ctx.describe_device(agent) == name


# ---- two-factor: setting it up

def start_setup(client, password=PASSWORD):
    return client.post('/account/2fa/start', data={'current': password})


def key_from(response):
    return re.search(r'id="setup-key"[^>]*>([^<]+)<', response.get_data(as_text=True)).group(1).replace(' ', '')


def test_setting_it_up_needs_the_password(app_ctx):
    make_user(app_ctx)
    client = sign_in(app_ctx)
    assert start_setup(client, 'wrong password').status_code == 401


def test_setup_shows_a_key_and_nothing_is_on_until_a_code_proves_it(app_ctx):
    user = make_user(app_ctx)
    client = sign_in(app_ctx)
    response = start_setup(client)
    assert response.status_code == 200 and len(key_from(response)) == 32 and b'otpauth://' in response.data
    assert app_ctx.db.session.get(app_ctx.User, user.id).totp_secret is None


def test_a_wrong_code_does_not_turn_it_on(app_ctx):
    user = make_user(app_ctx)
    client = sign_in(app_ctx)
    start_setup(client)
    assert client.post('/account/2fa/enable', data={'code': '000000'}).status_code == 401
    assert app_ctx.db.session.get(app_ctx.User, user.id).totp_secret is None


def test_the_right_code_turns_it_on_and_shows_recovery_codes_once(app_ctx):
    user = make_user(app_ctx)
    laptop, phone = sign_in(app_ctx), sign_in(app_ctx, agent=PHONE)
    secret = key_from(start_setup(laptop))
    response = laptop.post('/account/2fa/enable', data={'code': totp.code_now(secret)})
    assert response.status_code == 200
    codes = re.findall(r'<li>([a-z2-9]{5}-[a-z2-9]{5})</li>', response.get_data(as_text=True))
    assert len(codes) == 8
    stored = app_ctx.db.session.get(app_ctx.User, user.id)
    assert stored.totp_secret == secret
    assert {r.code_hash for r in app_ctx.RecoveryCode.query} == {totp.hash_recovery_code(c) for c in codes}
    assert not any(c in r.code_hash for r in app_ctx.RecoveryCode.query for c in codes)  # only hashes are kept
    assert signed_in(laptop) and not signed_in(phone)  # a stolen session elsewhere is cut off
    assert not re.search(r'<li>[a-z2-9]{5}-[a-z2-9]{5}</li>', laptop.get('/account/security').get_data(as_text=True))  # not shown again


def test_the_setup_code_cannot_be_reused_to_sign_in(app_ctx):
    user = make_user(app_ctx)
    client = sign_in(app_ctx)
    secret = key_from(start_setup(client))
    client.post('/account/2fa/enable', data={'code': totp.code_now(secret)})
    other = app_ctx.app.test_client()
    other.post('/login', data={'email': 'alice@example.com', 'password': PASSWORD})
    assert other.post('/login/2fa', data={'code': totp.code_now(secret)}).status_code == 401
    assert app_ctx.db.session.get(app_ctx.User, user.id).totp_last_step is not None


def test_nothing_can_be_set_up_twice(app_ctx):
    user = make_user(app_ctx)
    client = sign_in(app_ctx)
    enable_two_factor(app_ctx, user)
    assert start_setup(client).status_code == 400
    assert client.post('/account/2fa/enable', data={'code': '123456'}).status_code == 400


def test_enabling_without_starting_is_refused(app_ctx):
    make_user(app_ctx)
    assert sign_in(app_ctx).post('/account/2fa/enable', data={'code': '123456'}).status_code == 400


# ---- two-factor: signing in

def password_step(app_ctx, **data):
    client = app_ctx.app.test_client()
    return client, client.post('/login', data={'email': 'alice@example.com', 'password': PASSWORD, **data})


def test_the_password_alone_does_not_sign_in_when_two_factor_is_on(app_ctx):
    enable_two_factor(app_ctx, make_user(app_ctx))
    client, response = password_step(app_ctx)
    assert response.status_code == 302 and response.headers['Location'] == '/login/2fa'
    assert not signed_in(client) and app_ctx.LoginSession.query.count() == 0


def test_a_right_code_completes_the_sign_in_and_keeps_where_the_person_was_going(app_ctx):
    secret, _codes = enable_two_factor(app_ctx, make_user(app_ctx))
    client, _ = password_step(app_ctx, next='/account')
    response = client.post('/login/2fa', data={'code': code_for(secret)})
    assert response.status_code == 302 and response.headers['Location'] == '/account'
    assert signed_in(client)


def test_a_wrong_code_does_not(app_ctx):
    enable_two_factor(app_ctx, make_user(app_ctx))
    client, _ = password_step(app_ctx)
    assert client.post('/login/2fa', data={'code': '000000'}).status_code == 401
    assert not signed_in(client)


def test_a_code_works_once_so_a_watched_code_cannot_be_replayed(app_ctx):
    secret, _codes = enable_two_factor(app_ctx, make_user(app_ctx))
    code = code_for(secret)
    first, _ = password_step(app_ctx)
    assert first.post('/login/2fa', data={'code': code}).status_code == 302
    second, _ = password_step(app_ctx)
    assert second.post('/login/2fa', data={'code': code}).status_code == 401


def test_the_code_page_needs_the_password_step_first(app_ctx):
    enable_two_factor(app_ctx, make_user(app_ctx))
    client = app_ctx.app.test_client()
    assert client.get('/login/2fa').headers['Location'] == '/login'
    assert client.post('/login/2fa', data={'code': '123456'}).headers['Location'] == '/login'


def test_the_code_must_come_soon_after_the_password(app_ctx):
    secret, _codes = enable_two_factor(app_ctx, make_user(app_ctx))
    client, _ = password_step(app_ctx)
    with client.session_transaction() as flask_session:
        pending = dict(flask_session['pending_2fa'])
        pending['at'] -= 600
        flask_session['pending_2fa'] = pending
    assert client.post('/login/2fa', data={'code': code_for(secret)}).headers['Location'] == '/login'


def test_guessing_codes_is_throttled(app_ctx):
    secret, _codes = enable_two_factor(app_ctx, make_user(app_ctx))
    client, _ = password_step(app_ctx)
    statuses = [client.post('/login/2fa', data={'code': '000000'}).status_code for _ in range(12)]
    assert statuses[0] == 401 and statuses[-1] == 429
    assert client.post('/login/2fa', data={'code': code_for(secret)}).status_code == 429  # even the right one waits


def test_a_recovery_code_signs_in_once(app_ctx):
    user = make_user(app_ctx)
    _secret, codes = enable_two_factor(app_ctx, user)
    first, _ = password_step(app_ctx)
    assert first.post('/login/2fa', data={'code': codes[0].upper()}).status_code == 302
    assert app_ctx.recovery_codes_left(user) == 7
    second, _ = password_step(app_ctx)
    assert second.post('/login/2fa', data={'code': codes[0]}).status_code == 401
    third, _ = password_step(app_ctx)
    assert third.post('/login/2fa', data={'code': codes[1]}).status_code == 302


def test_a_password_reset_does_not_get_past_the_second_step(app_ctx):
    user = make_user(app_ctx)
    enable_two_factor(app_ctx, user)
    token = app_ctx._create_password_reset(user)
    other = app_ctx.app.test_client()
    other.post('/login', data={'email': 'alice@example.com', 'password': PASSWORD})  # only at the code step
    response = other.post(f'/reset/{token}', data={'new': 'a brand new password', 'confirm': 'a brand new password'})
    assert response.status_code == 302 and response.headers['Location'] == '/login?reset=1'
    assert not signed_in(other)
    assert b'Sign in with your new password' in other.get('/login?reset=1').data


def test_a_password_reset_still_signs_in_when_two_factor_is_off(app_ctx):
    user = make_user(app_ctx)
    token = app_ctx._create_password_reset(user)
    client = app_ctx.app.test_client()
    response = client.post(f'/reset/{token}', data={'new': 'a brand new password', 'confirm': 'a brand new password'})
    assert response.headers['Location'] == '/account' and signed_in(client)


# ---- two-factor: managing it

def test_turning_it_off_needs_the_password_and_a_code(app_ctx):
    user = make_user(app_ctx)
    secret, _codes = enable_two_factor(app_ctx, user)
    client = sign_in_with_two_factor(app_ctx, secret)
    assert client.post('/account/2fa/disable', data={'current': 'wrong', 'code': code_for(secret, 1)}).status_code == 401
    assert client.post('/account/2fa/disable', data={'current': PASSWORD, 'code': '000000'}).status_code == 401
    assert app_ctx.db.session.get(app_ctx.User, user.id).totp_secret is not None


def sign_in_with_two_factor(app_ctx, secret):
    client, _ = password_step(app_ctx)
    assert client.post('/login/2fa', data={'code': code_for(secret)}).status_code == 302
    return client


def test_turning_it_off_with_the_right_things_removes_the_secret_and_codes(app_ctx):
    user = make_user(app_ctx)
    secret, _codes = enable_two_factor(app_ctx, user)
    client = sign_in_with_two_factor(app_ctx, secret)
    response = client.post('/account/2fa/disable', data={'current': PASSWORD, 'code': code_for(secret, 1)})
    assert response.status_code == 200 and b'is off' in response.data
    stored = app_ctx.db.session.get(app_ctx.User, user.id)
    assert stored.totp_secret is None and app_ctx.RecoveryCode.query.count() == 0
    _client, login = password_step(app_ctx)
    assert login.headers['Location'] == '/'  # an ordinary sign-in again


def test_a_recovery_code_can_turn_it_off_for_someone_who_lost_the_app(app_ctx):
    user = make_user(app_ctx)
    secret, codes = enable_two_factor(app_ctx, user)
    client = sign_in_with_two_factor(app_ctx, secret)
    assert client.post('/account/2fa/disable', data={'current': PASSWORD, 'code': codes[0]}).status_code == 200


def test_new_recovery_codes_replace_the_old_ones(app_ctx):
    user = make_user(app_ctx)
    secret, old = enable_two_factor(app_ctx, user)
    client = sign_in_with_two_factor(app_ctx, secret)
    response = client.post('/account/2fa/recovery-codes', data={'current': PASSWORD, 'code': code_for(secret, 1)})
    new = re.findall(r'<li>([a-z2-9]{5}-[a-z2-9]{5})</li>', response.get_data(as_text=True))
    assert len(new) == 8 and not set(new) & set(old)
    fresh, _ = password_step(app_ctx)
    assert fresh.post('/login/2fa', data={'code': old[0]}).status_code == 401
    assert fresh.post('/login/2fa', data={'code': new[0]}).status_code == 302


def test_deleting_the_account_needs_a_code_too(app_ctx):
    app_ctx.create_user('bob@example.com', PASSWORD)  # the last account cannot be deleted
    user = app_ctx.User.query.filter_by(email='alice@example.com').first() or make_user(app_ctx)
    secret, _codes = enable_two_factor(app_ctx, user)
    client = sign_in_with_two_factor(app_ctx, secret)
    refused = client.post('/account/delete', data={'current': PASSWORD, 'confirm': 'yes'})
    assert refused.status_code == 401 and app_ctx.User.query.count() == 2
    done = client.post('/account/delete', data={'current': PASSWORD, 'confirm': 'yes', 'code': code_for(secret, 1)})
    assert done.status_code == 302 and app_ctx.User.query.count() == 1


def test_the_export_never_includes_the_secret_or_codes(app_ctx):
    user = make_user(app_ctx)
    secret, codes = enable_two_factor(app_ctx, user)
    client = sign_in_with_two_factor(app_ctx, secret)
    body = client.get('/account/export').get_data(as_text=True)
    assert secret not in body and codes[0] not in body and 'totp' not in body.lower()


def test_the_command_line_can_switch_it_off_for_someone_locked_out(app_ctx):
    import manage
    user = make_user(app_ctx)
    enable_two_factor(app_ctx, user)
    assert manage.main(['disable-2fa', 'alice@example.com']) == 0
    assert app_ctx.db.session.get(app_ctx.User, user.id).totp_secret is None and app_ctx.RecoveryCode.query.count() == 0
    assert manage.main(['disable-2fa', 'nobody@example.com']) == 1


def test_pruning_removes_sessions_idle_longer_than_a_cookie_lasts(app_ctx):
    make_user(app_ctx)
    stale, fresh = sign_in(app_ctx), sign_in(app_ctx)
    rows = app_ctx.LoginSession.query.order_by(app_ctx.LoginSession.id).all()
    rows[0].last_seen_at = app_ctx._utcnow() - timedelta(days=app_ctx.config.SESSION_DAYS + 1)
    app_ctx.db.session.commit()
    app_ctx._prune_old_data()
    assert [s.id for s in app_ctx.LoginSession.query] == [rows[1].id]
    assert signed_in(fresh) and not signed_in(stale)
