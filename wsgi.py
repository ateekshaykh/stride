"""Production entry point: `waitress-serve --listen=0.0.0.0:8000 wsgi:app`.

One process with several threads (waitress's --threads) is usually enough. Several processes can
share one database: rate limits, jobs and the crawl schedule are all kept in it, and each tracked
URL is claimed atomically so it is crawled once per period however many schedulers run."""
import signal

from app import security_warning, signup_warnings
from core import app
from jobs import shutdown_now
from maintenance import start_scheduler
from schema import prepare_database

prepare_database()
start_scheduler()

# When the server is stopped (a deploy, `docker stop`), fail the running jobs at once instead of leaving them
# "running" until the sweep notices. Only possible from the main thread, which is where a WSGI server imports this.
if hasattr(signal, 'SIGTERM'):
    try:
        signal.signal(signal.SIGTERM, lambda signum, frame: shutdown_now())
    except ValueError:
        app.logger.info('Not in the main thread, so the SIGTERM handler for running jobs was not installed')

# A WSGI server is always reachable from beyond this machine, so it needs a password.
warning = security_warning('0.0.0.0')  # noqa: S104 (a WSGI server is reachable from anywhere)
if warning:
    app.logger.warning(warning)
for warning in signup_warnings():
    app.logger.warning(warning)
