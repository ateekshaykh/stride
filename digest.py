"""Digests: a summary of an account's tracked URLs, by email and/or to a Slack or Discord channel.

Each account chooses off (the default), daily or weekly. When one is due the app compares every tracked URL's latest
run with the run from about one period earlier and writes what moved: the three scores with their change, the scores
that dropped with the reason (the same explanation the alerts give), and the URLs that could not be analyzed. A
digest with nothing tracked is not sent. It is plain text, so it reads the same in a mail client and in chat.

Several processes may run the scheduler, so a digest is claimed with one conditional update (as scheduled crawls are)
and only the process that wins sends it. Switching a digest on stamps the time, so the first one arrives a full period
later and not at the next hourly check.
"""
import requests
from flask import Blueprint, redirect, request
from sqlalchemy import or_

import chat_alerts
import config
import limits
import mail
import url_safety
from accounts import _current_user
from budgets import current_breaches, issue_text
from competitors import comparison_for, summary_lines
from core import app, db
from models import DigestSetting, TrackedUrl, User, Website, _utcnow
from tracking import _explain_regression

digest = Blueprint('digest', __name__)

FREQUENCIES = ('off', 'daily', 'weekly')
MAX_URLS = 25  # keeps one message readable and inside Discord's length limit
SCORES = (('SEO', 'seo_score'), ('AI search', 'geo_score'), ('PageSpeed', 'pagespeed_score'),
          ('Accessibility', 'a11y_score'))


def _change(before, now):
    if before is None or now is None:
        return ''
    return ' (=)' if now == before else f' ({now - before:+d})'.replace('-', '−')


def _scores_line(latest, baseline):
    parts = []
    for label, attribute in SCORES:
        now = getattr(latest, attribute)
        if now is not None:
            parts.append(f'{label} {now}{_change(getattr(baseline, attribute) if baseline else None, now)}')
    return ' · '.join(parts) or 'No scores yet'


def _entry(tracked, period, now):
    """What happened to one tracked URL: its latest run, compared with the newest run from before this period."""
    runs = (Website.query.filter_by(url=tracked.url, user_id=tracked.user_id).order_by(Website.id.desc()).all())
    latest = runs[0] if runs else None
    baseline = next((r for r in runs[1:] if r.created_at and r.created_at <= now - period), None)
    if baseline is None and len(runs) > 1:
        baseline = runs[-1]   # younger than one period: compare with its first run instead
    failing = [c for c in latest.checks if c.status == 'fail'] if latest else []
    return {
        'url': tracked.url,
        'scores': _scores_line(latest, baseline) if latest else None,
        'failing': len(failing),
        'why': _explain_regression(baseline, latest) if latest and baseline else [],
        'rivals': summary_lines(comparison_for(tracked)) if latest else [],
        'budget': [issue_text(item) for item in current_breaches(tracked)] if latest else [],
        'problem': tracked.last_error if tracked.last_status in ('error', 'blocked') else None,
        'status': tracked.last_status,
    }


def build_digest(user, frequency, now=None):
    """The digest for one account as a list of per-URL entries, or None when it tracks nothing."""
    now = now or _utcnow()
    period = config.FREQUENCY_DELTAS[frequency]
    tracked = TrackedUrl.query.filter_by(user_id=user.id).order_by(TrackedUrl.url).limit(MAX_URLS).all()
    if not tracked:
        return None
    return [_entry(t, period, now) for t in tracked]


def needs_attention(entries):
    return sum(1 for e in entries if e['why'] or e['problem'] or e['failing'] or e.get('budget'))


def render_lines(entries):
    lines = []
    for entry in entries:
        lines.append(entry['url'])
        if entry['scores'] is None:
            lines.append('  Not analyzed yet.')
        else:
            lines.append(f'  {entry["scores"]}')
            if entry['failing']:
                lines.append(f'  {entry["failing"]} check{"s" if entry["failing"] != 1 else ""} failing')
        lines += [f'  {reason}' for reason in entry['why']]
        lines += [f'  {sentence}' for sentence in entry.get('budget', [])]
        lines += [f'  Versus competitors: {sentence}' for sentence in entry.get('rivals', [])]
        if entry['problem']:
            lines.append(f'  Last run could not analyze it: {entry["problem"]}')
        lines.append('')
    return lines[:-1] if lines else lines


def title_for(frequency, entries):
    attention = needs_attention(entries)
    noun = 'site' if len(entries) == 1 else 'sites'
    return f'Your {frequency} website report: {len(entries)} {noun}' + (f', {attention} need attention' if attention else '')


def render_email(frequency, entries):
    footer = ('You get this because you turned on the digest for your account. Change or switch it off on your '
              'Account page' + (f': {config.PUBLIC_URL.rstrip("/")}/account' if config.PUBLIC_URL else '.'))
    return '\n'.join([title_for(frequency, entries), '', *render_lines(entries), '', footer, ''])


def _post_chat(url, kind, title, lines):
    body = chat_alerts.message_body(kind, title, lines)
    try:
        response = requests.post(url, json=body, timeout=10)
    except requests.RequestException as exc:
        app.logger.warning('Digest to %s failed: %s', url.split('/')[2], exc)
        return False
    if response.status_code >= 400:
        app.logger.warning('Digest to %s failed: HTTP %s', url.split('/')[2], response.status_code)
        return False
    return True


def deliver(user, setting, frequency=None):
    """Sends the digest by every channel the account chose. Returns (sent anywhere, why not), where `why not` is None
    when something went out. Nothing is sent for an account that tracks nothing."""
    frequency = frequency or setting.frequency
    entries = build_digest(user, frequency)
    if entries is None:
        return False, 'You are not tracking any URLs yet, so there is nothing to summarize.'
    sent, failed = 0, []
    if setting.by_email:
        if not mail.is_configured():
            failed.append('email is not set up on this server')
        else:
            try:
                mail.send(user.email, title_for(frequency, entries), render_email(frequency, entries))
                sent += 1
            except Exception:
                app.logger.exception('Sending a digest email to account %s failed', user.id)
                failed.append('the email could not be sent')
    kind = chat_alerts.kind_of(setting.webhook_url)
    if setting.webhook_url and kind:
        if _post_chat(setting.webhook_url, kind, title_for(frequency, entries), render_lines(entries)):
            sent += 1
        else:
            failed.append('the Slack or Discord message could not be sent')
    if sent:
        return True, None
    return False, '; '.join(failed) or 'no delivery channel is chosen.'


def _claim(setting_id, period, now):
    """Marks a digest as sent now, but only if it is still due: one statement, so exactly one process wins."""
    claimed = (DigestSetting.query
               .filter(DigestSetting.id == setting_id,
                       or_(DigestSetting.last_sent_at.is_(None), DigestSetting.last_sent_at <= now - period))
               .update({'last_sent_at': now}, synchronize_session=False))
    db.session.commit()
    return claimed == 1


def run_due_digests(now=None):
    """The scheduled job: sends every digest that is due. One account's failure never stops the rest."""
    with app.app_context():
        now = now or _utcnow()
        for setting in DigestSetting.query.filter(DigestSetting.frequency.in_(('daily', 'weekly'))).all():
            period = config.FREQUENCY_DELTAS[setting.frequency]
            if setting.last_sent_at and now - setting.last_sent_at < period:
                continue
            if not _claim(setting.id, period, now):
                continue   # another process took it
            try:
                user = db.session.get(User, setting.user_id)
                if user:
                    deliver(user, setting)
            except Exception:
                db.session.rollback()
                app.logger.exception('Sending the digest for account %s failed', setting.user_id)


# ---- the Account page's controls

def _setting_for(user):
    return DigestSetting.query.filter_by(user_id=user.id).first()


def view_for(user):
    """What the Account page needs to draw the digest form."""
    setting = _setting_for(user)
    return {'frequency': setting.frequency if setting else 'off', 'by_email': bool(setting and setting.by_email),
            'webhook_url': (setting.webhook_url if setting else None) or '', 'mail_available': mail.is_configured()}


def _back_to_account(user, message=None, error=None, status=200):
    from auth import _account_page  # imported here: auth imports this module's view_for
    return _account_page(user, error=error, message=message, status=status)


@digest.route('/account/digest', methods=['POST'])
def save_digest():
    user = _current_user()
    if user is None:
        return redirect('/')
    frequency = request.form.get('frequency', 'off')
    by_email = request.form.get('by_email') == '1'
    webhook_url = (request.form.get('webhook_url') or '').strip() or None
    if frequency not in FREQUENCIES:
        return _back_to_account(user, error='Choose off, daily or weekly.', status=400)
    if webhook_url:
        if len(webhook_url) > 500 or chat_alerts.kind_of(webhook_url) is None:
            return _back_to_account(user, error='The digest webhook must be a Slack or Discord incoming-webhook address '
                                                '(https://hooks.slack.com/services/... or https://discord.com/api/webhooks/...).',
                                    status=400)
        problem = url_safety.validate_public_url(webhook_url)
        if problem:
            return _back_to_account(user, error=f'Webhook URL: {problem}', status=400)
    if frequency != 'off':
        if by_email and not mail.is_configured():
            return _back_to_account(user, error='This server cannot send email, so the email option is unavailable.', status=400)
        if not by_email and not webhook_url:
            return _back_to_account(user, error='Choose where it goes: your email address, a Slack or Discord webhook, or both.',
                                    status=400)

    setting = _setting_for(user)
    if setting is None:
        setting = DigestSetting(user_id=user.id, frequency='off', by_email=False)
        db.session.add(setting)
    if frequency != 'off' and (setting.frequency != frequency):
        setting.last_sent_at = _utcnow()   # the first one is a full period from now
    setting.frequency, setting.by_email, setting.webhook_url = frequency, by_email, webhook_url
    db.session.commit()
    message = 'Digest switched off.' if frequency == 'off' else f'Digest saved. The first {frequency} one arrives in a {"day" if frequency == "daily" else "week"}.'
    return _back_to_account(user, message=message)


@digest.route('/account/digest/send', methods=['POST'])
def send_digest_now():
    user = _current_user()
    if user is None:
        return redirect('/')
    if limits._rate_limited('digest-now', 3, 1, 'test digests') is not None:
        return _back_to_account(user, error='That is enough test digests for now. Try again in a while.', status=429)
    setting = _setting_for(user)
    if setting is None or (not setting.by_email and not setting.webhook_url):
        return _back_to_account(user, error='Save where the digest should go first.', status=400)
    sent, why_not = deliver(user, setting, setting.frequency if setting.frequency != 'off' else 'weekly')
    if sent:
        return _back_to_account(user, message='Sent. Check your inbox or channel.')
    return _back_to_account(user, error=f'Nothing was sent: {why_not}', status=400)
