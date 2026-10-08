"""Security headers on every response, and the page staying free of what a strict CSP would block."""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def directives(csp):
    return {part.split()[0]: part.split()[1:] for part in csp.split(';') if part.strip()}


# ---- every kind of response carries them

@pytest.mark.parametrize('method,path,status', [
    ('get', '/', 200), ('get', '/login', 200), ('get', '/static/js/main.js', 200), ('get', '/healthz', 200),
    ('get', '/r/anything', 200), ('get', '/reports/missing', 404), ('get', '/no/such/page', 404),
    ('post', '/analyze', 400), ('get', '/jobs/12345', 404),
])
def test_every_response_has_the_security_headers(client, method, path, status):
    response = getattr(client, method)(path, json={}) if method == 'post' else client.get(path)
    assert response.status_code == status
    for name in ('Content-Security-Policy', 'X-Content-Type-Options', 'X-Frame-Options', 'Referrer-Policy',
                 'Permissions-Policy', 'Cross-Origin-Opener-Policy'):
        assert name in response.headers, f'{name} missing on {method.upper()} {path}'


def test_headers_are_there_on_a_redirect_a_login_error_and_a_server_error(client, app_ctx, monkeypatch):
    app_ctx.create_user('alice@example.com', 'correct horse battery')
    assert 'Content-Security-Policy' in client.get('/').headers                                   # redirect to /login
    assert 'Content-Security-Policy' in client.post('/login', data={'email': 'x', 'password': 'y'}).headers   # 401
    monkeypatch.setattr(app_ctx.agent, 'answer_question', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('x')))
    app_ctx.db.session.execute(app_ctx.User.__table__.delete())
    app_ctx.db.session.commit()
    assert client.post('/ask', json={'question': 'hi'}).status_code == 500
    assert 'Content-Security-Policy' in client.post('/ask', json={'question': 'hi'}).headers      # 500


# ---- what the policy says

def test_scripts_may_only_come_from_this_site_and_nothing_inline(client):
    policy = directives(client.get('/').headers['Content-Security-Policy'])
    assert policy['script-src'] == ["'self'"]               # no 'unsafe-inline', no 'unsafe-eval', no other host
    assert "'unsafe-eval'" not in client.get('/').headers['Content-Security-Policy']


def test_the_page_cannot_be_framed_load_plugins_or_post_elsewhere(client):
    policy = directives(client.get('/').headers['Content-Security-Policy'])
    assert policy['frame-ancestors'] == ["'none'"]
    assert policy['object-src'] == ["'none'"]
    assert policy['form-action'] == ["'self'"]
    assert policy['base-uri'] == ["'self'"]
    assert policy['default-src'] == ["'self'"]
    assert client.get('/').headers['X-Frame-Options'] == 'DENY'


def test_connections_stay_on_this_site(client):
    assert directives(client.get('/').headers['Content-Security-Policy'])['connect-src'] == ["'self'"]


def test_other_headers(client):
    headers = client.get('/').headers
    assert headers['X-Content-Type-Options'] == 'nosniff'
    assert headers['Referrer-Policy'] == 'same-origin'
    assert 'camera=()' in headers['Permissions-Policy'] and 'microphone=()' in headers['Permissions-Policy']


# ---- caching

@pytest.mark.parametrize('path', ['/', '/login', '/healthz', '/jobs/1', '/reports/x'])
def test_pages_and_api_answers_are_never_stored_by_a_cache(client, path):
    assert client.get(path).headers['Cache-Control'] == 'no-store'


def test_static_files_keep_normal_caching(client):
    assert client.get('/static/js/main.js').headers.get('Cache-Control') != 'no-store'


def test_an_existing_cache_control_is_not_overridden(app_ctx):
    response = app_ctx.app.make_response(('x', 200, {'Cache-Control': 'max-age=60'}))
    with app_ctx.app.test_request_context('/'):
        assert app_ctx._add_security_headers(response).headers['Cache-Control'] == 'max-age=60'


# ---- HSTS only when it is really https

def test_no_hsts_over_plain_http_by_default(client):
    assert 'Strict-Transport-Security' not in client.get('/').headers


def test_hsts_when_the_request_is_https(app_ctx):
    response = app_ctx.app.test_client().get('/healthz', base_url='https://localhost')
    assert response.headers['Strict-Transport-Security'].startswith('max-age=')


def test_hsts_when_the_operator_says_it_is_served_over_https(client, monkeypatch):
    monkeypatch.setenv('COOKIE_SECURE', '1')
    assert 'Strict-Transport-Security' in client.get('/healthz').headers


# ---- the templates must stay compatible with the policy

TEMPLATES = sorted((ROOT / 'templates').glob('*.html'))


@pytest.mark.parametrize('template', TEMPLATES, ids=lambda p: p.name)
def test_templates_have_no_inline_scripts(template):
    text = template.read_text(encoding='utf-8')
    inline = [m for m in re.findall(r'<script\b[^>]*>', text, re.I) if 'src=' not in m]
    assert inline == [], 'an inline <script> would be blocked by the policy'


@pytest.mark.parametrize('template', TEMPLATES, ids=lambda p: p.name)
def test_templates_have_no_inline_event_handlers_or_javascript_urls(template):
    text = template.read_text(encoding='utf-8')
    assert re.findall(r'\s(on[a-z]+)\s*=', text, re.I) == []
    assert 'javascript:' not in text.lower()


def test_the_page_scripts_have_no_inline_event_handlers_either():
    for path in (ROOT / 'static' / 'js').glob('*.js'):
        source = path.read_text(encoding='utf-8')
        assert not re.search(r'\bon(click|load|error|submit|change)\s*=\s*["\\\\]', source), path.name
        assert 'eval(' not in source and 'new Function(' not in source, path.name
