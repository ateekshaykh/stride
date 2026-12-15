"""Settings read from the environment once, at import. Other modules use them as `config.NAME` (not
`from config import NAME`), so a test can change one and have every user of it see the change."""
import os
from datetime import timedelta

from dotenv import load_dotenv

# Read .env here, not only in core.py: whichever module imports config first decides when the environment is read,
# and a settings file loaded after that is silently ignored. Variables already set (the real environment, a test's
# own values) always win. SKIP_DOTENV=1 turns it off, which the tests use so a developer's .env cannot change them.
if os.environ.get('SKIP_DOTENV') != '1':
    load_dotenv()


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# Abuse limits, per client IP. Set any of these to 0 in .env to turn that limit off.
ANALYZE_LIMIT_PER_HOUR = _env_int('ANALYZE_LIMIT_PER_HOUR', 20)  # a compare of N sites counts as N
ASK_LIMIT_PER_HOUR = _env_int('ASK_LIMIT_PER_HOUR', 60)
TRACK_LIMIT_PER_HOUR = _env_int('TRACK_LIMIT_PER_HOUR', 20)
MAX_PENDING_JOBS = _env_int('MAX_PENDING_JOBS', 10)
MAX_TRACKED_URLS = _env_int('MAX_TRACKED_URLS', 25)
# AI-visibility tracking (visibility.py): the model that is asked (it needs to support web search), how many questions a
# brand may have (each is a paid call every week), and how many brands an account may track (0 turns the feature off).
VISIBILITY_MODEL = os.environ.get('VISIBILITY_MODEL') or os.environ.get('OPENAI_MODEL') or 'gpt-4o-mini'
VISIBILITY_QUESTIONS = _env_int('VISIBILITY_QUESTIONS', 5)
VISIBILITY_MAX_BRANDS = _env_int('VISIBILITY_MAX_BRANDS', 3)
MAX_COMPETITORS_PER_URL = _env_int('MAX_COMPETITORS_PER_URL', 3)  # each is crawled with its tracked URL; 0 turns the feature off
PENDING_JOB_WINDOW = timedelta(minutes=15)  # older "running" jobs are leftovers from a restart
JOB_RETENTION_DAYS = _env_int('JOB_RETENTION_DAYS', 7)            # failed and stuck jobs; 0 keeps them forever
REPORT_RETENTION_DAYS = _env_int('REPORT_RETENTION_DAYS', 30)     # finished reports (the /r/<id> links); 0 keeps forever
WEBSITE_RETENTION_DAYS = _env_int('WEBSITE_RETENTION_DAYS', 180)   # analysis history rows; 0 keeps forever
ANALYSIS_CACHE_MINUTES = _env_int('ANALYSIS_CACHE_MINUTES', 10)  # reuse a finished analysis of the same URL; 0 turns it off
JOB_STALL_MINUTES = _env_int('JOB_STALL_MINUTES', 15)  # a running job silent for this long is given up on
JOB_QUEUE_MINUTES = _env_int('JOB_QUEUE_MINUTES', 30)  # a job still waiting for a worker after this long is too
BACKUP_DIR = os.environ.get('BACKUP_DIR', '').strip()  # set it to have the database backed up automatically
ERASURE_LOG = os.environ.get('ERASURE_LOG', '').strip()  # where deleted accounts are noted; default: beside the SQLite file
BACKUP_KEEP = _env_int('BACKUP_KEEP', 7)  # how many automatic backups to keep
BACKUP_MIN_AGE_HOURS = 20  # a new automatic backup is made when the newest is older than this
COMPARE_PARALLELISM = _env_int('COMPARE_PARALLELISM', 2)  # sites a Compare analyzes at once (each may open a Chromium)
HISTORY_DEFAULT_LIMIT = 200
HISTORY_MAX_LIMIT = 1000
WEBHOOK_SECRET = os.environ.get('ALERT_WEBHOOK_SECRET', '')  # signs alert bodies when set
WEBHOOK_RETRY_DELAYS = (2, 10)  # seconds to wait before each retry of a failed alert
MAX_QUESTION_LENGTH = 2000
MAX_HISTORY_TURN_LENGTH = 4000

# Spend caps, shared by every account and client (unlike the per-client limits above, which
# only stop one caller hogging the app). Each counts actual outside calls, not requests to this
# app: a Compare of N sites can make up to N+1 OpenAI calls, and a tool-calling chat question up
# to MAX_TOOL_ROUNDS. 0 turns a cap off; both are off by default, same as before this existed.
OPENAI_CALLS_PER_DAY = _env_int('OPENAI_CALLS_PER_DAY', 0)
OPENAI_CALLS_PER_MONTH = _env_int('OPENAI_CALLS_PER_MONTH', 0)
TYPESAFE_CALLS_PER_DAY = _env_int('TYPESAFE_CALLS_PER_DAY', 0)
TYPESAFE_CALLS_PER_MONTH = _env_int('TYPESAFE_CALLS_PER_MONTH', 0)
PAGESPEED_CALLS_PER_DAY = _env_int('PAGESPEED_CALLS_PER_DAY', 0)
PAGESPEED_CALLS_PER_MONTH = _env_int('PAGESPEED_CALLS_PER_MONTH', 0)
DAY_SECONDS = 86400
MONTH_SECONDS = 30 * DAY_SECONDS

TRUSTED_PROXY_COUNT = _env_int('TRUSTED_PROXY_COUNT', 0)

# DNS rebinding: a malicious page can point its own domain at 127.0.0.1 and then talk to a
# local copy of this app from the visitor's browser. The browser still sends the page's
# domain as the Host header, so refusing unknown Host values shuts that route. Behind a
# proxy or on another machine, list the names the app is served under in ALLOWED_HOSTS.
ALLOWED_HOSTS = {'localhost', '127.0.0.1', '::1'} | {
    h.strip().lower() for h in os.environ.get('ALLOWED_HOSTS', '').split(',') if h.strip()
}

# Accounts. With no accounts and REQUIRE_LOGIN unset the app is open and single-user (fine on
# localhost); once an account exists, or REQUIRE_LOGIN=1, everything needs a login. Accounts are
# created from the command line (manage.py). Sessions are signed with APP_SECRET_KEY, or with a
# random key kept in the database when that is unset.
REQUIRE_LOGIN = os.environ.get('REQUIRE_LOGIN') == '1'
LOGIN_ATTEMPTS_PER_15_MIN = _env_int('LOGIN_ATTEMPTS_PER_15_MIN', 10)  # per account; per client IP it is 3x
MIN_PASSWORD_LENGTH = 10
SESSION_DAYS = 30
# Self-service password reset by email; see mail.py. Without SMTP_HOST the "forgot password"
# page tells visitors to ask an administrator instead, and set-password still always works.
PASSWORD_RESET_MINUTES = _env_int('PASSWORD_RESET_MINUTES', 60)

FREQUENCY_DELTAS = {'daily': timedelta(days=1), 'weekly': timedelta(weeks=1)}
SCORE_DROP_THRESHOLD = 5

# Open sign-up: anyone who reaches the site can register with an email and password, once they have
# confirmed the address by following a link we email them. Off by default, so an existing install does not
# become open to the world by upgrading; it also needs SMTP_HOST (see mail.py), since the link is the proof.
OPEN_SIGNUP = os.environ.get('OPEN_SIGNUP') == '1'
SIGNUP_LIMIT_PER_HOUR = _env_int('SIGNUP_LIMIT_PER_HOUR', 5)  # per client IP; 0 turns it off
SIGNUP_CONFIRM_HOURS = _env_int('SIGNUP_CONFIRM_HOURS', 24)  # how long a confirmation link works
# Sign-up refuses addresses at throwaway-mail domains (see disposable.py). Comma-separated lists of domains:
DISPOSABLE_DOMAINS_EXTRA = os.environ.get('DISPOSABLE_DOMAINS_EXTRA', '')  # more domains to refuse
ALLOWED_EMAIL_DOMAINS = os.environ.get('ALLOWED_EMAIL_DOMAINS', '')  # domains to accept even if listed or refused above
# The address the site is reached at (https://analyzer.example.com), used for links in emails sent outside a request,
# such as the digest's footer. Optional: without it those emails just say where to find the setting.
PUBLIC_URL = os.environ.get('PUBLIC_URL', '').strip()
# Who runs the site, for the privacy policy and terms (/privacy, /terms). Set both before opening sign-up.
LEGAL_OPERATOR_NAME = os.environ.get('LEGAL_OPERATOR_NAME', '').strip()
LEGAL_CONTACT_EMAIL = os.environ.get('LEGAL_CONTACT_EMAIL', '').strip()
