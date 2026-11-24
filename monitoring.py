"""Optional error monitoring with Sentry (or any Sentry-compatible service such as GlitchTip).

Off unless SENTRY_DSN is set. What it sends is deliberately small: the exception, its stack trace, the
route, and the numeric id of the signed-in account. It never sends cookies, headers, request bodies,
query strings, IP addresses, email addresses or the values of local variables (the sign-in handler has the
password in one).
"""
import logging
import os
from urllib.parse import urlsplit

import url_safety

REDACTED_REQUEST_FIELDS = ('cookies', 'headers', 'data', 'query_string', 'env')

# What the SDK may collect on its own: none of the optional categories. (This replaces `send_default_pii=False`
# and `include_local_variables=False`, which sentry-sdk 2.74 deprecates; with those the SDK still gathered
# headers and cookies in a filtered mode that scrub_event then had to strip. Here they are off from the start.)
# The exception, its stack trace with source lines, and the route are always sent; the account number is set
# by hand in tag_user().
DATA_COLLECTION = {
    'user_info': False,
    'cookies': {'mode': 'off'},
    'http_headers': {'request': {'mode': 'off'}},
    'http_bodies': [],
    'url_query_params': {'mode': 'off'},
    'graphql': {'document': False, 'variables': False},
    'gen_ai': {'inputs': False, 'outputs': False},
    'database_query_data': False,
    'queues': False,
    'stack_frame_variables': False,
}


def scrub_event(event, hint=None):
    """Drops everything about the request that could carry a secret, keeping only the method and path."""
    request = event.get('request')
    if isinstance(request, dict):
        for field in REDACTED_REQUEST_FIELDS:
            request.pop(field, None)
        url = request.get('url')
        if isinstance(url, str):
            request['url'] = url.split('?', 1)[0]
    user = event.get('user')
    if isinstance(user, dict):
        event['user'] = {key: value for key, value in user.items() if key == 'id'}
    for exception in (event.get('exception') or {}).get('values') or []:
        for frame in (exception.get('stacktrace') or {}).get('frames') or []:
            frame.pop('vars', None)  # belt and braces: local variables are not collected at all
    return event


logger = logging.getLogger(__name__)


def tag_user(user_id):
    """Records which account a request belongs to (its numeric id only). Does nothing when monitoring is off."""
    try:
        import sentry_sdk
    except ImportError:
        return
    if sentry_sdk.get_client().is_active():
        sentry_sdk.set_user({'id': str(user_id)} if user_id is not None else None)


def init_monitoring(environ=os.environ, transport=None):
    """Starts Sentry if SENTRY_DSN is set. Returns whether monitoring is on. `transport` is for tests."""
    dsn = environ.get('SENTRY_DSN', '').strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        from sentry_sdk.integrations.logging import LoggingIntegration
        sample_rate = float(environ.get('SENTRY_TRACES_SAMPLE_RATE', '0') or 0)
    except (ImportError, ValueError):
        logger.warning('SENTRY_DSN is set but monitoring could not start (is sentry-sdk installed, and is '
                       'SENTRY_TRACES_SAMPLE_RATE a number?)', exc_info=True)
        return False

    # The app refuses to connect to private addresses (SSRF protection); the monitoring server is one the
    # operator chose, and a self-hosted one is often on a private address, so it alone is let through.
    parts = urlsplit(dsn)
    if parts.hostname:
        url_safety.trust_endpoint(parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80))

    sentry_sdk.init(
        dsn=dsn,
        environment=environ.get('SENTRY_ENVIRONMENT', 'production'),
        release=environ.get('APP_VERSION') or None,
        traces_sample_rate=sample_rate,
        debug=environ.get('SENTRY_DEBUG') == '1',  # the SDK's own log: shows why a delivery failed
        max_request_body_size='never',
        data_collection=DATA_COLLECTION,
        before_send=scrub_event,
        # app.logger.exception(...) calls, which is how background jobs and the crawl schedule report
        # failures, become Sentry events; lower-level logging only leaves breadcrumbs.
        integrations=[FlaskIntegration(), LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
        transport=transport,
    )
    return True
