"""Optional outgoing email: password-reset and sign-up confirmation links, deletion notices and the digest.

Off unless SMTP_HOST is set: the "forgot password" page then tells the visitor to ask an
administrator instead of pretending a link went out, and the digest option is not offered.
"""
import os
import smtplib
from email.message import EmailMessage


class MailNotConfigured(Exception):
    """Raised by send() when SMTP_HOST is unset."""


def is_configured(environ=os.environ):
    return bool(environ.get('SMTP_HOST', '').strip())


def send(to, subject, body, environ=os.environ, smtp_class=smtplib.SMTP):
    """Sends a plain-text email through the SMTP server in the environment. Raises
    MailNotConfigured if SMTP_HOST is unset, or whatever smtplib raises on a real failure."""
    host = environ.get('SMTP_HOST', '').strip()
    if not host:
        raise MailNotConfigured
    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = environ.get('SMTP_FROM', '').strip() or 'no-reply@localhost'
    message['To'] = to
    message.set_content(body)
    port = int(environ.get('SMTP_PORT', '587').strip() or 587)
    username = environ.get('SMTP_USERNAME', '').strip()
    with smtp_class(host, port, timeout=15) as smtp:
        if environ.get('SMTP_USE_TLS', '1').strip() != '0':
            smtp.starttls()
        if username:
            smtp.login(username, environ.get('SMTP_PASSWORD', ''))
        smtp.send_message(message)
