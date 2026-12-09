"""Score-drop alerts shaped for Slack and Discord.

A tracked URL's alert goes to a webhook address. Slack and Discord incoming webhooks refuse the app's own JSON, so when
the address is theirs the alert is sent in the shape they accept (a plain message); any other address still gets the
app's signed JSON. The host is matched exactly, never as a substring, so `hooks.slack.com.evil.example` is not Slack.
"""
from urllib.parse import urlsplit

SLACK_HOSTS = {'hooks.slack.com', 'hooks.slack-gov.com'}
DISCORD_HOSTS = {'discord.com', 'discordapp.com', 'canary.discord.com', 'ptb.discord.com'}
DISCORD_LIMIT = 2000  # characters in one Discord message


def kind_of(webhook_url):
    """'slack', 'discord' or None (the generic JSON webhook) for this address."""
    parts = urlsplit(webhook_url or '')
    host = (parts.hostname or '').lower()
    if parts.scheme == 'https' and host in SLACK_HOSTS and parts.path.startswith('/services/'):
        return 'slack'
    if parts.scheme == 'https' and host in DISCORD_HOSTS and parts.path.startswith('/api/webhooks/'):
        return 'discord'
    return None


def _scores(payload):
    names = (('SEO', 'seoScore'), ('AI search', 'geoScore'), ('PageSpeed', 'pagespeedScore'),
             ('Accessibility', 'a11yScore'))
    return ' · '.join(f'{label} {payload[key]}' for label, key in names if payload.get(key) is not None)


def _slack_escape(text):
    # Slack treats & < > as control characters in a message.
    return str(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _lines(payload, escape):
    lines = [f'Score alert for {escape(payload["url"])}']
    lines += [f'• {escape(issue)}' for issue in payload['issues']]
    lines += [escape(reason) for reason in payload.get('why') or []]
    scores = _scores(payload)
    if scores:
        lines.append(scores)
    return lines


def slack_body(payload):
    lines = _lines(payload, _slack_escape)
    lines[0] = f'*{lines[0]}*'
    return {'text': '\n'.join(lines)}


def discord_body(payload):
    text = '\n'.join(_lines(payload, str))
    if len(text) > DISCORD_LIMIT:
        text = text[:DISCORD_LIMIT - 1].rstrip() + '…'
    # allowed_mentions: a tracked address such as .../@everyone must not ping anyone.
    return {'content': text, 'allowed_mentions': {'parse': []}}


def message_body(kind, title, lines):
    """A plain message (a title and lines of text) in the shape Slack or Discord accepts."""
    if kind == 'slack':
        return {'text': '\n'.join([f'*{_slack_escape(title)}*', *(_slack_escape(line) for line in lines)])}
    text = '\n'.join([title, *lines])
    if len(text) > DISCORD_LIMIT:
        text = text[:DISCORD_LIMIT - 1].rstrip() + '…'
    return {'content': text, 'allowed_mentions': {'parse': []}}


def body_for(kind, payload):
    return slack_body(payload) if kind == 'slack' else discord_body(payload)
