"""The HTML pages, and the health check."""
from flask import Blueprint, jsonify, render_template
from sqlalchemy import text

import agent
import mail
from accounts import _auth_enabled, _current_user, _is_authenticated, signup_available
from core import app, db

pages = Blueprint('pages', __name__)


def _page_context(viewer):
    user = _current_user()
    return {'viewer': viewer, 'auth_enabled': _auth_enabled(), 'user_email': user.email if user else None}


@pages.route('/healthz', methods=['GET'])
def healthz():
    """For uptime monitors and the container health check: answers 200 only if the database does."""
    try:
        db.session.execute(text('SELECT 1'))
    except Exception:
        app.logger.exception('Health check: the database did not answer')
        return jsonify({'status': 'unavailable'}), 503
    return jsonify({'status': 'ok'})


@pages.route('/', methods=['GET'])
def home():
    # The analyzer for anyone signed in (and for the open single-user mode, where nobody needs to be);
    # everyone else gets the landing page, which leads to signing in or, when it is on, signing up.
    if _is_authenticated():
        return render_template('index.html', **_page_context(viewer=False))
    # The recommendations, comparison summaries and Ask AI need an OPENAI_API_KEY; the page only promises them when set.
    # Digests go to a chat channel anywhere, and by email only when the server can send it.
    return render_template('landing.html', signup=signup_available(), ai=agent.is_configured(), email=mail.is_configured())


@pages.route('/r/<public_id>', methods=['GET'])
def report_page(public_id):
    # The same page as '/'; its script sees the /r/<id> address and loads that report. Someone who
    # is not signed in gets the read-only version: the report and nothing else.
    return render_template('index.html', **_page_context(viewer=not _is_authenticated()))
