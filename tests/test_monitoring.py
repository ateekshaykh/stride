"""Error monitoring: off by default, reports real failures, and never sends anything sensitive."""
import json

import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

import monitoring

DSN = 'https://publickey@o0.ingest.sentry.io/1'
PASSWORD = 'correct horse battery'
SECRET = 'hunter2-secret-value'


class Collector(Transport):
    """Stands in for the network: keeps every event the SDK would have sent."""

    def __init__(self):
        super().__init__()
        self.events = []

    def capture_envelope(self, envelope):
        event = envelope.get_event()
        if event:
            self.events.append(event)


@pytest.fixture
def collector(app_ctx):
    transport = Collector()
    assert monitoring.init_monitoring({'SENTRY_DSN': DSN}, transport=transport) is True
    yield transport
    sentry_sdk.get_client().close()
    sentry_sdk.init(dsn=None)  # back to off for the rest of the tests


SOURCE_LINES = ('pre_context', 'context_line', 'post_context')


def without_source(value):
    """The event minus the lines of source code Sentry quotes around each frame. In these tests that
    code is the test itself, which spells out the values being looked for."""
    if isinstance(value, dict):
        return {k: without_source(v) for k, v in value.items() if k not in SOURCE_LINES}
    if isinstance(value, list):
        return [without_source(v) for v in value]
    return value


def text_of(event):
    return json.dumps(without_source(event), default=str)


# ---- off unless asked for

def test_monitoring_is_off_without_a_dsn():
    assert monitoring.init_monitoring({}) is False
    assert monitoring.init_monitoring({'SENTRY_DSN': '   '}) is False
    assert not sentry_sdk.get_client().is_active()


def test_a_bad_sample_rate_leaves_monitoring_off_instead_of_stopping_the_app(caplog):
    assert monitoring.init_monitoring({'SENTRY_DSN': DSN, 'SENTRY_TRACES_SAMPLE_RATE': 'lots'}) is False
    assert any('could not start' in r.message for r in caplog.records)


def test_tagging_a_user_does_nothing_when_monitoring_is_off():
    monitoring.tag_user(5)  # must not raise


# ---- what gets reported

def test_an_unexpected_error_in_a_request_is_reported(client, collector, monkeypatch, app_ctx):
    def broken(*args, **kwargs):
        raise RuntimeError('the assistant exploded')

    monkeypatch.setattr(app_ctx.agent, 'answer_question', broken)
    assert client.post('/ask', json={'question': 'hi'}).status_code == 500
    sentry_sdk.flush()
    [event] = [e for e in collector.events if 'exception' in e]
    assert event['exception']['values'][0]['type'] == 'RuntimeError'
    assert 'the assistant exploded' in text_of(event)


def test_a_failed_background_job_is_reported(app_ctx, collector, monkeypatch):
    def broken(url, allow_partial=False, progress=None):
        raise ValueError('job bug')

    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', broken)
    job = app_ctx._new_job('analyze', 'https://example.com')
    app_ctx._run_analyze_job(job.id, 'https://example.com')
    sentry_sdk.flush()
    assert any('job bug' in text_of(e) for e in collector.events)


def test_a_failed_compare_job_is_reported(app_ctx, collector, monkeypatch):
    def broken(url, allow_partial=False, progress=None):
        raise ValueError('compare bug')

    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', broken)
    job = app_ctx._new_job('compare')
    app_ctx._run_compare_job(job.id, ['https://a.example', 'https://b.example'])
    sentry_sdk.flush()
    assert any('compare bug' in text_of(e) for e in collector.events)


def test_ordinary_user_errors_are_not_reported(client, collector):
    client.post('/analyze', json={'param_name': 'not a url'})       # a 400 the user can fix
    client.get('/no-such-page')                                       # a 404
    client.get('/jobs/99999')
    sentry_sdk.flush()
    assert collector.events == []


# ---- what must never be sent

def test_cookies_headers_body_and_query_string_are_not_sent(client, collector, monkeypatch, app_ctx):
    monkeypatch.setattr(app_ctx.agent, 'answer_question', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom')))
    client.set_cookie('tracking', SECRET)
    client.post('/ask?token=' + SECRET, json={'question': SECRET},
                headers={'Authorization': 'Bearer ' + SECRET, 'X-Api-Key': SECRET})
    sentry_sdk.flush()
    assert collector.events
    for event in collector.events:
        assert SECRET not in text_of(event)


def test_the_password_in_the_login_handler_is_never_sent(app_ctx, collector, monkeypatch):
    app_ctx.create_user('alice@example.com', PASSWORD)
    client = app_ctx.app.test_client()

    def broken(*args, **kwargs):
        raise RuntimeError('hashing failed')

    monkeypatch.setattr(app_ctx.auth, 'check_password_hash', broken)
    assert client.post('/login', data={'email': 'alice@example.com', 'password': SECRET}).status_code == 500
    sentry_sdk.flush()
    assert collector.events
    for event in collector.events:
        assert SECRET not in text_of(event) and 'alice@example.com' not in text_of(event)


def test_the_signed_in_account_is_identified_by_number_only(app_ctx, collector, monkeypatch):
    user, _ = app_ctx.create_user('alice@example.com', PASSWORD)
    client = app_ctx.app.test_client()
    client.post('/login', data={'email': 'alice@example.com', 'password': PASSWORD})
    monkeypatch.setattr(app_ctx.agent, 'answer_question', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom')))
    client.post('/ask', json={'question': 'hi'})
    sentry_sdk.flush()
    [event] = [e for e in collector.events if 'exception' in e]
    assert event['user'] == {'id': str(user.id)}
    assert 'alice@example.com' not in text_of(event)


# ---- the scrubber on its own

def test_the_sdk_is_told_to_collect_none_of_the_optional_data(collector):
    """Cookies, headers, query strings, bodies, user details and local variables are switched off at the source,
    not only scrubbed afterwards."""
    options = sentry_sdk.get_client().options
    collected = options['data_collection']
    assert collected['provided_by_user'] is True
    assert collected['user_info'] is False and collected['stack_frame_variables'] is False
    assert collected['cookies']['mode'] == 'off' and collected['url_query_params']['mode'] == 'off'
    assert collected['http_headers']['request']['mode'] == 'off' and collected['http_bodies'] == []
    assert collected['database_query_data'] is False and collected['queues'] is False
    assert collected['gen_ai'] == {'inputs': False, 'outputs': False}
    assert options['send_default_pii'] is None  # the deprecated option is not used


def test_starting_monitoring_raises_no_deprecation_warning():
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter('error', DeprecationWarning)
        assert monitoring.init_monitoring({'SENTRY_DSN': DSN}, transport=Collector()) is True
    sentry_sdk.get_client().close()
    sentry_sdk.init(dsn=None)


def test_scrub_event_keeps_the_route_and_drops_the_rest():
    event = {
        'request': {'method': 'POST', 'url': 'https://app.example/history?url=secret', 'cookies': {'s': 1},
                    'headers': {'Cookie': 'x'}, 'data': {'password': 'p'}, 'query_string': 'url=secret', 'env': {}},
        'user': {'id': '3', 'email': 'a@b.example', 'ip_address': '1.2.3.4', 'username': 'alice'},
        'exception': {'values': [{'stacktrace': {'frames': [{'function': 'login', 'vars': {'password': 'p'}}]}}]},
    }
    cleaned = monitoring.scrub_event(event)
    assert cleaned['request'] == {'method': 'POST', 'url': 'https://app.example/history'}
    assert cleaned['user'] == {'id': '3'}
    assert 'vars' not in cleaned['exception']['values'][0]['stacktrace']['frames'][0]


def test_scrub_event_copes_with_sparse_events():
    assert monitoring.scrub_event({}) == {}
    assert monitoring.scrub_event({'request': None, 'user': None, 'exception': None}) is not None


# ---- the monitoring server is exempt from the private-address guard

@pytest.mark.parametrize('dsn,host,port', [
    ('https://key@sentry.example.com/1', 'sentry.example.com', 443),
    ('http://key@10.0.0.7/1', '10.0.0.7', 80),
    ('http://key@glitchtip.internal:8000/3', 'glitchtip.internal', 8000),
    ('https://key@o123.ingest.sentry.io:8443/9', 'o123.ingest.sentry.io', 8443),
])
def test_the_configured_server_is_trusted_whatever_its_address(monkeypatch, dsn, host, port):
    import url_safety
    monkeypatch.setattr(url_safety, '_trusted_endpoints', set())
    try:
        assert monitoring.init_monitoring({'SENTRY_DSN': dsn}, transport=Collector()) is True
        assert (host, port) in url_safety._trusted_endpoints
    finally:
        sentry_sdk.init(dsn=None)


def test_no_endpoint_is_trusted_when_monitoring_is_off(monkeypatch):
    import url_safety
    monkeypatch.setattr(url_safety, '_trusted_endpoints', set())
    monitoring.init_monitoring({})
    assert url_safety._trusted_endpoints == set()


# ---- the health check

def test_healthz_says_ok_when_the_database_answers(client):
    response = client.get('/healthz')
    assert response.status_code == 200 and response.get_json() == {'status': 'ok'}


def test_healthz_needs_no_login(client, app_ctx):
    app_ctx.create_user('alice@example.com', PASSWORD)
    assert client.get('/healthz').status_code == 200


def test_healthz_says_unavailable_when_the_database_does_not(client, app_ctx, monkeypatch):
    def down(*args, **kwargs):
        raise RuntimeError('database is gone')

    monkeypatch.setattr(app_ctx.db.session, 'execute', down)
    assert client.get('/healthz').status_code == 503
