"""Checks and headers applied to every request: Host, cross-site writes, sign-in, security headers,
error responses."""
import os
from urllib.parse import urlsplit

from flask import jsonify, redirect, request
from werkzeug.exceptions import HTTPException

import config
import monitoring
from accounts import _current_user_id, _is_authenticated
from core import app

# Reachable without logging in: the login page, password reset, static files, and a shared report (read-only).
PUBLIC_ENDPOINTS = {'auth.login_page', 'auth.login', 'auth.logout', 'static', 'analysis.get_report', 'pages.report_page',
                    'pages.healthz', 'auth.forgot_password_page', 'auth.forgot_password',
                    'auth.reset_password_page', 'auth.reset_password', 'auth.signup_page', 'auth.signup',
                    'auth.signup_confirm_page', 'auth.signup_confirm', 'auth.login_2fa_page', 'auth.login_2fa'}


@app.before_request
def _reject_unexpected_host():
    try:
        hostname = urlsplit('//' + request.host).hostname
    except ValueError:
        hostname = None
    if hostname not in config.ALLOWED_HOSTS:
        return jsonify({'error': 'Unrecognized Host header. If this app is served under another '
                                 'name, add it to config.ALLOWED_HOSTS.'}), 400


# Error monitoring is off unless SENTRY_DSN is set (see monitoring.py for what is, and is not, sent).
MONITORING_ON = monitoring.init_monitoring()


@app.before_request
def _tag_monitoring_account():
    monitoring.tag_user(_current_user_id())


# What the browser may load and do on these pages. Scripts come only from this site (there are no inline
# scripts, so an injected <script> or event handler does not run); styles may be inline because the page's
# stylesheet is inline and the scripts set style attributes; nothing may frame the page or send a form
# elsewhere.
CONTENT_SECURITY_POLICY = '; '.join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "connect-src 'self'",
    "font-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
SECURITY_HEADERS = {
    'Content-Security-Policy': CONTENT_SECURITY_POLICY,
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',  # for browsers that predate frame-ancestors
    'Referrer-Policy': 'same-origin',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=(), payment=(), usb=()',
    'Cross-Origin-Opener-Policy': 'same-origin',
}


@app.after_request
def _add_security_headers(response):
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if os.environ.get('COOKIE_SECURE') == '1' or request.is_secure:
        # The operator says this is served over https, so tell browsers never to use http for it.
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    if request.endpoint != 'static':
        # Pages and API answers hold one account's data; no shared cache may keep them.
        response.headers.setdefault('Cache-Control', 'no-store')
    return response


@app.before_request
def _reject_cross_site_writes():
    # SameSite cookies already keep other sites from acting as the user; an Origin that is not
    # this site is refused as well, whether or not a login is configured.
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        origin = request.headers.get('Origin')
        if origin and urlsplit(origin).netloc != request.host:
            return jsonify({'error': 'Cross-site request refused.'}), 403


@app.before_request
def _require_login():
    if _is_authenticated() or request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if request.method == 'GET' and request.path == '/':
        return redirect('/login')
    return jsonify({'error': 'Please sign in.', 'login': '/login'}), 401


@app.errorhandler(HTTPException)
def _http_error(error):
    # The page talks to this server with fetch() and parses JSON, so even a 404 or 405
    # should be JSON rather than Flask's HTML error page.
    return jsonify({'error': error.description or error.name}), error.code


@app.errorhandler(Exception)
def _unexpected_error(error):
    if app.debug:
        raise error  # keep the interactive debugger for local development
    app.logger.exception('Unhandled error on %s %s', request.method, request.path)
    return jsonify({'error': 'Something went wrong on the server. Please try again.'}), 500
