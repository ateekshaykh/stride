"""Error monitoring over a real HTTP connection.

test_monitoring.py uses a stand-in transport. These tests use the SDK's own transport against a small
local server that behaves like Sentry's ingest endpoint, so what is checked is what would really leave the
machine: the request, its headers, and the body. (They cannot show that a particular Sentry project accepts
it; `python manage.py sentry-test` does that with your own DSN.)
"""
import gzip
import http.server
import json
import threading

import pytest
import sentry_sdk

import monitoring

SECRET = 'hunter2-wire-secret'


class IngestHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        encoding = self.headers.get('Content-Encoding')
        if encoding == 'gzip':
            body = gzip.decompress(body)
        elif encoding == 'br':  # the SDK uses Brotli when it is installed, gzip otherwise
            import brotli
            body = brotli.decompress(body)
        elif encoding:
            raise AssertionError(f'unexpected Content-Encoding {encoding}')
        self.server.received.append({'path': self.path, 'headers': dict(self.headers), 'body': body})
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"id": "ok"}')

    def log_message(self, *args):
        pass


def events_in(requests):
    """The JSON payloads of every event item in the envelopes that arrived."""
    found = []
    for request in requests:
        lines = request['body'].split(b'\n')
        # envelope: header line, then (item header, item payload) pairs
        for item_header, payload in zip(lines[1::2], lines[2::2], strict=False):
            if json.loads(item_header).get('type') == 'event':
                found.append(json.loads(payload))
    return found


@pytest.fixture
def ingest():
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), IngestHandler)
    server.received = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def real_transport(app_ctx, ingest):
    dsn = f'http://publickey@127.0.0.1:{ingest.server_address[1]}/42'
    assert monitoring.init_monitoring({'SENTRY_DSN': dsn, 'SENTRY_ENVIRONMENT': 'wire-test'}) is True
    yield ingest
    sentry_sdk.get_client().close()
    sentry_sdk.init(dsn=None)


def test_an_error_reaches_the_ingest_endpoint_over_http(client, real_transport, monkeypatch, app_ctx):
    monkeypatch.setattr(app_ctx.agent, 'answer_question', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('wire boom')))
    assert client.post('/ask', json={'question': 'hi'}).status_code == 500
    sentry_sdk.flush(timeout=10)

    [request] = [r for r in real_transport.received if events_in([r])]
    assert request['path'] == '/api/42/envelope/'  # the project id from the DSN
    assert 'sentry_key=publickey' in request['headers'].get('X-Sentry-Auth', '')
    [event] = events_in(real_transport.received)
    assert event['environment'] == 'wire-test'
    assert event['exception']['values'][0]['type'] == 'RuntimeError'
    assert 'wire boom' in json.dumps(event)


def test_nothing_sensitive_is_on_the_wire(client, real_transport, monkeypatch, app_ctx):
    monkeypatch.setattr(app_ctx.agent, 'answer_question', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom')))
    client.set_cookie('tracking', SECRET)
    client.post(f'/ask?token={SECRET}', json={'question': SECRET},
                headers={'Authorization': f'Bearer {SECRET}', 'X-Api-Key': SECRET})
    sentry_sdk.flush(timeout=10)

    assert real_transport.received, 'nothing was sent'
    assert events_in(real_transport.received), 'the body was not readable as an envelope, so the check below would prove nothing'
    for request in real_transport.received:
        # the raw bytes of the request body (compression undone), not just the parsed event
        assert SECRET.encode() not in request['body']
    # What was kept of the request is only its method and path. (Sentry's own notes saying a field was
    # removed name the field, e.g. "Cookie", but carry no value, so names are not what to look for.)
    for event in events_in(real_transport.received):
        request = event.get('request', {})
        assert not {'cookies', 'headers', 'data', 'query_string', 'env'} & set(request), request
        assert '?' not in request.get('url', '')


def test_the_login_password_is_not_on_the_wire(app_ctx, real_transport, monkeypatch):
    app_ctx.create_user('alice@example.com', 'correct horse battery')
    client = app_ctx.app.test_client()
    monkeypatch.setattr(app_ctx.auth, 'check_password_hash', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('hash')))
    client.post('/login', data={'email': 'alice@example.com', 'password': SECRET})
    sentry_sdk.flush(timeout=10)
    assert events_in(real_transport.received), 'nothing readable was sent'
    assert all(SECRET.encode() not in r['body'] for r in real_transport.received)


def test_a_failed_job_is_sent_over_http(app_ctx, real_transport, monkeypatch):
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda *a, **k: (_ for _ in ()).throw(ValueError('job wire bug')))
    job = app_ctx._new_job('analyze', 'https://example.com')
    app_ctx._run_analyze_job(job.id, 'https://example.com')
    sentry_sdk.flush(timeout=10)
    assert any('job wire bug' in json.dumps(e) for e in events_in(real_transport.received))


def test_an_unreachable_ingest_server_never_breaks_the_app(app_ctx, client, monkeypatch):
    # Nothing is listening on this port: reporting fails, and the request must still be answered.
    assert monitoring.init_monitoring({'SENTRY_DSN': 'http://publickey@127.0.0.1:9/1'}) is True
    try:
        monkeypatch.setattr(app_ctx.agent, 'answer_question', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('x')))
        response = client.post('/ask', json={'question': 'hi'})
        assert response.status_code == 500 and 'Something went wrong' in response.get_json()['error']
        sentry_sdk.flush(timeout=3)
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init(dsn=None)


# ---- manage.py sentry-test, the command to run with your own DSN

def run_sentry_test(tmp_path, dsn):
    import os
    import subprocess
    import sys
    env = {**os.environ, 'DATABASE_URL': f'sqlite:///{(tmp_path / "t.db").as_posix()}', 'SENTRY_DSN': dsn,
           'APP_SECRET_KEY': 'test'}
    return subprocess.run([sys.executable, 'manage.py', 'sentry-test'], capture_output=True, text=True,
                          env=env, timeout=120)


def test_the_sentry_test_command_delivers_an_event_to_a_private_server(tmp_path, ingest):
    result = run_sentry_test(tmp_path, f'http://publickey@127.0.0.1:{ingest.server_address[1]}/7')
    assert result.returncode == 0, result.stderr
    messages = [e.get('logentry', {}).get('message') or e.get('message') for e in events_in(ingest.received)]
    assert 'Test event from "manage.py sentry-test"' in messages
    assert 'queued' in result.stdout


def test_the_sentry_test_command_explains_when_there_is_no_dsn(tmp_path):
    result = run_sentry_test(tmp_path, '')
    assert result.returncode == 1 and 'SENTRY_DSN is not set' in result.stderr

