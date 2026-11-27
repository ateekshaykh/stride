"""Score-drop alerts in the shape Slack and Discord accept."""
import json
from types import SimpleNamespace

import pytest

import chat_alerts

SLACK = 'https://hooks.slack.com/services/T000/B000/XXXX'
DISCORD = 'https://discord.com/api/webhooks/123456/token-abc'
PAYLOAD = {'url': 'https://x.test/', 'issues': ['SEO score dropped from 84 to 76', 'Title tag regressed from pass to fail'],
           'seoScore': 76, 'geoScore': 64, 'pagespeedScore': None}


@pytest.mark.parametrize('url,kind', [
    (SLACK, 'slack'),
    ('https://hooks.slack-gov.com/services/T/B/X', 'slack'),
    (DISCORD, 'discord'),
    ('https://discordapp.com/api/webhooks/1/t', 'discord'),
    ('https://ptb.discord.com/api/webhooks/1/t', 'discord'),
    ('https://hooks.example/alert', None),
    ('https://hooks.slack.com.evil.example/services/T/B/X', None),   # the host must match exactly
    ('https://evil.example/hooks.slack.com/services/T/B/X', None),
    ('https://hooks.slack.com/other/path', None),                    # not an incoming-webhook address
    ('https://discord.com/channels/1/2', None),
    ('http://hooks.slack.com/services/T/B/X', None),                 # only https
    ('', None), (None, None),
])
def test_the_kind_comes_from_the_exact_host_and_path(url, kind):
    assert chat_alerts.kind_of(url) == kind


def test_a_slack_message_lists_the_issues_and_scores_and_escapes_control_characters():
    payload = {**PAYLOAD, 'url': 'https://x.test/?a=1&b=<2>'}
    text = chat_alerts.slack_body(payload)['text']
    assert text.splitlines()[0] == '*Score alert for https://x.test/?a=1&amp;b=&lt;2&gt;*'
    assert '• SEO score dropped from 84 to 76' in text and '• Title tag regressed from pass to fail' in text
    assert text.splitlines()[-1] == 'SEO 76 · AI search 64'  # a missing score is left out, not shown as None


def test_a_discord_message_cannot_ping_anyone():
    body = chat_alerts.discord_body({**PAYLOAD, 'url': 'https://x.test/@everyone'})
    assert body['allowed_mentions'] == {'parse': []}
    assert '@everyone' in body['content'] and body['content'].startswith('Score alert for https://x.test/@everyone')


def test_a_long_discord_message_is_cut_to_the_limit():
    body = chat_alerts.discord_body({**PAYLOAD, 'issues': ['x' * 500] * 10})
    assert len(body['content']) <= chat_alerts.DISCORD_LIMIT and body['content'].endswith('…')


# ---- through the real sender

class Sent:
    def __init__(self):
        self.calls = []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return SimpleNamespace(status_code=200)


@pytest.fixture
def sent(app_ctx, monkeypatch):
    recorder = Sent()
    monkeypatch.setattr(app_ctx.requests, 'post', recorder.post)
    monkeypatch.setattr(app_ctx.config, 'WEBHOOK_SECRET', 's3cret')
    return recorder


def send(app_ctx, url):
    site = SimpleNamespace(seo_score=76, geo_score=64, pagespeed_score=91)
    app_ctx._send_webhook_alert(url, 'https://x.test/', site, ['SEO score dropped from 84 to 76'])


def test_a_slack_webhook_gets_a_slack_message_and_no_signature(app_ctx, sent):
    send(app_ctx, SLACK)
    [(url, kw)] = sent.calls
    body = json.loads(kw['data'])
    assert url == SLACK and set(body) == {'text'} and 'SEO score dropped from 84 to 76' in body['text']
    assert 'X-WPA-Signature' not in kw['headers'] and kw['headers']['Content-Type'] == 'application/json'


def test_a_discord_webhook_gets_a_discord_message(app_ctx, sent):
    send(app_ctx, DISCORD)
    [(url, kw)] = sent.calls
    body = json.loads(kw['data'])
    assert url == DISCORD and set(body) == {'content', 'allowed_mentions'} and 'PageSpeed 91' in body['content']


def test_any_other_webhook_still_gets_the_signed_json(app_ctx, sent):
    send(app_ctx, 'https://hooks.example/a')
    [(_url, kw)] = sent.calls
    body = json.loads(kw['data'])
    assert body['issues'] == ['SEO score dropped from 84 to 76'] and body['seoScore'] == 76
    assert kw['headers']['X-WPA-Signature'].startswith('sha256=')


def test_the_retry_rules_apply_to_chat_webhooks_too(app_ctx, monkeypatch):
    statuses = iter([503, 200])
    calls = []
    monkeypatch.setattr(app_ctx.requests, 'post', lambda url, **kw: calls.append(url) or SimpleNamespace(status_code=next(statuses)))
    monkeypatch.setattr(app_ctx.time, 'sleep', lambda seconds: None)
    send(app_ctx, SLACK)
    assert len(calls) == 2
