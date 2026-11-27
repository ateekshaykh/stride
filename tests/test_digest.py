"""Digests: the summary of tracked URLs, how it is delivered, when it is due, and the Account page controls."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

import chat_alerts
import digest

PASSWORD = 'correct horse battery'
SLACK = 'https://hooks.slack.com/services/T000/B000/XXXX'
DISCORD = 'https://discord.com/api/webhooks/123456/token-abc'
NOW = digest._utcnow()


@pytest.fixture
def alice(app_ctx):
    return app_ctx.create_user('alice@example.com', PASSWORD)[0]


@pytest.fixture
def client(app_ctx, alice):
    c = app_ctx.app.test_client()
    assert c.post('/login', data={'email': 'alice@example.com', 'password': PASSWORD}).status_code == 302
    return c


def run(app_ctx, user, url='https://x.test/', ago=timedelta(0), seo=80, geo=70, pagespeed=90, checks=(), **more):
    site = app_ctx.Website(url=url, user_id=user.id, created_at=NOW - ago, load_time=1.0, ttfb=0.2, page_weight=1,
                           total_weight=500_000, request_count=10, lcp=1800, cls=0.02, inp=90, seo_score=seo,
                           geo_score=geo, pagespeed_score=pagespeed, **more)
    app_ctx.db.session.add(site)
    for category, check_id, label, status in checks:
        app_ctx.db.session.add(app_ctx.Check(category=category, check_id=check_id, label=label, status=status,
                                             detail='d', website=site))
    app_ctx.db.session.commit()
    return site


def track(app_ctx, user, url='https://x.test/', **fields):
    tracked = app_ctx.TrackedUrl(url=url, frequency='daily', user_id=user.id, **fields)
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()
    return tracked


def setting(app_ctx, user, frequency='weekly', by_email=True, webhook=None, last_sent=None):
    row = app_ctx.DigestSetting(user_id=user.id, frequency=frequency, by_email=by_email, webhook_url=webhook,
                                last_sent_at=last_sent)
    app_ctx.db.session.add(row)
    app_ctx.db.session.commit()
    return row


# ---- the content

def test_nothing_tracked_means_no_digest(app_ctx, alice):
    run(app_ctx, alice)
    assert digest.build_digest(alice, 'weekly', NOW) is None


def test_scores_come_with_their_change_since_one_period_ago(app_ctx, alice):
    track(app_ctx, alice)
    run(app_ctx, alice, ago=timedelta(days=9), seo=80, geo=70, pagespeed=90)    # before the week: the baseline
    run(app_ctx, alice, ago=timedelta(days=3), seo=10, geo=10, pagespeed=10)    # inside the week: ignored as a baseline
    run(app_ctx, alice, ago=timedelta(0), seo=82, geo=60, pagespeed=90)
    [entry] = digest.build_digest(alice, 'weekly', NOW)
    assert entry['scores'] == 'SEO 82 (+2) · AI search 60 (−10) · PageSpeed 90 (=)'


def test_a_url_younger_than_one_period_is_compared_with_its_first_run(app_ctx, alice):
    track(app_ctx, alice)
    run(app_ctx, alice, ago=timedelta(days=2), seo=70)
    run(app_ctx, alice, ago=timedelta(0), seo=75)
    [entry] = digest.build_digest(alice, 'weekly', NOW)
    assert entry['scores'].startswith('SEO 75 (+5)')


def test_a_first_run_has_no_comparison_and_a_missing_score_is_left_out(app_ctx, alice):
    track(app_ctx, alice)
    run(app_ctx, alice, pagespeed=None)
    [entry] = digest.build_digest(alice, 'weekly', NOW)
    assert entry['scores'] == 'SEO 80 · AI search 70' and entry['why'] == []


def test_a_drop_carries_the_reason_and_failing_checks_are_counted(app_ctx, alice):
    track(app_ctx, alice)
    run(app_ctx, alice, ago=timedelta(days=9), seo=90, checks=[('seo', 'title', 'Title tag', 'pass')])
    run(app_ctx, alice, seo=50, checks=[('seo', 'title', 'Title tag', 'fail'), ('geo', 'llms', 'llms.txt', 'fail'),
                                        ('seo', 'h1', 'Headings', 'warn')])
    [entry] = digest.build_digest(alice, 'weekly', NOW)
    assert entry['why'] == ['Why SEO fell: Title tag pass → fail'] and entry['failing'] == 2


def test_urls_that_could_not_be_analyzed_are_listed_with_the_error(app_ctx, alice):
    track(app_ctx, alice, 'https://down.test/', last_status='error', last_error='Could not connect.')
    track(app_ctx, alice, 'https://new.test/')
    entries = {e['url']: e for e in digest.build_digest(alice, 'daily', NOW)}
    assert entries['https://down.test/']['problem'] == 'Could not connect.'
    assert entries['https://new.test/']['scores'] is None and entries['https://new.test/']['problem'] is None


def test_only_this_accounts_urls_are_included(app_ctx, alice):
    bob = app_ctx.create_user('bob@example.com', PASSWORD)[0]
    track(app_ctx, alice, 'https://mine.test/')
    track(app_ctx, bob, 'https://bobs.test/')
    assert [e['url'] for e in digest.build_digest(alice, 'weekly', NOW)] == ['https://mine.test/']


def test_the_text_reads_cleanly_and_the_title_counts_what_needs_attention():
    entries = [{'url': 'https://a.test/', 'scores': 'SEO 80 (=)', 'failing': 1, 'why': [], 'problem': None, 'status': 'ok'},
               {'url': 'https://b.test/', 'scores': 'SEO 40 (−30)', 'failing': 0, 'why': ['Why SEO fell: Title tag pass → fail'],
                'problem': None, 'status': 'ok'},
               {'url': 'https://c.test/', 'scores': None, 'failing': 0, 'why': [], 'problem': None, 'status': None},
               {'url': 'https://d.test/', 'scores': None, 'failing': 0, 'why': [], 'problem': 'Blocked.', 'status': 'blocked'}]
    assert digest.title_for('weekly', entries) == 'Your weekly website report: 4 sites, 3 need attention'
    assert digest.title_for('daily', entries[:1]) == 'Your daily website report: 1 site, 1 need attention'
    lines = digest.render_lines(entries)
    assert lines[:3] == ['https://a.test/', '  SEO 80 (=)', '  1 check failing']
    assert '  Why SEO fell: Title tag pass → fail' in lines and '  Not analyzed yet.' in lines
    assert '  Last run could not analyze it: Blocked.' in lines and lines[-1] != ''


def test_the_email_footer_says_where_to_change_it(app_ctx, monkeypatch):
    entries = [{'url': 'https://a.test/', 'scores': 'SEO 80', 'failing': 0, 'why': [], 'problem': None, 'status': 'ok'}]
    assert 'Account page.' in digest.render_email('weekly', entries)
    monkeypatch.setattr(app_ctx.config, 'PUBLIC_URL', 'https://wpa.example/')
    assert 'Account page: https://wpa.example/account' in digest.render_email('weekly', entries)


# ---- delivery

@pytest.fixture
def outbox(app_ctx, monkeypatch):
    box = SimpleNamespace(mails=[], posts=[], post_status=200)
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    monkeypatch.setattr(app_ctx.mail, 'send', lambda to, subject, body, **kw: box.mails.append((to, subject, body)))
    monkeypatch.setattr(digest.requests, 'post',
                        lambda url, **kw: box.posts.append((url, kw)) or SimpleNamespace(status_code=box.post_status))
    return box


def test_a_digest_goes_by_email_and_to_slack_when_both_are_chosen(app_ctx, alice, outbox):
    track(app_ctx, alice)
    run(app_ctx, alice)
    sent, why_not = digest.deliver(alice, setting(app_ctx, alice, webhook=SLACK))
    assert sent and why_not is None
    [(to, subject, body)] = outbox.mails
    assert to == 'alice@example.com' and subject.startswith('Your weekly website report') and 'https://x.test/' in body
    [(url, kw)] = outbox.posts
    assert url == SLACK and kw['json']['text'].startswith('*Your weekly website report') and kw['timeout'] == 10


def test_a_discord_digest_cannot_ping_anyone(app_ctx, alice, outbox):
    track(app_ctx, alice, 'https://x.test/@everyone')
    sent, _ = digest.deliver(alice, setting(app_ctx, alice, by_email=False, webhook=DISCORD))
    assert sent and outbox.posts[0][1]['json']['allowed_mentions'] == {'parse': []} and not outbox.mails


def test_nothing_is_sent_for_an_account_that_tracks_nothing(app_ctx, alice, outbox):
    sent, why_not = digest.deliver(alice, setting(app_ctx, alice, webhook=SLACK))
    assert not sent and 'not tracking any URLs' in why_not and not outbox.mails and not outbox.posts


def test_a_failed_channel_is_reported_and_the_other_still_goes(app_ctx, alice, outbox):
    track(app_ctx, alice)
    outbox.post_status = 500
    sent, _ = digest.deliver(alice, setting(app_ctx, alice, webhook=SLACK))
    assert sent and len(outbox.mails) == 1                       # the email went even though Slack refused
    sent, why_not = digest.deliver(alice, SimpleNamespace(frequency='weekly', by_email=False, webhook_url=SLACK))
    assert not sent and 'Slack or Discord message could not be sent' in why_not


def test_email_that_is_not_set_up_is_reported(app_ctx, alice, outbox, monkeypatch):
    track(app_ctx, alice)
    monkeypatch.setenv('SMTP_HOST', '')
    sent, why_not = digest.deliver(alice, SimpleNamespace(frequency='weekly', by_email=True, webhook_url=None))
    assert not sent and 'email is not set up' in why_not


def test_a_mail_error_does_not_escape(app_ctx, alice, outbox, monkeypatch):
    track(app_ctx, alice)
    monkeypatch.setattr(app_ctx.mail, 'send', lambda *a, **k: (_ for _ in ()).throw(OSError('smtp down')))
    sent, why_not = digest.deliver(alice, SimpleNamespace(frequency='weekly', by_email=True, webhook_url=None))
    assert not sent and 'could not be sent' in why_not


def test_the_chat_message_body_for_a_title_and_lines():
    assert chat_alerts.message_body('slack', 'T <1>', ['a & b']) == {'text': '*T &lt;1&gt;*\na &amp; b'}
    discord = chat_alerts.message_body('discord', 'T', ['x' * 3000])
    assert len(discord['content']) <= chat_alerts.DISCORD_LIMIT and discord['allowed_mentions'] == {'parse': []}


# ---- when it is due

def test_only_due_digests_are_sent_and_each_only_once(app_ctx, alice, outbox):
    track(app_ctx, alice)
    run(app_ctx, alice)
    row = setting(app_ctx, alice, last_sent=NOW - timedelta(days=8))
    digest.run_due_digests(NOW)
    assert len(outbox.mails) == 1
    digest.run_due_digests(NOW + timedelta(minutes=5))              # the next hourly check: not due again
    assert len(outbox.mails) == 1
    assert app_ctx.db.session.get(app_ctx.DigestSetting, row.id).last_sent_at == NOW
    digest.run_due_digests(NOW + timedelta(days=7, minutes=1))
    assert len(outbox.mails) == 2


def test_a_digest_that_is_not_due_yet_or_is_off_is_left_alone(app_ctx, alice, outbox):
    track(app_ctx, alice)
    bob = app_ctx.create_user('bob@example.com', PASSWORD)[0]
    track(app_ctx, bob)
    setting(app_ctx, alice, last_sent=NOW - timedelta(days=2))        # weekly, sent two days ago
    setting(app_ctx, bob, frequency='off', last_sent=None)
    digest.run_due_digests(NOW)
    assert outbox.mails == []


def test_a_daily_digest_is_due_after_a_day(app_ctx, alice, outbox):
    track(app_ctx, alice)
    setting(app_ctx, alice, frequency='daily', last_sent=NOW - timedelta(hours=25))
    digest.run_due_digests(NOW)
    assert len(outbox.mails) == 1


def test_a_second_process_cannot_claim_the_same_digest(app_ctx, alice):
    row = setting(app_ctx, alice, last_sent=NOW - timedelta(days=8))
    period = timedelta(weeks=1)
    assert digest._claim(row.id, period, NOW) is True
    assert digest._claim(row.id, period, NOW) is False


def test_one_accounts_failure_does_not_stop_the_others(app_ctx, alice, outbox, monkeypatch):
    bob = app_ctx.create_user('bob@example.com', PASSWORD)[0]
    for user in (alice, bob):
        track(app_ctx, user)
        setting(app_ctx, user, last_sent=NOW - timedelta(days=8))
    real = digest.deliver

    def flaky(user, row, frequency=None):
        if user.email == 'alice@example.com':
            raise RuntimeError('boom')
        return real(user, row, frequency)
    monkeypatch.setattr(digest, 'deliver', flaky)
    digest.run_due_digests(NOW)
    assert [m[0] for m in outbox.mails] == ['bob@example.com']


def test_the_scheduler_has_an_hourly_digest_job_that_calls_run_due_digests(app_ctx, monkeypatch):
    import maintenance
    jobs = []

    class FakeScheduler:
        def add_job(self, function, trigger, **options):
            jobs.append((function.__name__, trigger, options))

        def start(self):
            pass

    monkeypatch.setattr(maintenance, 'BackgroundScheduler', FakeScheduler)
    maintenance.start_scheduler()
    assert ('_run_digests', 'interval', {'minutes': 60}) in jobs
    called = []
    monkeypatch.setattr(digest, 'run_due_digests', lambda: called.append(True))
    maintenance._run_digests()
    assert called == [True]


# ---- the Account page

def test_the_account_page_shows_the_form_with_the_saved_choices(app_ctx, alice, client, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    setting(app_ctx, alice, frequency='daily', by_email=True, webhook=SLACK)
    html = client.get('/account').get_data(as_text=True)
    assert 'action="/account/digest"' in html and '<option value="daily" selected>' in html
    assert 'name="by_email" value="1" checked' in html and SLACK in html and 'Send me one now' in html


def test_without_email_on_the_server_the_email_option_is_not_offered(app_ctx, alice, client, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', '')
    html = client.get('/account').get_data(as_text=True)
    assert 'name="by_email"' not in html and 'action="/account/digest"' in html and 'Send me one now' not in html


def save(client, **form):
    return client.post('/account/digest', data=form)


def test_saving_turns_it_on_and_stamps_the_time_so_the_first_is_a_period_away(app_ctx, alice, client, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    response = save(client, frequency='weekly', by_email='1', webhook_url=SLACK)
    assert response.status_code == 200 and b'arrives in a week' in response.data
    row = app_ctx.DigestSetting.query.filter_by(user_id=alice.id).one()
    assert (row.frequency, row.by_email, row.webhook_url) == ('weekly', True, SLACK)
    assert row.last_sent_at is not None and abs((row.last_sent_at - digest._utcnow()).total_seconds()) < 60


def test_saving_the_same_frequency_again_does_not_postpone_the_next_digest(app_ctx, alice, client, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    earlier = NOW - timedelta(days=5)
    setting(app_ctx, alice, frequency='weekly', by_email=True, last_sent=earlier)
    save(client, frequency='weekly', by_email='1')
    assert app_ctx.DigestSetting.query.one().last_sent_at == earlier
    save(client, frequency='daily', by_email='1')                      # a different frequency starts over
    assert app_ctx.DigestSetting.query.one().last_sent_at > earlier


def test_switching_it_off_keeps_the_settings_but_stops_the_digest(app_ctx, alice, client, outbox):
    track(app_ctx, alice)
    setting(app_ctx, alice, webhook=SLACK, last_sent=NOW - timedelta(days=30))
    assert b'switched off' in save(client, frequency='off', webhook_url=SLACK).data
    assert app_ctx.DigestSetting.query.one().frequency == 'off'
    digest.run_due_digests(NOW)
    assert outbox.mails == [] and outbox.posts == []


@pytest.mark.parametrize('form,message', [
    ({'frequency': 'hourly', 'webhook_url': SLACK}, b'Choose off, daily or weekly'),
    ({'frequency': 'weekly', 'webhook_url': 'https://hooks.example/alert'}, b'Slack or Discord incoming-webhook'),
    ({'frequency': 'weekly', 'webhook_url': 'https://hooks.slack.com.evil.example/services/T/B/X'}, b'Slack or Discord incoming-webhook'),
    ({'frequency': 'weekly'}, b'Choose where it goes'),
])
def test_bad_choices_are_refused_with_a_message_and_nothing_is_saved(app_ctx, alice, client, form, message):
    response = save(client, **form)
    assert response.status_code == 400 and message in response.data
    assert app_ctx.DigestSetting.query.count() == 0


def test_the_email_choice_is_refused_when_the_server_cannot_send_email(app_ctx, alice, client, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', '')
    response = save(client, frequency='weekly', by_email='1')
    assert response.status_code == 400 and b'cannot send email' in response.data


def test_send_now_sends_and_says_so(app_ctx, alice, client, outbox):
    track(app_ctx, alice)
    setting(app_ctx, alice, webhook=SLACK)
    response = client.post('/account/digest/send')
    assert response.status_code == 200 and b'Sent.' in response.data
    assert len(outbox.mails) == 1 and len(outbox.posts) == 1


def test_send_now_explains_why_nothing_went(app_ctx, alice, client, outbox):
    assert b'Save where the digest should go first' in client.post('/account/digest/send').data
    setting(app_ctx, alice, webhook=SLACK)
    response = client.post('/account/digest/send')            # nothing is tracked
    assert response.status_code == 400 and b'not tracking any URLs' in response.data


def test_send_now_is_limited(app_ctx, alice, client, outbox):
    track(app_ctx, alice)
    setting(app_ctx, alice, webhook=SLACK)
    codes = [client.post('/account/digest/send').status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_the_digest_endpoints_need_a_sign_in(app_ctx, alice):
    anonymous = app_ctx.app.test_client()
    for path in ('/account/digest', '/account/digest/send'):
        assert anonymous.post(path, data={'frequency': 'weekly'}).status_code == 401


# ---- the account's own data

def test_the_digest_is_in_the_export_and_gone_after_deleting_the_account(app_ctx, alice, client):
    setting(app_ctx, alice, webhook=SLACK, last_sent=NOW)
    exported = json.loads(client.get('/account/export').data)
    assert exported['digest']['frequency'] == 'weekly' and exported['digest']['webhookUrl'] == SLACK
    app_ctx.create_user('bob@example.com', PASSWORD)   # deleting the only account is refused
    assert client.post('/account/delete', data={'current': PASSWORD, 'confirm': 'yes'}).status_code == 302
    assert app_ctx.DigestSetting.query.count() == 0


def test_an_account_with_no_digest_exports_none(app_ctx, alice, client):
    assert json.loads(client.get('/account/export').data)['digest'] is None


def test_backups_are_scrubbed_of_the_digest_row_too(app_ctx, alice, tmp_path):
    import backup
    setting(app_ctx, alice, webhook=SLACK)
    snapshot = tmp_path / 'b.db'
    backup._snapshot(backup.database_path(app_ctx.db.engine), snapshot)
    assert backup.scrub_account(snapshot, 'alice@example.com') is True
    import sqlite3
    db = sqlite3.connect(snapshot)
    try:
        assert db.execute('SELECT count(*) FROM digest_setting').fetchone() == (0,)
    finally:
        db.close()
    assert b'hooks.slack.com' not in snapshot.read_bytes()
