"""The Flask app and its database handle, created once so every other module can import them.

Nothing here imports another module of this project except `config` and `logs`, which is what lets
`models`, `jobs`, the route modules and the rest import `app` and `db` without import cycles."""
import os
import secrets
import sqlite3
from datetime import timedelta

from dotenv import load_dotenv
from flask import Flask
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event
from sqlalchemy.engine import Engine
from werkzeug.middleware.proxy_fix import ProxyFix

load_dotenv()  # before config reads the environment

import config  # noqa: E402
import logs  # noqa: E402

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///analysis_results.db')
db = SQLAlchemy(app)
# Schema changes from here on are tracked with Alembic migrations (see migrations/ and
# `python manage.py db-migrate`); schema.prepare_database() still upgrades a database made
# before this existed, then stamps and runs these the same way on every start.
migrate = Migrate(app, db, directory='migrations')

logs.configure_logging()


@event.listens_for(Engine, 'connect')
def _configure_sqlite(dbapi_connection, _record):
    """Two job workers, the scheduler and request threads all write. WAL lets readers proceed
    during a write, and the busy timeout makes a competing writer wait instead of failing
    with "database is locked"."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA busy_timeout=15000')
        cursor.close()


# Behind a reverse proxy every request arrives from the proxy's address; say how many
# proxies to trust so limits apply to the real client rather than to everyone at once.
if config.TRUSTED_PROXY_COUNT > 0:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=config.TRUSTED_PROXY_COUNT)

# Sessions are signed with APP_SECRET_KEY, or with a random key kept in the database when that is
# unset (see schema._use_stored_secret_key).
app.secret_key = os.environ.get('APP_SECRET_KEY') or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',  # a cross-site page cannot make the browser send the cookie on a POST
    SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE') == '1',  # set when served over https
    PERMANENT_SESSION_LIFETIME=timedelta(days=config.SESSION_DAYS),
)
