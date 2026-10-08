import pytest
import requests

import url_safety
from url_safety import UnsafeAddressError, is_public_ip, validate_public_url


@pytest.mark.parametrize('address', [
    '127.0.0.1', '127.1.2.3', '::1', '10.0.0.5', '172.16.0.1', '192.168.1.1',
    '169.254.169.254', '100.64.0.1', '0.0.0.0', '::', '::ffff:127.0.0.1',
    '::ffff:10.0.0.1', 'fe80::1', 'fc00::1', '224.0.0.1', 'fe80::1%eth0',
])
def test_non_public_addresses(address):
    assert not is_public_ip(address)


@pytest.mark.parametrize('address', ['93.184.216.34', '8.8.8.8', '1.1.1.1', '2606:4700:4700::1111'])
def test_public_addresses(address):
    assert is_public_ip(address)


@pytest.mark.parametrize('url', [
    'http://127.0.0.1:8000/',
    'http://localhost:8000/',
    'http://169.254.169.254/latest/meta-data/',
    'http://10.0.0.5/',
    'http://192.168.1.1/admin',
    'http://[::1]/',
    'http://[::ffff:127.0.0.1]/',
    'http://0.0.0.0/',
    'http://2130706433/',  # 127.0.0.1 written as one decimal number
    'http://0x7f.0.0.1/',
])
def test_rejects_internal_urls(url):
    assert validate_public_url(url) is not None


@pytest.mark.parametrize('url,fragment', [
    ('file:///etc/passwd', 'http'),
    ('ftp://example.com/', 'http'),
    ('gopher://example.com/', 'http'),
    ('http:///path', 'hostname'),
    ('https://user:pw@example.com/', 'username'),
    ('https://user@example.com/', 'username'),
    ('http://example.com:99999/', 'valid URL'),
])
def test_rejects_malformed_or_risky_urls(url, fragment):
    assert fragment in validate_public_url(url)


def test_accepts_public_url():
    assert validate_public_url('https://example.com/path?q=1') is None


def test_unresolvable_host_gets_a_readable_error():
    assert 'resolve' in validate_public_url('https://no-such-host-xyz-123.invalid')


def test_rejects_when_any_resolved_address_is_private(monkeypatch):
    # A name that resolves to both a public and an internal address must not pass.
    monkeypatch.setattr(url_safety, '_resolve', lambda host, port: ['93.184.216.34', '10.0.0.1'])
    assert 'private' in validate_public_url('https://split-horizon.test')


def test_override_allows_private_urls(monkeypatch):
    monkeypatch.setenv('ALLOW_PRIVATE_URLS', '1')
    assert validate_public_url('http://127.0.0.1:8000/') is None
    assert validate_public_url('file:///etc/passwd') is not None  # scheme rules still apply


def test_host_is_public(monkeypatch):
    assert url_safety.host_is_public('example.com')
    assert not url_safety.host_is_public('127.0.0.1')
    assert not url_safety.host_is_public('169.254.169.254')
    assert not url_safety.host_is_public('no-such-host-xyz-123.invalid')


def test_host_is_public_respects_override(monkeypatch):
    monkeypatch.setenv('ALLOW_PRIVATE_URLS', '1')
    url_safety.host_is_public.cache_clear()
    assert url_safety.host_is_public('127.0.0.1')


# ---- the connection-level guard

@pytest.fixture
def recorded_connects(monkeypatch):
    calls = []

    def fake_original(address, *args, **kwargs):
        calls.append(address)
        return 'SOCKET'

    monkeypatch.setattr(url_safety, '_original_create_connection', fake_original)
    return calls


def test_guard_installed_on_urllib3():
    import urllib3.util.connection as conn
    assert conn.create_connection is url_safety._guarded_create_connection


def test_guard_connects_to_the_validated_ip_not_the_hostname(recorded_connects):
    # Connecting by IP means the address that was checked is the address that is used.
    assert url_safety._guarded_create_connection(('example.com', 443)) == 'SOCKET'
    assert recorded_connects == [('93.184.216.34', 443)]


def test_guard_refuses_private_address_before_connecting(recorded_connects, monkeypatch):
    monkeypatch.setattr(url_safety, '_resolve', lambda host, port: ['10.0.0.1'])
    with pytest.raises(UnsafeAddressError):
        url_safety._guarded_create_connection(('internal.test', 80))
    assert recorded_connects == []


def test_guard_never_falls_through_to_a_private_address(monkeypatch):
    # Public address fails to connect; the next candidate is private and must be refused.
    monkeypatch.setattr(url_safety, '_resolve', lambda host, port: ['93.184.216.34', '10.0.0.1'])
    attempted = []

    def failing_original(address, *args, **kwargs):
        attempted.append(address[0])
        raise OSError('connection refused')

    monkeypatch.setattr(url_safety, '_original_create_connection', failing_original)
    with pytest.raises(UnsafeAddressError):
        url_safety._guarded_create_connection(('split.test', 80))
    assert attempted == ['93.184.216.34']


def test_guard_override_passes_hostname_through(recorded_connects, monkeypatch):
    monkeypatch.setenv('ALLOW_PRIVATE_URLS', '1')
    url_safety._guarded_create_connection(('localhost', 8000))
    assert recorded_connects == [('localhost', 8000)]


def test_requests_cannot_reach_a_loopback_server(internal_server):
    with pytest.raises(requests.RequestException) as excinfo:
        requests.get(f'http://127.0.0.1:{internal_server.port}/', timeout=5)
    assert 'non-public' in repr(excinfo.value)
    assert internal_server.hits == []


def test_requests_cannot_reach_localhost_by_name(internal_server):
    with pytest.raises(requests.RequestException):
        requests.get(f'http://localhost:{internal_server.port}/', timeout=5)
    assert internal_server.hits == []


def test_override_lets_requests_reach_loopback(internal_server, monkeypatch):
    monkeypatch.setenv('ALLOW_PRIVATE_URLS', '1')
    response = requests.get(f'http://127.0.0.1:{internal_server.port}/', timeout=5)
    assert 'INTERNAL-SECRET' in response.text


# ---- the operator's own endpoints (error monitoring) may be on a private address

def _listening_socket():
    import socket
    server = socket.socket()
    server.bind(('127.0.0.1', 0))
    server.listen(1)
    return server


@pytest.fixture
def no_trusted_endpoints(monkeypatch):
    monkeypatch.setattr(url_safety, '_trusted_endpoints', set())


def test_a_private_address_is_refused_by_default(no_trusted_endpoints):
    server = _listening_socket()
    port = server.getsockname()[1]
    try:
        with pytest.raises(url_safety.UnsafeAddressError):
            url_safety._guarded_create_connection(('127.0.0.1', port))
    finally:
        server.close()


def test_a_trusted_endpoint_can_be_reached_but_only_exactly_that_one(no_trusted_endpoints):
    server = _listening_socket()
    other = _listening_socket()
    port = server.getsockname()[1]
    try:
        url_safety.trust_endpoint('127.0.0.1', port)
        url_safety._guarded_create_connection(('127.0.0.1', port)).close()      # the configured host and port
        with pytest.raises(url_safety.UnsafeAddressError):                       # another port on the same host
            url_safety._guarded_create_connection(('127.0.0.1', other.getsockname()[1]))
        with pytest.raises(url_safety.UnsafeAddressError):                       # another private host
            url_safety._guarded_create_connection(('10.0.0.5', port))
    finally:
        server.close()
        other.close()


def test_trusting_matches_the_host_case_insensitively_and_ignores_ipv6_brackets(no_trusted_endpoints):
    url_safety.trust_endpoint('[::1]', 8080)
    url_safety.trust_endpoint('Sentry.Internal', 9000)
    assert ('::1', 8080) in url_safety._trusted_endpoints
    assert ('sentry.internal', 9000) in url_safety._trusted_endpoints


@pytest.mark.network
def test_public_to_internal_redirect_is_blocked(internal_server):
    try:
        response = requests.get('https://httpbin.org/redirect-to',
                                params={'url': f'http://127.0.0.1:{internal_server.port}/'}, timeout=20)
    except requests.RequestException as exc:
        assert 'non-public' in repr(exc) or 'httpbin' in repr(exc)
    else:
        assert 'INTERNAL-SECRET' not in response.text
    assert internal_server.hits == []


@pytest.mark.network
def test_public_sites_still_reachable():
    assert requests.get('https://example.com', timeout=20).status_code == 200
