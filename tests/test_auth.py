"""Accounts: login, per-user data, the read-only shared-report view, cross-site write protection."""
import json
from urllib.parse import urlsplit

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

import manage

PASSWORD = 'correct horse battery'
PUBLIC = 'https://example.com'


def make_user(app_ctx, email='alice@example.com', password=PASSWORD):
    return app_ctx.create_user(email, password)[0]


@pytest.fixture
def locked(client, app_ctx):
    """A client for an app that has one account (alice), so everything needs a login."""
    make_user(app_ctx)
    return client


def sign_in(client, email='alice@example.com', password=PASSWORD, **extra):
    return client.post('/login', data={'email': email, 'password': password, **extra})


def new_client(app_ctx):
    return app_ctx.app.test_client()


def make_report(app_ctx, user=None, url=PUBLIC):
    job = app_ctx.Job(job_type='analyze', status='done', url=url, public_id=f'rep{app_ctx.Job.query.count()}x',
                      result_data=json.dumps({'url': url}), user_id=user.id if user else None,
                      finished_at=app_ctx._utcnow())
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    return job


def add_site(app_ctx, user, url=PUBLIC, seo=50):
    site = app_ctx.Website(url=url, load_time=1, ttfb=1, page_weight=1, total_weight=1, request_count=1,
                           seo_score=seo, user_id=user.id if user else None)
    app_ctx.db.session.add(site)
    app_ctx.db.session.commit()
    return site


# ---- open (single-user) mode

def test_with_no_accounts_everything_is_open(client):
    assert client.get('/').status_code == 200
    assert client.get('/tracked').status_code == 200


def test_open_mode_has_no_account_page(client):
    assert client.get('/account').status_code == 302


def test_require_login_closes_the_app_even_before_any_account_exists(client, app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'REQUIRE_LOGIN', True)
    assert b'id="myForm"' not in client.get('/').data  # the landing page, not the analyzer
    assert client.get('/tracked').status_code == 401


# ---- the gate

def test_the_home_page_shows_the_landing_page_not_the_analyzer(locked):
    response = locked.get('/')
    assert response.status_code == 200
    assert b'href="/login"' in response.data and b'id="myForm"' not in response.data


@pytest.mark.parametrize('method,path', [
    ('get', '/tracked'), ('get', '/history?url=https://example.com'), ('get', '/overview'), ('get', '/network?url=https://example.com'), ('get', '/jobs/1'),
    ('post', '/analyze'), ('post', '/compare'), ('post', '/ask'), ('post', '/tracked'),
    ('delete', '/tracked/1'), ('post', '/tracked/1/run-now'), ('get', '/account'),
    ('post', '/account/password'),
])
def test_calls_without_a_login_are_refused(locked, method, path):
    response = getattr(locked, method)(path, json={})
    assert response.status_code in (401, 302)
    if response.status_code == 401:
        assert response.get_json()['login'] == '/login'


def test_login_page_and_static_files_stay_reachable(locked):
    assert locked.get('/login').status_code == 200
    assert locked.get('/static/js/main.js').status_code == 200


# ---- signing in

def test_signing_in_opens_the_app(locked):
    assert locked.get('/tracked').status_code == 401
    assert sign_in(locked).status_code == 302
    assert locked.get('/').status_code == 200 and locked.get('/tracked').status_code == 200
    page = locked.get('/').get_data(as_text=True)
    assert 'alice@example.com' in page and 'Sign out' in page


def test_the_email_is_not_case_sensitive(locked):
    assert sign_in(locked, '  ALICE@Example.com ').status_code == 302


def test_wrong_password_and_unknown_email_look_the_same(locked):
    wrong_password = sign_in(locked, password='nope')
    unknown_email = sign_in(locked, email='nobody@example.com')
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert 'do not match' in wrong_password.get_data(as_text=True)
    assert 'do not match' in unknown_email.get_data(as_text=True)
    assert locked.get('/tracked').status_code == 401


def test_the_session_cookie_is_httponly_and_samesite(locked):
    cookie = sign_in(locked).headers['Set-Cookie']
    assert 'HttpOnly' in cookie and 'SameSite=Lax' in cookie


def test_logging_out_closes_the_app_again(locked):
    sign_in(locked)
    assert locked.post('/logout').status_code == 302
    assert locked.get('/tracked').status_code == 401


def test_an_account_deleted_while_signed_in_is_signed_out(locked, app_ctx):
    sign_in(locked)
    app_ctx.delete_user('alice@example.com')
    make_user(app_ctx, 'bob@example.com')  # an account still exists, so the app stays closed
    assert locked.get('/tracked').status_code == 401


def test_a_password_set_from_the_command_line_signs_the_account_out(locked, app_ctx):
    sign_in(locked)
    app_ctx.set_user_password('alice@example.com', 'a brand new password')
    assert locked.get('/tracked').status_code == 401
    assert sign_in(locked, password='a brand new password').status_code == 302


@pytest.mark.parametrize('target,expected', [
    ('/r/abc', '/r/abc'), ('https://evil.example/', '/'), ('//evil.example/', '/'),
    ('/' + chr(92) + 'evil.example', '/'), ('javascript:alert(1)', '/'), ('', '/'),
])
def test_login_only_redirects_to_paths_on_this_site(locked, target, expected):
    location = urlsplit(sign_in(locked, next=target).headers['Location'])
    assert location.netloc in ('', 'localhost') and location.path == expected


def test_repeated_wrong_passwords_lock_one_account_for_everyone(locked, app_ctx):
    for _ in range(app_ctx.LOGIN_ATTEMPTS_PER_15_MIN):
        assert sign_in(locked, password='wrong').status_code == 401
    response = sign_in(locked)  # even the right password waits
    assert response.status_code == 429 and 'Retry-After' in response.headers
    assert new_client(app_ctx).post('/login', data={'email': 'alice@example.com', 'password': PASSWORD}
                                    ).status_code == 429


def test_one_address_guessing_many_accounts_is_throttled_too(locked, app_ctx):
    statuses = [sign_in(locked, email=f'user{n}@example.com', password='x').status_code
                for n in range(app_ctx.LOGIN_ATTEMPTS_PER_15_MIN * 3 + 1)]
    assert statuses[:-1] == [401] * (app_ctx.LOGIN_ATTEMPTS_PER_15_MIN * 3) and statuses[-1] == 429


# ---- changing your own password

def test_changing_the_password_needs_the_current_one(locked):
    sign_in(locked)
    wrong = locked.post('/account/password', data={'current': 'nope', 'new': 'x' * 12, 'confirm': 'x' * 12})
    assert wrong.status_code == 401 and 'not right' in wrong.get_data(as_text=True)


@pytest.mark.parametrize('new,confirm,message', [
    ('short', 'short', 'at least'), ('a' * 12, 'b' * 12, 'do not match'),
])
def test_new_passwords_are_checked(locked, new, confirm, message):
    sign_in(locked)
    response = locked.post('/account/password', data={'current': PASSWORD, 'new': new, 'confirm': confirm})
    assert response.status_code == 400 and message in response.get_data(as_text=True)


def test_a_changed_password_keeps_this_device_and_signs_the_others_out(locked, app_ctx):
    other_device = new_client(app_ctx)
    sign_in(locked)
    sign_in(other_device)
    new = 'my new passphrase'
    response = locked.post('/account/password', data={'current': PASSWORD, 'new': new, 'confirm': new})
    assert response.status_code == 200 and 'Password changed' in response.get_data(as_text=True)
    assert locked.get('/tracked').status_code == 200
    assert other_device.get('/tracked').status_code == 401
    assert sign_in(new_client(app_ctx), password=new).status_code == 302


# ---- forgetting and resetting a password

def test_forgot_and_reset_pages_need_no_login(locked):
    assert locked.get('/forgot').status_code == 200
    assert locked.get('/reset/not-a-real-token').status_code == 200


def test_without_smtp_configured_forgot_password_asks_for_an_administrator(locked, app_ctx, monkeypatch):
    monkeypatch.delenv('SMTP_HOST', raising=False)
    sent = []
    monkeypatch.setattr(app_ctx.mail, 'send', lambda *a, **kw: sent.append(a))
    response = locked.post('/forgot', data={'email': 'alice@example.com'})
    assert response.status_code == 200
    assert 'ask an administrator' in response.get_data(as_text=True)
    assert sent == [] and app_ctx.PasswordReset.query.count() == 0


def test_forgot_password_looks_the_same_for_a_known_and_an_unknown_email(locked, app_ctx, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', 'smtp.example.com')
    sent = []
    monkeypatch.setattr(app_ctx.mail, 'send', lambda to, subject, body: sent.append((to, subject, body)))
    known = locked.post('/forgot', data={'email': 'alice@example.com'})
    unknown = new_client(app_ctx).post('/forgot', data={'email': 'nobody@example.com'})
    assert known.status_code == unknown.status_code == 200
    # Both pages say the same thing (an account-independent "if that address has one..."), just
    # with each visitor's own typed-back email; neither says anything an attacker could use to
    # tell the two cases apart.
    known_text = known.get_data(as_text=True).replace('alice@example.com', 'EMAIL')
    unknown_text = unknown.get_data(as_text=True).replace('nobody@example.com', 'EMAIL')
    assert known_text == unknown_text
    assert len(sent) == 1 and sent[0][0] == 'alice@example.com'
    assert app_ctx.PasswordReset.query.count() == 1


def test_forgot_password_link_resets_the_password_and_signs_out_other_devices(locked, app_ctx, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', 'smtp.example.com')
    sent = []
    monkeypatch.setattr(app_ctx.mail, 'send', lambda to, subject, body: sent.append(body))
    other_device = new_client(app_ctx)
    sign_in(other_device)
    assert locked.post('/forgot', data={'email': 'alice@example.com'}).status_code == 200
    token = sent[0].split('/reset/')[1].split()[0]
    new_password = 'a brand new passphrase'
    response = locked.post(f'/reset/{token}', data={'new': new_password, 'confirm': new_password})
    assert response.status_code == 302 and response.headers['Location'].endswith('/account')
    assert other_device.get('/tracked').status_code == 401
    assert sign_in(new_client(app_ctx), password=new_password).status_code == 302
    reuse = locked.post(f'/reset/{token}', data={'new': new_password, 'confirm': new_password})
    assert reuse.status_code == 400


def test_reset_rejects_short_or_mismatched_passwords(locked, app_ctx):
    alice = app_ctx.User.query.filter_by(email='alice@example.com').one()
    token = app_ctx._create_password_reset(alice)
    short = locked.post(f'/reset/{token}', data={'new': 'short', 'confirm': 'short'})
    assert short.status_code == 400 and 'at least' in short.get_data(as_text=True)
    mismatched = locked.post(f'/reset/{token}', data={'new': 'x' * 12, 'confirm': 'y' * 12})
    assert mismatched.status_code == 400 and 'do not match' in mismatched.get_data(as_text=True)


def test_an_expired_reset_link_is_rejected(locked, app_ctx):
    alice = app_ctx.User.query.filter_by(email='alice@example.com').one()
    token = app_ctx._create_password_reset(alice)
    reset = app_ctx.PasswordReset.query.one()
    reset.expires_at = app_ctx._utcnow() - app_ctx.timedelta(minutes=1)
    app_ctx.db.session.commit()
    assert locked.post(f'/reset/{token}', data={'new': 'x' * 12, 'confirm': 'x' * 12}).status_code == 400
    assert locked.get(f'/reset/{token}').status_code == 200  # the page still renders, just says it no longer works


def test_requesting_a_new_reset_link_retires_the_old_one(app_ctx):
    alice = make_user(app_ctx)
    first = app_ctx._create_password_reset(alice)
    second = app_ctx._create_password_reset(alice)
    assert app_ctx._valid_password_reset(first) is None
    assert app_ctx._valid_password_reset(second) is not None


def test_forgot_password_is_rate_limited_per_account(locked, app_ctx, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', 'smtp.example.com')
    monkeypatch.setattr(app_ctx.mail, 'send', lambda *a, **kw: None)
    for _ in range(app_ctx.LOGIN_ATTEMPTS_PER_15_MIN):
        assert locked.post('/forgot', data={'email': 'alice@example.com'}).status_code == 200
    response = locked.post('/forgot', data={'email': 'alice@example.com'})
    assert response.status_code == 429 and 'Retry-After' in response.headers


def test_a_manual_password_reset_retires_any_pending_email_link(app_ctx):
    alice = make_user(app_ctx)
    token = app_ctx._create_password_reset(alice)
    app_ctx.set_user_password('alice@example.com', 'another long passphrase')
    assert app_ctx._valid_password_reset(token) is None


# ---- each account sees only its own data

@pytest.fixture
def two_users(client, app_ctx):
    alice, bob = make_user(app_ctx), make_user(app_ctx, 'bob@example.com')
    a_client, b_client = new_client(app_ctx), new_client(app_ctx)
    sign_in(a_client)
    sign_in(b_client, 'bob@example.com')
    return alice, bob, a_client, b_client


def test_history_is_per_account(two_users, app_ctx):
    alice, bob, a, b = two_users
    add_site(app_ctx, alice, seo=11)
    add_site(app_ctx, bob, seo=22)
    assert [r['seoScore'] for r in a.get(f'/history?url={PUBLIC}').get_json()] == [11]
    assert [r['seoScore'] for r in b.get(f'/history?url={PUBLIC}').get_json()] == [22]


def test_the_overview_is_per_account(two_users, app_ctx):
    alice, bob, a, b = two_users
    add_site(app_ctx, alice, seo=11)
    add_site(app_ctx, bob, seo=22)
    add_site(app_ctx, bob, url='https://only-bob.test/', seo=33)
    assert [s['latest']['seoScore'] for s in a.get('/overview').get_json()] == [11]
    assert [s['latest']['seoScore'] for s in b.get('/overview').get_json()] == [33, 22]


def test_recorded_requests_are_per_account(two_users, app_ctx):
    alice, _bob, a, b = two_users
    add_site(app_ctx, alice).network_json = '{"requests": []}'
    app_ctx.db.session.commit()
    assert a.get(f'/network?url={PUBLIC}').get_json()['requests'] == []
    assert b.get(f'/network?url={PUBLIC}').get_json() is None


def test_tracked_urls_are_per_account_and_each_can_track_the_same_site(two_users, app_ctx):
    _alice, _bob, a, b = two_users
    assert a.post('/tracked', json={'url': PUBLIC, 'frequency': 'daily'}).status_code == 201
    assert b.post('/tracked', json={'url': PUBLIC, 'frequency': 'weekly'}).status_code == 201
    assert a.post('/tracked', json={'url': PUBLIC, 'frequency': 'daily'}).status_code == 400  # already yours
    assert [t['frequency'] for t in a.get('/tracked').get_json()] == ['daily']
    assert [t['frequency'] for t in b.get('/tracked').get_json()] == ['weekly']


def test_the_tracked_url_cap_is_per_account(two_users, app_ctx, monkeypatch):
    _alice, _bob, a, b = two_users
    monkeypatch.setattr(app_ctx.config, 'MAX_TRACKED_URLS', 1)
    assert a.post('/tracked', json={'url': PUBLIC, 'frequency': 'daily'}).status_code == 201
    assert b.post('/tracked', json={'url': PUBLIC, 'frequency': 'daily'}).status_code == 201


def test_one_account_cannot_delete_or_run_anothers_tracked_url(two_users, app_ctx, monkeypatch):
    _alice, _bob, a, b = two_users
    monkeypatch.setattr(app_ctx.executor, 'submit', lambda *args, **kw: pytest.fail('must not run'))
    tracked_id = a.post('/tracked', json={'url': PUBLIC, 'frequency': 'daily'}).get_json()['id']
    assert b.delete(f'/tracked/{tracked_id}').status_code == 404
    assert b.post(f'/tracked/{tracked_id}/run-now').status_code == 404
    assert len(a.get('/tracked').get_json()) == 1


def test_a_job_can_only_be_polled_by_its_owner(two_users, app_ctx, monkeypatch):
    _alice, _bob, a, b = two_users
    monkeypatch.setattr(app_ctx.executor, 'submit', lambda *args, **kw: None)
    queued = a.post('/analyze', json={'param_name': PUBLIC}).get_json()
    assert a.get(f"/jobs/{queued['jobId']}").status_code == 200
    assert b.get(f"/jobs/{queued['jobId']}").status_code == 404


def test_a_recent_analysis_is_only_reused_for_the_account_that_ran_it(two_users, app_ctx, monkeypatch):
    alice, _bob, a, b = two_users
    monkeypatch.setattr(app_ctx.executor, 'submit', lambda *args, **kw: None)
    job = make_report(app_ctx, alice)
    assert a.post('/analyze', json={'param_name': PUBLIC}).get_json()['jobId'] == job.id
    assert b.post('/analyze', json={'param_name': PUBLIC}).status_code == 202  # a fresh job, not alice's


def test_a_finished_analysis_is_stored_for_the_account_that_ran_it(two_users, app_ctx, monkeypatch):
    from tests.helpers import full_result
    alice, _bob, a, _b = two_users
    monkeypatch.setattr(app_ctx.executor, 'submit', lambda *args, **kw: None)
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False, progress=None: full_result())
    job_id = a.post('/analyze', json={'param_name': PUBLIC}).get_json()['jobId']
    app_ctx._run_analyze_job(job_id, PUBLIC)
    assert app_ctx.Website.query.one().user_id == alice.id


def test_scheduled_crawls_store_results_for_the_tracking_account(two_users, app_ctx, monkeypatch):
    from tests.helpers import full_result
    alice, bob, _a, _b = two_users
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, **kw: full_result())
    tracked = app_ctx.TrackedUrl(url=PUBLIC, frequency='daily', user_id=bob.id)
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()
    app_ctx._crawl_tracked_url(tracked.id)
    assert [w.user_id for w in app_ctx.Website.query.all()] == [bob.id]


def test_the_ai_assistant_can_only_see_the_signed_in_accounts_analyses(two_users, app_ctx, monkeypatch):
    alice, bob, a, b = two_users
    add_site(app_ctx, alice, url='https://alice-only.example', seo=11)
    add_site(app_ctx, bob, url='https://bob-only.example', seo=22)
    seen = {}

    def fake_agent(question, tools, history=None):
        seen['recent'] = tools['list_recent_analyses']()
        seen['alice_site'] = tools['get_latest_analysis']('https://alice-only.example')
        return 'ok'

    monkeypatch.setattr(app_ctx.agent, 'answer_question', fake_agent)
    b.post('/ask', json={'question': 'hi'})
    assert [r['url'] for r in seen['recent']] == ['https://bob-only.example']
    assert seen['alice_site']['found'] is False


def test_rate_limits_are_per_account_not_per_address(two_users, app_ctx, monkeypatch):
    _alice, _bob, a, b = two_users
    monkeypatch.setattr(app_ctx.executor, 'submit', lambda *args, **kw: None)
    monkeypatch.setattr(app_ctx.config, 'ANALYZE_LIMIT_PER_HOUR', 1)
    assert a.post('/analyze', json={'param_name': PUBLIC}).status_code == 202
    assert a.post('/analyze', json={'param_name': 'https://python.org'}).status_code == 429
    assert b.post('/analyze', json={'param_name': 'https://python.org'}).status_code == 202  # same IP, own budget


# ---- shared reports

def test_a_shared_report_opens_read_only_without_a_login(locked, app_ctx):
    job = make_report(app_ctx)
    page = locked.get(f'/r/{job.public_id}')
    assert page.status_code == 200 and 'data-viewer="1"' in page.get_data(as_text=True)
    assert locked.get(f'/reports/{job.public_id}').get_json()['status'] == 'done'
    assert locked.get(f'/reports/{job.public_id}?download=1').status_code == 200


def test_a_signed_in_user_gets_the_full_app_on_a_report_link(locked, app_ctx):
    job = make_report(app_ctx)
    sign_in(locked)
    assert 'data-viewer="1"' not in locked.get(f'/r/{job.public_id}').get_data(as_text=True)


def test_a_shared_link_grants_nothing_else(locked, app_ctx):
    job = make_report(app_ctx)
    locked.get(f'/r/{job.public_id}')
    assert locked.get('/tracked').status_code == 401
    assert locked.post('/analyze', json={'param_name': PUBLIC}).status_code == 401


# ---- cross-site writes (apply with or without accounts)

def test_a_cross_site_post_is_refused(client):
    response = client.post('/ask', json={'question': 'hi'}, headers={'Origin': 'https://evil.example'})
    assert response.status_code == 403


def test_a_same_site_post_is_allowed_through(client):
    response = client.post('/analyze', json={'param_name': 'not a url'}, headers={'Origin': 'http://localhost'})
    assert response.status_code == 400  # reached the handler, which rejected the input


# ---- creating and removing accounts

def test_the_first_account_takes_over_data_from_open_mode(app_ctx):
    add_site(app_ctx, None)
    app_ctx.db.session.add(app_ctx.TrackedUrl(url=PUBLIC, frequency='daily'))
    make_report(app_ctx)
    app_ctx.db.session.commit()
    alice, claimed = app_ctx.create_user('alice@example.com', PASSWORD)
    assert claimed == 3
    assert app_ctx.Website.query.one().user_id == alice.id
    bob, claimed_by_bob = app_ctx.create_user('bob@example.com', PASSWORD)
    assert claimed_by_bob == 0


@pytest.mark.parametrize('email,password,message', [
    ('not-an-email', PASSWORD, 'email'), ('a@b.example', 'short', 'at least'),
    ('alice@example.com', PASSWORD, 'already'),
])
def test_bad_accounts_are_refused(app_ctx, email, password, message):
    make_user(app_ctx)
    with pytest.raises(app_ctx.AccountError, match=message):
        app_ctx.create_user(email, password)


def test_deleting_an_account_removes_only_its_data(two_users, app_ctx):
    alice, bob, _a, _b = two_users
    add_site(app_ctx, alice)
    add_site(app_ctx, bob)
    app_ctx.db.session.add(app_ctx.TrackedUrl(url=PUBLIC, frequency='daily', user_id=alice.id))
    make_report(app_ctx, alice)
    app_ctx.db.session.commit()
    assert app_ctx.delete_user('alice@example.com') == 1
    assert [w.user_id for w in app_ctx.Website.query.all()] == [bob.id]
    assert app_ctx.TrackedUrl.query.count() == 0 and app_ctx.Job.query.count() == 0
    with pytest.raises(app_ctx.AccountError):
        app_ctx.delete_user('alice@example.com')


def test_passwords_are_stored_hashed(app_ctx):
    user = make_user(app_ctx)
    assert PASSWORD not in user.password_hash and user.password_hash.startswith(('scrypt:', 'pbkdf2:'))


# ---- upgrading a database made before accounts

def test_old_tracked_url_table_is_rebuilt_to_allow_the_same_url_per_user(app_ctx, tmp_path):
    engine = create_engine(f'sqlite:///{(tmp_path / "old.db").as_posix()}')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE tracked_url (id INTEGER PRIMARY KEY, url VARCHAR(255) NOT NULL, '
                          'frequency VARCHAR(10) NOT NULL, webhook_url VARCHAR(500), last_run_at DATETIME, '
                          'last_status VARCHAR(20), last_error TEXT, created_at DATETIME, UNIQUE (url))'))
        conn.execute(text("INSERT INTO tracked_url (id, url, frequency) VALUES (7, 'https://old.example', 'weekly')"))
    app_ctx._add_missing_columns(engine)
    app_ctx._make_tracked_urls_unique_per_user(engine)
    with engine.begin() as conn:
        assert conn.execute(text('SELECT id, url, frequency, user_id FROM tracked_url')).all() == [
            (7, 'https://old.example', 'weekly', None)]
        for owner in (1, 2):  # now two accounts can track the same site
            conn.execute(text(f"INSERT INTO tracked_url (url, frequency, user_id) VALUES ('https://x.example', 'daily', {owner})"))
        with pytest.raises(IntegrityError):
            conn.execute(text("INSERT INTO tracked_url (url, frequency, user_id) VALUES ('https://x.example', 'daily', 1)"))
    app_ctx._make_tracked_urls_unique_per_user(engine)  # already rebuilt: a no-op


# ---- the session key

def test_a_random_session_key_is_generated_once_and_kept(app_ctx, monkeypatch):
    monkeypatch.delenv('APP_SECRET_KEY', raising=False)
    monkeypatch.setattr(app_ctx.app, 'secret_key', 'placeholder')
    app_ctx._use_stored_secret_key()
    first = app_ctx.app.secret_key
    assert first != 'placeholder' and len(first) >= 32
    app_ctx.app.secret_key = 'something else'
    app_ctx._use_stored_secret_key()
    assert app_ctx.app.secret_key == first


def test_an_explicit_session_key_is_never_replaced(app_ctx, monkeypatch):
    monkeypatch.setenv('APP_SECRET_KEY', 'mine')
    monkeypatch.setattr(app_ctx.app, 'secret_key', 'mine')
    app_ctx._use_stored_secret_key()
    assert app_ctx.app.secret_key == 'mine'


# ---- startup warning

def test_warns_when_reachable_from_elsewhere_with_no_accounts(app_ctx, monkeypatch):
    assert 'create-user' in app_ctx.security_warning('0.0.0.0')
    assert app_ctx.security_warning('127.0.0.1') is None
    make_user(app_ctx)
    assert app_ctx.security_warning('0.0.0.0') is None


def test_require_login_silences_the_warning(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'REQUIRE_LOGIN', True)
    assert app_ctx.security_warning('0.0.0.0') is None


# ---- manage.py

def run_manage(monkeypatch, *argv, passwords=(), answer=''):
    entered = iter(passwords)
    monkeypatch.setattr(manage.getpass, 'getpass', lambda prompt='': next(entered))
    monkeypatch.setattr('builtins.input', lambda prompt='': answer)
    return manage.main(list(argv))


def test_manage_creates_lists_and_deletes_accounts(app_ctx, monkeypatch, capsys):
    assert run_manage(monkeypatch, 'create-user', 'Carol@Example.com', passwords=[PASSWORD, PASSWORD]) == 0
    assert 'Created carol@example.com' in capsys.readouterr().out
    assert run_manage(monkeypatch, 'list-users') == 0
    assert 'carol@example.com' in capsys.readouterr().out
    assert run_manage(monkeypatch, 'set-password', 'carol@example.com', passwords=['another long one'] * 2) == 0
    assert run_manage(monkeypatch, 'delete-user', 'carol@example.com', answer='something else') == 1
    assert app_ctx.User.query.count() == 1
    assert run_manage(monkeypatch, 'delete-user', 'carol@example.com', answer='carol@example.com') == 0
    assert app_ctx.User.query.count() == 0


def test_manage_can_read_the_password_from_stdin_for_scripts(app_ctx, monkeypatch, capsys):
    import io
    monkeypatch.setattr('sys.stdin', io.StringIO(PASSWORD + '\n'))
    assert manage.main(['create-user', 'erin@example.com', '--password-stdin']) == 0
    assert app_ctx.User.query.filter_by(email='erin@example.com').one()
    monkeypatch.setattr('sys.stdin', io.StringIO('short\n'))
    assert manage.main(['set-password', 'erin@example.com', '--password-stdin']) == 1
    assert 'at least' in capsys.readouterr().err


def test_manage_reports_mismatched_passwords_and_unknown_accounts(app_ctx, monkeypatch, capsys):
    assert run_manage(monkeypatch, 'create-user', 'dave@example.com', passwords=[PASSWORD, 'different']) == 1
    assert 'do not match' in capsys.readouterr().err
    assert run_manage(monkeypatch, 'set-password', 'ghost@example.com', passwords=[PASSWORD, PASSWORD]) == 1
    assert 'No account' in capsys.readouterr().err
    assert app_ctx.User.query.count() == 0


# ---- the landing page

def test_the_landing_page_is_for_everyone_who_is_not_signed_in(locked):
    page = locked.get('/')
    assert page.status_code == 200 and b'<h1>' in page.data
    assert b'href="/signup"' not in page.data  # sign-up is off, so no link to it
    assert b'created by its administrator' in page.data


def test_the_landing_page_offers_sign_up_only_when_it_works(client, app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'OPEN_SIGNUP', True)
    monkeypatch.setenv('SMTP_HOST', '')
    assert b'href="/signup"' not in client.get('/').data  # no email, so sign-up cannot work
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    page = client.get('/').data
    assert b'href="/signup"' in page and b'created by its administrator' not in page


def test_signed_in_people_get_the_analyzer_at_the_home_address(locked):
    assert locked.post('/login', data={'email': 'alice@example.com', 'password': PASSWORD}).status_code == 302
    page = locked.get('/')
    assert b'id="myForm"' in page.data and b'<h1>Website Performance Analyzer' not in page.data.replace(b'<h1><svg', b'')


def test_open_single_user_mode_still_opens_straight_into_the_analyzer(client):
    assert b'id="myForm"' in client.get('/').data
