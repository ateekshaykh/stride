"""The Flask app: puts the pieces together and starts the server.

The work is split by what it does:

| Module | Role |
|---|---|
| `config.py` | Settings read from the environment |
| `core.py` | The Flask `app` and the `db` handle |
| `models.py` | Database tables, the rate-limit table and its limiter |
| `schema.py` | Creating and upgrading the schema at startup |
| `accounts.py` | Who is signed in; creating, re-passwording and deleting accounts |
| `security.py` | Host check, cross-site check, sign-in requirement, security headers, error responses |
| `limits.py` | Rate limits, spend caps, the "too busy" check |
| `jobs.py` | Running Analyze and Compare in the background; interrupted jobs |
| `maintenance.py` | Retention, automatic backups and the scheduler |
| `auth.py`, `pages.py`, `analysis.py`, `tracking.py` | Blueprints: the routes |

Run it with `python app.py`; a production server imports `wsgi.py` instead."""
import os

import accounts
import analysis
import auth
import limits  # noqa: F401  (wires the spend caps into agent.py and pagespeed_insights.py)
import maintenance
import pages
import schema
import security  # noqa: F401  (attaches the request hooks and error handlers to the app)
import tracking
from core import app

# Registering is all that is left to do here; each module has already attached its hooks and error
# handlers to `app` by being imported.
for blueprint in (auth.auth, pages.pages, analysis.analysis, tracking.tracking):
    app.register_blueprint(blueprint)

LOOPBACK_HOSTS = ('127.0.0.1', 'localhost', '::1')


def server_settings(environ=os.environ):
    """Where to listen, whether to run in debug mode, and a warning if that combination is risky.

    Bind to localhost unless told otherwise. The Werkzeug debugger lets anyone who can reach
    it run code, so debug defaults on only for a loopback bind (handy for local development)
    and must be requested explicitly with FLASK_DEBUG=1 for anything else."""
    host = environ.get('HOST', '127.0.0.1')
    is_loopback = host in LOOPBACK_HOSTS
    debug = environ.get('FLASK_DEBUG', '1' if is_loopback else '0') == '1'
    warning = None
    if debug and not is_loopback:
        warning = f'WARNING: debug mode is on while listening on {host}; anyone who can reach this port can run code.'
    return {'host': host, 'port': int(environ.get('PORT', 8000)), 'debug': debug, 'warning': warning}


def security_warning(host=None):
    """With no accounts the app is open; say so when it can be reached from elsewhere."""
    host = host if host is not None else server_settings()['host']
    if host in LOOPBACK_HOSTS:
        return None
    with app.app_context():
        if accounts._auth_enabled():
            return None
    return (f'WARNING: listening on {host} with no accounts and REQUIRE_LOGIN unset; anyone who can reach '
            'this port can run analyses and see every report. Create an account: python manage.py create-user EMAIL')


def should_start_scheduler(debug, environ=os.environ):
    """The debug reloader runs this file in a watcher process and a child process; only the
    child (marked by WERKZEUG_RUN_MAIN) should run the scheduler, or crawls happen twice."""
    return not debug or environ.get('WERKZEUG_RUN_MAIN') == 'true'


def main():
    schema.prepare_database()

    settings = server_settings()
    if settings['warning']:
        print(settings['warning'])
    if security_warning(settings['host']):
        print(security_warning(settings['host']))
    app.debug = settings['debug']

    if should_start_scheduler(settings['debug']):
        maintenance.start_scheduler()

    app.run(debug=settings['debug'], host=settings['host'], port=settings['port'])


if __name__ == '__main__':
    main()
