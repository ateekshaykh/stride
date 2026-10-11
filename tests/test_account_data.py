"""Downloading and deleting your own account's data."""
import json

import pytest

from tests.helpers import full_result

PASSWORD = 'correct horse battery'
OTHER = 'a different password'


def make_user(app_ctx, email='alice@example.com', password=PASSWORD):
    return app_ctx.create_user(email, password)[0]


def sign_in(app_ctx, email='alice@example.com', password=PASSWORD):
    client = app_ctx.app.test_client()
    assert client.post('/login', data={'email': email, 'password': password}).status_code == 302
    return client


def add_data(app_ctx, user, url='https://example.com'):
    """One analysis (with a slow resource, a check and a recommendation), a tracked URL and a report."""
    slug = 'rep-' + url.split('//')[1].replace('.', '-')
    site = app_ctx.Website(url=url, load_time=1.5, ttfb=0.2, page_weight=10, total_weight=20, request_count=3,
                           seo_score=80, geo_score=70, pagespeed_score=90, user_id=user.id, report_id=slug)
    app_ctx.db.session.add(site)
    app_ctx.db.session.flush()
    app_ctx.db.session.add_all([
        app_ctx.SlowResource(url=url + '/big.js', load_time=2.0, website_id=site.id),
        app_ctx.Check(category='seo', check_id='title', label='Title', status='pass', detail='ok', website_id=site.id),
        app_ctx.Recommendation(priority=1, issue='Compress images', impact='faster', fix='use webp',
                               website_id=site.id),
        app_ctx.TrackedUrl(url=url, frequency='daily', webhook_url='https://hooks.example.com/x', user_id=user.id),
        app_ctx.Job(job_type='analyze', status='done', url=url, public_id=slug, user_id=user.id,
                    result_data=json.dumps({'url': url, 'seo': {'score': 80}}), finished_at=app_ctx._utcnow()),
    ])
    app_ctx.db.session.commit()
    return site


@pytest.fixture
def two_accounts(app_ctx):
    alice, bob = make_user(app_ctx), make_user(app_ctx, 'bob@example.com', OTHER)
    add_data(app_ctx, alice, 'https://example.com')
    add_data(app_ctx, bob, 'https://python.org')
    return alice, bob


def delete(client, password=PASSWORD, confirm='yes'):
    data = {'current': password}
    if confirm:
        data['confirm'] = confirm
    return client.post('/account/delete', data=data)


# ---- download

def test_export_is_a_json_download_of_this_accounts_data_only(two_accounts, app_ctx):
    response = sign_in(app_ctx).get('/account/export')
    assert response.status_code == 200
    assert 'attachment' in response.headers['Content-Disposition']
    data = response.get_json()
    assert data['account']['email'] == 'alice@example.com'
    assert [a['url'] for a in data['analyses']] == ['https://example.com']
    analysis = data['analyses'][0]
    assert analysis['seoScore'] == 80 and analysis['slowResources'] == [
        {'url': 'https://example.com/big.js', 'loadTime': 2.0}]
    assert analysis['checks'][0]['id'] == 'title' and analysis['recommendations'][0]['fix'] == 'use webp'
    assert data['trackedUrls'][0]['webhookUrl'] == 'https://hooks.example.com/x'
    assert data['reports'][0]['result']['seo']['score'] == 80
    assert 'python.org' not in response.get_data(as_text=True)  # nothing of bob's


def test_export_never_contains_the_password_hash_or_session_token(two_accounts, app_ctx):
    alice = two_accounts[0]
    body = sign_in(app_ctx).get('/account/export').get_data(as_text=True)
    assert alice.password_hash not in body and alice.session_token not in body
    assert 'password' not in body.lower() and 'session' not in body.lower()


def test_export_needs_an_account(client, app_ctx):
    assert client.get('/account/export').status_code == 302  # open single-user mode has no account
    make_user(app_ctx)
    assert client.get('/account/export').status_code == 401


def test_export_is_limited(two_accounts, app_ctx):
    client = sign_in(app_ctx)
    assert [client.get('/account/export').status_code for _ in range(5)] == [200] * 5
    limited = client.get('/account/export')
    assert limited.status_code == 429 and 'Retry-After' in limited.headers


def test_the_account_page_offers_both(two_accounts, app_ctx):
    page = sign_in(app_ctx).get('/account').get_data(as_text=True)
    assert 'href="/account/export"' in page and 'action="/account/delete"' in page


# ---- delete

def test_deleting_removes_the_account_and_everything_it_owns_but_not_anyone_elses(two_accounts, app_ctx):
    response = delete(sign_in(app_ctx))
    assert response.status_code == 302 and response.headers['Location'] == '/login?deleted=1'
    assert [u.email for u in app_ctx.User.query] == ['bob@example.com']
    bob = two_accounts[1]
    for model in (app_ctx.Website, app_ctx.TrackedUrl, app_ctx.Job):
        assert {row.user_id for row in model.query} == {bob.id}
    assert app_ctx.SlowResource.query.count() == app_ctx.Check.query.count() == app_ctx.Recommendation.query.count() == 1


def test_the_person_is_signed_out_and_told(two_accounts, app_ctx):
    client = sign_in(app_ctx)
    delete(client)
    assert client.get('/tracked').status_code == 401
    page = client.get('/login?deleted=1')
    assert b'were deleted' in page.data
    assert b'were deleted' not in client.get('/login').data  # only right after deleting


def test_shared_report_links_stop_working(two_accounts, app_ctx):
    anonymous = app_ctx.app.test_client()
    assert anonymous.get('/reports/rep-example-com').status_code == 200
    delete(sign_in(app_ctx))
    assert anonymous.get('/reports/rep-example-com').status_code == 404


def test_a_wrong_password_deletes_nothing(two_accounts, app_ctx):
    response = delete(sign_in(app_ctx), password='not my password')
    assert response.status_code == 401
    assert app_ctx.User.query.count() == 2 and app_ctx.Website.query.count() == 2


def test_the_box_must_be_ticked(two_accounts, app_ctx):
    assert delete(sign_in(app_ctx), confirm=None).status_code == 400
    assert delete(sign_in(app_ctx), confirm='no').status_code == 400
    assert app_ctx.User.query.count() == 2


def test_guessing_the_password_to_delete_is_throttled_like_signing_in(two_accounts, app_ctx):
    client = sign_in(app_ctx)
    statuses = [delete(client, password='nope').status_code for _ in range(12)]
    assert statuses[0] == 401 and statuses[-1] == 429
    assert app_ctx.User.query.count() == 2


def test_deleting_needs_an_account(client, app_ctx):
    assert client.post('/account/delete', data={'current': 'x', 'confirm': 'yes'}).status_code == 302
    make_user(app_ctx)
    assert client.post('/account/delete', data={'current': 'x', 'confirm': 'yes'}).status_code == 401


def test_the_only_account_cannot_be_deleted_if_that_would_open_the_app(app_ctx):
    make_user(app_ctx)
    response = delete(sign_in(app_ctx))
    assert response.status_code == 400 and b'only account' in response.data
    assert app_ctx.User.query.count() == 1


@pytest.mark.parametrize('setting', ['REQUIRE_LOGIN', 'OPEN_SIGNUP'])
def test_the_only_account_can_be_deleted_when_the_app_stays_closed_anyway(app_ctx, monkeypatch, setting):
    make_user(app_ctx)
    client = sign_in(app_ctx)
    monkeypatch.setattr(app_ctx.config, setting, True)
    assert delete(client).status_code == 302
    assert app_ctx.User.query.count() == 0


def test_a_deleted_accounts_rate_limit_counters_do_not_pass_to_a_new_account(two_accounts, app_ctx):
    alice = two_accounts[0]
    app_ctx.limiter.hit(f'analyze:user{alice.id}', 20, 3600)
    app_ctx.limiter.hit(f'analyze:user{alice.id + 100}', 20, 3600)  # someone else's, must survive
    delete(sign_in(app_ctx))
    keys = {row.key for row in app_ctx.db.session.execute(app_ctx.RateHit.select())}
    assert f'analyze:user{alice.id}' not in keys and f'analyze:user{alice.id + 100}' in keys


def test_the_command_line_delete_does_the_same(two_accounts, app_ctx):
    assert app_ctx.delete_user('alice@example.com') == 1
    assert [u.email for u in app_ctx.User.query] == ['bob@example.com']


# ---- work still running when its account goes away

def test_a_queued_job_whose_account_was_deleted_does_nothing(two_accounts, app_ctx):
    alice = two_accounts[0]
    job = app_ctx.Job(job_type='analyze', status='queued', url='https://example.com', public_id='gone', user_id=alice.id)
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    job_id = job.id
    delete(sign_in(app_ctx))
    app_ctx._run_analyze_job(job_id, 'https://example.com')  # must not raise
    assert app_ctx.Job.query.filter_by(id=job_id).count() == 0


def test_a_result_arriving_after_its_account_was_deleted_is_not_saved(two_accounts, app_ctx, monkeypatch):
    alice = two_accounts[0]
    job = app_ctx.Job(job_type='analyze', status='queued', url='https://example.com', public_id='late', user_id=alice.id)
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    job_id = job.id

    def analyze_then_delete(url, allow_partial=False, progress=None):
        # The account is deleted while the page is being measured.
        app_ctx.app_py.accounts.delete_account(app_ctx.db.session.get(app_ctx.User, alice.id))
        return full_result()

    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', analyze_then_delete)
    app_ctx._run_analyze_job(job_id, 'https://example.com')  # must not raise
    assert app_ctx.Website.query.filter_by(user_id=alice.id).count() == 0


def test_pruning_removes_rows_left_behind_by_a_deleted_account_but_not_single_user_data(app_ctx):
    kept = app_ctx.Website(url='https://kept.example', load_time=1, ttfb=1, page_weight=1, total_weight=1,
                           request_count=1, user_id=None)
    orphan = app_ctx.Website(url='https://orphan.example', load_time=1, ttfb=1, page_weight=1, total_weight=1,
                             request_count=1, user_id=999)
    app_ctx.db.session.add_all([kept, orphan])
    app_ctx.db.session.flush()
    app_ctx.db.session.add_all([
        app_ctx.Check(category='seo', check_id='t', label='T', status='pass', website_id=orphan.id),
        app_ctx.TrackedUrl(url='https://orphan.example', frequency='daily', user_id=999),
        app_ctx.Job(job_type='analyze', status='done', public_id='orphan', user_id=999),
        app_ctx.TrackedUrl(url='https://kept.example', frequency='daily', user_id=None),
    ])
    app_ctx.db.session.commit()
    app_ctx._prune_old_data()
    assert [w.url for w in app_ctx.Website.query] == ['https://kept.example']
    assert app_ctx.Check.query.count() == 0 and app_ctx.Job.query.count() == 0
    assert [t.url for t in app_ctx.TrackedUrl.query] == ['https://kept.example']


# ---- the confirmation email

@pytest.fixture
def mailbox(app_ctx, monkeypatch):
    sent = []
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    monkeypatch.setattr(app_ctx.mail, 'send', lambda to, subject, body, **kw: sent.append((to, subject, body)))
    return sent


def test_deleting_emails_a_confirmation_to_that_address(two_accounts, app_ctx, mailbox):
    delete(sign_in(app_ctx))
    assert len(mailbox) == 1
    to, subject, body = mailbox[0]
    assert to == 'alice@example.com' and 'deleted' in subject.lower()
    assert 'alice@example.com' in body and 'not you' in body  # says what happened and what to do if it was not them


def test_nothing_is_sent_when_nothing_was_deleted(two_accounts, app_ctx, mailbox):
    client = sign_in(app_ctx)
    delete(client, password='not my password')
    delete(client, confirm=None)
    assert mailbox == []


def test_without_smtp_deleting_still_works_and_sends_nothing(two_accounts, app_ctx, monkeypatch):
    sent = []
    monkeypatch.setenv('SMTP_HOST', '')
    monkeypatch.setattr(app_ctx.mail, 'send', lambda *a, **kw: sent.append(a))
    assert delete(sign_in(app_ctx)).status_code == 302
    assert sent == [] and app_ctx.User.query.count() == 1


def test_a_failing_mail_server_does_not_undo_or_block_the_deletion(two_accounts, app_ctx, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise OSError('smtp down')
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    monkeypatch.setattr(app_ctx.mail, 'send', broken)
    response = delete(sign_in(app_ctx))
    assert response.status_code == 302 and response.headers['Location'] == '/login?deleted=1'
    assert [u.email for u in app_ctx.User.query] == ['bob@example.com']
    assert 'deletion notice' in caplog.text

