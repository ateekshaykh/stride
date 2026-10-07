"""Production entry point: `waitress-serve --listen=0.0.0.0:8000 wsgi:app`.

Run exactly one process. The job queue, the rate limiter and the crawl scheduler all live in
memory, so a second process would run every scheduled crawl twice and double every rate limit.
Scale with threads (waitress's --threads), not processes."""
from app import app, prepare_database, security_warning, start_scheduler

prepare_database()
start_scheduler()

# A WSGI server is always reachable from beyond this machine, so it needs a password.
warning = security_warning('0.0.0.0')
if warning:
    app.logger.warning(warning)
