"""Open sign-up: register with an email and password, confirm the address by link, then sign in."""
import re
from datetime import timedelta

import pytest

PASSWORD = 'correct horse battery'


@pytest.fixture
def signup(app_ctx, monkeypatch):
    """Open sign-up switched on, with email 'sent' into a list instead of over SMTP."""
    sent = []
    monkeypatch.setattr(app_ctx.config, 'OPEN_SIGNUP', True)
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    monkeypatch.setattr(app_ctx.mail, 'send', lambda to, subject, body, **kw: sent.append((to, subject, body)))
    return sent


def register(client, email='bob@example.com', password=PASSWORD, confirm=None, agree=True):
    data = {'email': email, 'password': password, 'confirm': password if confirm is None else confirm}
    if agree:
        data['agree'] = '1'
    return client.post('/signup', data=data)


def token_from(message):
    return re.search(r'/signup/confirm/(\S+)', message[2]).group(1)


def accounts(app_ctx):
    return [u.email for u in app_ctx.User.query.order_by(app_ctx.User.id)]


# ---- off unless switched on

def test_sign_up_does_not_exist_by_default(client, app_ctx):
    assert client.get('/signup').status_code == 404
    assert register(client).status_code == 404
    assert client.get('/signup/confirm/anything').status_code == 404
    assert b'/signup' not in client.get('/login').data
    assert accounts(app_ctx) == []


def test_without_smtp_nothing_can_be_created(client, app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'OPEN_SIGNUP', True)
    monkeypatch.setenv('SMTP_HOST', '')
    page = client.get('/signup')
    assert page.status_code == 200 and b'not available' in page.data
    response = register(client)
    assert response.status_code == 503
    assert app_ctx.SignupRequest.query.count() == 0 and accounts(app_ctx) == []
    assert b'/signup' not in client.get('/login').data  # no link to a page that cannot work


def test_the_login_page_links_to_sign_up_when_it_is_available(client, signup):
    assert b'href="/signup"' in client.get('/login').data


# ---- the happy path

def test_signing_up_needs_the_emailed_link_before_an_account_exists(client, app_ctx, signup):
    response = register(client)
    assert response.status_code == 200 and b'bob@example.com' in response.data
    assert accounts(app_ctx) == []  # nothing yet: the address is not proven
    assert len(signup) == 1 and signup[0][0] == 'bob@example.com'

    token = token_from(signup[0])
    page = client.get(f'/signup/confirm/{token}')
    assert page.status_code == 200 and b'Create my account' in page.data
    assert accounts(app_ctx) == []  # opening the link (a mail scanner could) does not create it

    done = client.post(f'/signup/confirm/{token}')
    assert done.status_code == 302 and done.headers['Location'] == '/'
    assert accounts(app_ctx) == ['bob@example.com']
    assert client.get('/tracked').status_code == 200  # signed in as the new account


def test_the_new_account_can_sign_in_again_with_its_password(client, app_ctx, signup):
    register(client)
    client.post(f'/signup/confirm/{token_from(signup[0])}')
    other = app_ctx.app.test_client()
    assert other.post('/login', data={'email': 'bob@example.com', 'password': PASSWORD}).status_code == 302
    assert other.post('/login', data={'email': 'bob@example.com', 'password': 'wrong password'}).status_code == 401


def test_the_password_is_stored_hashed_and_so_is_the_link(client, app_ctx, signup):
    register(client)
    pending = app_ctx.SignupRequest.query.one()
    assert PASSWORD not in pending.password_hash
    assert token_from(signup[0]) not in pending.token_hash


def test_email_is_matched_ignoring_case_and_spaces(client, app_ctx, signup):
    register(client, email='  Bob@Example.COM ')
    assert signup[0][0] == 'bob@example.com'


def test_a_link_works_once(client, app_ctx, signup):
    register(client)
    token = token_from(signup[0])
    assert client.post(f'/signup/confirm/{token}').status_code == 302
    again = app_ctx.app.test_client().post(f'/signup/confirm/{token}')
    assert again.status_code == 400
    assert accounts(app_ctx) == ['bob@example.com']


def test_an_expired_link_is_rejected(client, app_ctx, signup):
    register(client)
    pending = app_ctx.SignupRequest.query.one()
    pending.expires_at = app_ctx._utcnow() - timedelta(minutes=1)
    app_ctx.db.session.commit()
    token = token_from(signup[0])
    assert client.post(f'/signup/confirm/{token}').status_code == 400
    assert client.get(f'/signup/confirm/{token}').status_code == 200  # renders, but says it no longer works
    assert accounts(app_ctx) == []


def test_a_made_up_link_is_rejected(client, app_ctx, signup):
    assert client.post('/signup/confirm/not-a-real-token').status_code == 400


def test_a_newer_sign_up_retires_the_older_link_and_its_password(client, app_ctx, signup):
    register(client, password='first password here')
    register(client, password='second password here')
    first, second = token_from(signup[0]), token_from(signup[1])
    assert client.post(f'/signup/confirm/{first}').status_code == 400
    assert client.post(f'/signup/confirm/{second}').status_code == 302
    other = app_ctx.app.test_client()
    assert other.post('/login', data={'email': 'bob@example.com', 'password': 'second password here'}).status_code == 302
    assert other.post('/login', data={'email': 'bob@example.com', 'password': 'first password here'}).status_code == 401


# ---- what it must not give away or allow

def test_an_address_with_an_account_gets_the_same_answer_and_no_email(client, app_ctx, signup):
    app_ctx.create_user('bob@example.com', PASSWORD)
    existing = register(client, password='another password!')
    fresh = register(app_ctx.app.test_client(), email='carol@example.com')
    assert existing.status_code == fresh.status_code == 200
    strip = lambda r, e: r.data.replace(e.encode(), b'')  # noqa: E731
    assert strip(existing, 'bob@example.com') == strip(fresh, 'carol@example.com')
    assert [m[0] for m in signup] == ['carol@example.com']  # nothing is sent to the existing account's owner
    assert app_ctx.User.query.filter_by(email='bob@example.com').count() == 1


def test_a_link_cannot_replace_an_account_made_in_the_meantime(client, app_ctx, signup):
    register(client)
    app_ctx.create_user('bob@example.com', 'the real password')
    assert client.post(f'/signup/confirm/{token_from(signup[0])}').status_code == 400
    assert app_ctx.User.query.count() == 1
    other = app_ctx.app.test_client()
    assert other.post('/login', data={'email': 'bob@example.com', 'password': 'the real password'}).status_code == 302


@pytest.mark.parametrize('email, password, confirm, fragment', [
    ('not-an-email', PASSWORD, PASSWORD, b'email address'),
    ('bob@example.com', 'short', 'short', b'at least'),
    ('bob@example.com', PASSWORD, PASSWORD + 'x', b'do not match'),
])
def test_bad_input_is_refused_and_stores_and_sends_nothing(client, app_ctx, signup, email, password, confirm, fragment):
    response = register(client, email, password, confirm)
    assert response.status_code == 400 and fragment in response.data
    assert app_ctx.SignupRequest.query.count() == 0 and signup == []


def test_sign_up_is_limited_per_client_address(client, app_ctx, signup, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'SIGNUP_LIMIT_PER_HOUR', 2)
    assert register(client, email='a@example.com').status_code == 200
    assert register(client, email='b@example.com').status_code == 200
    blocked = register(client, email='c@example.com')
    assert blocked.status_code == 429 and int(blocked.headers['Retry-After']) > 0
    assert [m[0] for m in signup] == ['a@example.com', 'b@example.com']


def test_one_address_cannot_be_mailed_over_and_over(client, app_ctx, signup, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'SIGNUP_LIMIT_PER_HOUR', 0)  # only the per-address limit applies
    for _ in range(3):
        assert register(client).status_code == 200
    assert register(client).status_code == 429
    assert len(signup) == 3


def test_a_failing_mail_server_does_not_change_the_answer(client, app_ctx, signup, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError('smtp down')
    monkeypatch.setattr(app_ctx.mail, 'send', broken)
    assert register(client).status_code == 200  # same page as success: it does not say whether mail went out


def test_the_app_is_never_open_to_people_without_an_account_while_sign_up_is_on(client, app_ctx, signup):
    assert app_ctx.User.query.count() == 0
    assert client.get('/tracked').status_code == 401
    assert b'id="myForm"' not in client.get('/').data  # the landing page, not the analyzer
    assert client.post('/analyze', json={'param_name': 'https://example.com'}).status_code == 401


def test_a_new_account_does_not_take_over_data_from_the_single_user_days(client, app_ctx, signup):
    legacy = app_ctx.Website(url='https://example.com', load_time=1, ttfb=1, page_weight=1, total_weight=1,
                             request_count=1, user_id=None)
    app_ctx.db.session.add(legacy)
    app_ctx.db.session.commit()
    register(client)
    client.post(f'/signup/confirm/{token_from(signup[0])}')
    assert app_ctx.db.session.get(app_ctx.Website, legacy.id).user_id is None


def test_a_signed_in_person_is_sent_home_from_the_sign_up_page(client, app_ctx, signup):
    register(client)
    client.post(f'/signup/confirm/{token_from(signup[0])}')
    assert client.get('/signup').status_code == 302


def test_deleting_an_account_also_forgets_its_pending_sign_up(client, app_ctx, signup):
    app_ctx.create_user('bob@example.com', PASSWORD)
    app_ctx.db.session.add(app_ctx.SignupRequest(email='bob@example.com', password_hash='x', token_hash='t',
                                                 expires_at=app_ctx._utcnow() + timedelta(hours=1)))
    app_ctx.db.session.commit()
    app_ctx.delete_user('bob@example.com')
    assert app_ctx.SignupRequest.query.count() == 0


# ---- housekeeping

def test_old_unconfirmed_sign_ups_are_pruned(app_ctx):
    now = app_ctx._utcnow()
    for token, expires in (('old', now - timedelta(days=2)), ('recent', now - timedelta(hours=1)),
                           ('pending', now + timedelta(hours=1))):
        app_ctx.db.session.add(app_ctx.SignupRequest(email=f'{token}@example.com', password_hash='x',
                                                     token_hash=token, expires_at=expires))
    app_ctx.db.session.commit()
    app_ctx._prune_old_data()
    assert sorted(r.token_hash for r in app_ctx.SignupRequest.query) == ['pending', 'recent']


def test_the_operator_is_warned_about_missing_email_and_spend_caps(app_ctx, monkeypatch):
    assert app_ctx.app_py.signup_warnings() == []  # nothing to say while sign-up is off
    monkeypatch.setattr(app_ctx.config, 'OPEN_SIGNUP', True)
    monkeypatch.setenv('SMTP_HOST', '')
    text = ' '.join(app_ctx.app_py.signup_warnings())
    assert 'SMTP_HOST' in text and 'OPENAI_CALLS' in text and 'PAGESPEED_CALLS' in text and 'LEGAL_OPERATOR_NAME' in text
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    monkeypatch.setattr(app_ctx.config, 'LEGAL_OPERATOR_NAME', 'Acme')
    monkeypatch.setattr(app_ctx.config, 'LEGAL_CONTACT_EMAIL', 'a@acme.example')
    monkeypatch.setattr(app_ctx.config, 'OPENAI_CALLS_PER_DAY', 100)
    monkeypatch.setattr(app_ctx.config, 'PAGESPEED_CALLS_PER_MONTH', 1000)
    assert app_ctx.app_py.signup_warnings() == []


# ---- throwaway-mail addresses

@pytest.mark.parametrize('email', ['x@mailinator.com', 'X@Mailinator.COM', 'x@inbox.mailinator.com', 'x@yopmail.com'])
def test_sign_up_refuses_throwaway_mail_domains(client, app_ctx, signup, email):
    response = register(client, email)
    assert response.status_code == 400 and b'permanent email address' in response.data
    assert signup == [] and accounts(app_ctx) == []


def test_ordinary_addresses_and_lookalike_domains_are_not_refused(client, app_ctx, signup):
    for email in ('bob@example.com', 'bob@notmailinator.com', 'bob@mailinator.com.example.org'):
        assert register(client, email).status_code == 200, email
    assert len(signup) == 3


def test_the_operator_can_add_domains_and_allow_listed_ones(client, app_ctx, signup, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'DISPOSABLE_DOMAINS_EXTRA', 'Burn.example, @spam.test')
    monkeypatch.setattr(app_ctx.config, 'ALLOWED_EMAIL_DOMAINS', 'yopmail.com')
    assert register(client, 'a@burn.example').status_code == 400
    assert register(client, 'a@sub.spam.test').status_code == 400
    assert register(client, 'a@yopmail.com').status_code == 200  # allowed even though it is on the built-in list
    assert len(signup) == 1


def test_a_refused_address_does_not_reveal_whether_it_has_an_account(client, app_ctx, signup):
    register(client, 'bob@example.com')
    first = register(client, 'x@mailinator.com')
    second = register(client, 'y@mailinator.com')
    assert first.status_code == second.status_code == 400


# ---- agreeing to the terms

def test_sign_up_needs_the_terms_to_be_agreed_to(client, app_ctx, signup):
    response = register(client, agree=False)
    assert response.status_code == 400 and b'agree to the terms' in response.data
    assert signup == [] and accounts(app_ctx) == []


def test_the_sign_up_form_links_the_terms_and_privacy_policy_and_has_the_checkbox(client, app_ctx, signup):
    html = client.get('/signup').get_data(as_text=True)
    assert 'name="agree"' in html and 'required' in html.split('name="agree"')[1].split('>')[0]
    assert 'href="/terms"' in html and 'href="/privacy"' in html
