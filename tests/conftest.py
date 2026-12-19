"""Shared fixtures.

The environment is set up before `app` is ever imported: the app reads its database URL
and API keys at import time, and tests must never touch the real database or spend quota.
"""
import atexit
import http.server
import os
import shutil
import tempfile
import threading
from datetime import timedelta

import pytest

_tmp_dir = tempfile.mkdtemp(prefix='wpa_tests_')
atexit.register(shutil.rmtree, _tmp_dir, ignore_errors=True)
os.environ['SKIP_DOTENV'] = '1'  # a developer's .env must not change what the tests see
os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(_tmp_dir, 'test.db').replace('\\', '/')
# Empty values win over a developer's .env (load_dotenv never overrides existing variables),
# so no test can call OpenAI, PageSpeed or Jev by accident.
os.environ['OPENAI_API_KEY'] = ''
os.environ['PAGESPEED_API_KEY'] = ''
os.environ['TYPESAFE_API_KEY'] = ''
os.environ['SMTP_HOST'] = ''  # tests that want it configured set it themselves
os.environ.pop('REQUIRE_LOGIN', None)  # the app is open unless a test creates an account
os.environ['APP_SECRET_KEY'] = ''
os.environ.pop('ALLOW_PRIVATE_URLS', None)

import url_safety  # noqa: E402

# Hostnames that tests treat as public without needing DNS.
FAKE_PUBLIC_HOSTS = {
    'example.com', 'www.example.com', 'python.org', 'github.com', 'public.test',
    'a.example', 'b.example', 'c.example', 'd.example', 'hooks.example',
}
FAKE_PUBLIC_IP = '93.184.216.34'


@pytest.fixture(autouse=True)
def fake_dns(request, monkeypatch):
    """Deterministic, offline name resolution. Tests marked `network` or `live` get real DNS."""
    url_safety.host_is_public.cache_clear()
    if request.node.get_closest_marker('network') or request.node.get_closest_marker('live'):
        yield
        return
    real_resolve = url_safety._resolve

    def resolve(host, port):
        if host in FAKE_PUBLIC_HOSTS:
            return [FAKE_PUBLIC_IP]
        return real_resolve(host, port)

    monkeypatch.setattr(url_safety, '_resolve', resolve)
    yield
    url_safety.host_is_public.cache_clear()


@pytest.fixture
def internal_server():
    """A real HTTP server on loopback that records every request it receives."""
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            self.wfile.write(b'<h1>INTERNAL-SECRET</h1>')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield type('Internal', (), {'port': server.server_address[1], 'hits': hits})
    server.shutdown()
    server.server_close()


class AppModules:
    """One object to reach everything the app's modules define, so a test can say `app_ctx.Job` or
    `app_ctx.config.REQUIRE_LOGIN` without caring which file it lives in.

    Reading finds the name in the first module that has it. Setting is refused: a name copied into
    another module (`from jobs import executor`) would not see a change made here, so a test has to
    patch the module that owns it (`app_ctx.config`, `app_ctx.tracking`, ...), and a patch aimed at
    the wrong one fails loudly instead of quietly doing nothing."""

    def __init__(self, **modules):
        object.__setattr__(self, '_by_name', modules)
        object.__setattr__(self, '_search', [modules[n] for n in (
            'core', 'config', 'models', 'schema', 'accounts', 'security', 'limits', 'jobs', 'maintenance',
            'auth', 'pages', 'analysis', 'tracking', 'logs', 'app_py')])

    def __getattr__(self, name):
        if name in self._by_name:
            return self._by_name[name]
        for module in self._search:
            if hasattr(module, name):
                return getattr(module, name)
        raise AttributeError(name)

    def __setattr__(self, name, value):
        raise AttributeError(f'cannot set {name!r} here: patch the module that owns it, e.g. app_ctx.config or app_ctx.jobs')


@pytest.fixture(scope='session')
def appmod():
    from werkzeug.security import generate_password_hash

    import accounts
    import analysis
    import app as app_py
    import auth
    import config
    import core
    import jobs
    import limits
    import logs
    import maintenance
    import models
    import pages
    import performance_analyzer
    import schema
    import security
    import tracking
    # Real password hashing is deliberately slow; tests make dozens of accounts, so use a cheap
    # (but still salted and checked the same way) hash here.
    fast = lambda password: generate_password_hash(password, method='pbkdf2:sha256:1')  # noqa: E731
    auth.generate_password_hash = fast
    accounts.generate_password_hash = fast
    auth._DUMMY_PASSWORD_HASH = fast('placeholder')
    modules = AppModules(
        accounts=accounts, analysis=analysis, app_py=app_py, auth=auth, config=config, core=core, jobs=jobs,
        limits=limits, logs=logs, maintenance=maintenance, models=models, pages=pages, performance_analyzer=performance_analyzer,
        schema=schema, security=security, tracking=tracking)
    with core.app.app_context():
        core.db.create_all()
    return modules


@pytest.fixture
def app_ctx(appmod):
    """Clean database and fresh rate limiter for each test, inside an app context."""
    with appmod.app.app_context():
        for model in (appmod.SlowResource, appmod.Check, appmod.Recommendation,
                      appmod.Website, appmod.Job, appmod.TrackedUrl, appmod.PasswordReset, appmod.SignupRequest, appmod.LoginSession, appmod.RecoveryCode, appmod.DigestSetting, appmod.CompetitorSnapshot, appmod.Competitor, appmod.VisibilityAnswer, appmod.VisibilityRun, appmod.VisibilityQuestion, appmod.VisibilityBrand,
                      appmod.User,
                      appmod.AppSetting):
            appmod.db.session.query(model).delete()
        appmod.db.session.commit()
        appmod.db.session.execute(appmod.RateHit.delete())
        appmod.db.session.commit()
        appmod._jobs_in_flight.clear()  # job ids are reused once the tables are emptied
        yield appmod
        appmod.db.session.remove()


@pytest.fixture
def client(app_ctx, monkeypatch):
    """Test client whose background work is recorded instead of run."""
    submitted = []
    monkeypatch.setattr(app_ctx.executor, 'submit', lambda fn, *args, **kw: submitted.append((fn.__name__, args)))
    test_client = app_ctx.app.test_client()
    test_client.submitted = submitted
    return test_client


@pytest.fixture
def fake_jev(monkeypatch):
    """A configured Jev that records its calls and answers from `.answers`; set `.reply` to a FakeJevReply or an
    exception to make the call go wrong."""
    import jev
    from tests.helpers import FakeJevReply

    class Calls(list):
        answers: dict = {}
        reply = None

    made = Calls()

    def post(url, **kwargs):
        made.append((url, kwargs))
        if isinstance(made.reply, Exception):
            raise made.reply
        return made.reply or FakeJevReply({'answers': made.answers})

    monkeypatch.setenv('TYPESAFE_API_KEY', 'ts-test')
    monkeypatch.delenv('JEV_MODEL', raising=False)
    monkeypatch.setattr(jev.requests, 'post', post)
    monkeypatch.setattr(jev, 'spend_ok', None)
    return made


@pytest.fixture
def age_all_jobs(app_ctx):
    def _age(hours):
        for job in app_ctx.Job.query.all():
            job.created_at = app_ctx._utcnow() - timedelta(hours=hours)
        app_ctx.db.session.commit()
    return _age
