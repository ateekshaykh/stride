"""The HTML pages, and the health check."""
from flask import Blueprint, jsonify, render_template
from sqlalchemy import text

from accounts import _auth_enabled, _current_user, _is_authenticated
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
    return render_template('index.html', **_page_context(viewer=False))


@pages.route('/r/<public_id>', methods=['GET'])
def report_page(public_id):
    # The same page as '/'; its script sees the /r/<id> address and loads that report. Someone who
    # is not signed in gets the read-only version: the report and nothing else.
    return render_template('index.html', **_page_context(viewer=not _is_authenticated()))
