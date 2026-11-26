"""Throwaway-mail blocking for sign-up.

Accounts are free and each one gets its own per-account limits, so someone can multiply their allowance with
addresses from services that hand out inboxes to anyone. Refusing those domains makes that a little harder. It
is a seed list of well-known services, not a complete one (new ones appear all the time): add what you see
abusing the site with DISPOSABLE_DOMAINS_EXTRA, and let a wrongly blocked domain through with ALLOWED_EMAIL_DOMAINS.
"""
import config

KNOWN_DISPOSABLE_DOMAINS = frozenset({
    '10minutemail.com', '10minutemail.net', '20minutemail.com', 'burnermail.io', 'discard.email', 'dispostable.com',
    'emailondeck.com', 'fakeinbox.com', 'fakemail.net', 'getairmail.com', 'getnada.com', 'grr.la',
    'guerrillamail.biz', 'guerrillamail.com', 'guerrillamail.de', 'guerrillamail.net', 'guerrillamail.org',
    'guerrillamailblock.com', 'jetable.org', 'maildrop.cc', 'mailcatch.com', 'mailforspam.com', 'mailinator.com',
    'mailnesia.com', 'mailtemp.info', 'mintemail.com', 'moakt.com', 'mohmal.com', 'mytemp.email', 'nada.email',
    'sharklasers.com', 'spam4.me', 'spambox.us', 'tempail.com', 'tempinbox.com', 'tempmail.com', 'tempmail.net',
    'temp-mail.io', 'temp-mail.org', 'tempmailo.com', 'throwawaymail.com', 'trashmail.com', 'trashmail.de',
    'trashmail.net', 'yopmail.com', 'yopmail.fr', 'yopmail.net',
})


def _domains(text):
    return {part.strip().lower().lstrip('@') for part in (text or '').split(',') if part.strip()}


def _matches(domain, listed):
    """True if `domain`, or any domain above it (so mail.mailinator.com counts as mailinator.com), is listed."""
    labels = domain.split('.')
    return any('.'.join(labels[i:]) in listed for i in range(len(labels) - 1))


def is_disposable(email):
    """Whether the address belongs to a throwaway-mail domain. ALLOWED_EMAIL_DOMAINS always wins."""
    domain = email.rsplit('@', 1)[-1].strip().lower().rstrip('.')
    if not domain:
        return False
    if _matches(domain, _domains(config.ALLOWED_EMAIL_DOMAINS)):
        return False
    return _matches(domain, KNOWN_DISPOSABLE_DOMAINS | _domains(config.DISPOSABLE_DOMAINS_EXTRA))
