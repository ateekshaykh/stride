"""Keeps the server from being used to reach internal addresses (SSRF).

Two layers:
- validate_public_url() rejects bad URLs up front with a readable message.
- install_connection_guard() checks every address a connection actually goes to, so
  redirects, page subresources, link checks, webhooks and DNS tricks are covered too.

Set ALLOW_PRIVATE_URLS=1 to analyze sites on localhost or a private network.
"""
import ipaddress
import os
import socket
from collections.abc import Callable
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

import urllib3.util.connection as _urllib3_connection


class UnsafeAddressError(OSError):
    """A connection would have gone to a non-public address."""


def _private_urls_allowed() -> bool:
    return os.environ.get('ALLOW_PRIVATE_URLS') == '1'


def is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address.split('%', 1)[0])  # drop an IPv6 zone id
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # is_global is false for private, loopback, link-local, carrier-grade NAT, reserved
    # and unspecified ranges (this includes cloud metadata at 169.254.169.254).
    return ip.is_global and not ip.is_multicast


def _resolve(host: str, port: int | None) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def validate_public_url(url: str) -> str | None:
    """Returns an error message if the URL should not be fetched, otherwise None."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return 'That does not look like a valid URL.'
    if parts.scheme not in ('http', 'https'):
        return 'The URL must start with http:// or https://'
    if not parts.hostname:
        return 'The URL has no hostname.'
    if parts.username or parts.password:
        return 'URLs containing a username or password are not allowed.'
    if _private_urls_allowed():
        return None

    try:
        addresses = _resolve(parts.hostname, port or (443 if parts.scheme == 'https' else 80))
    except socket.gaierror:
        return 'Could not resolve that hostname. Check the spelling of the URL.'
    if not addresses or not all(is_public_ip(a) for a in addresses):
        return 'That address points to a private or internal network, which cannot be analyzed.'
    return None


@lru_cache(maxsize=1024)
def host_is_public(host: str) -> bool:
    """For the headless browser's per-request check; cached because pages repeat hosts."""
    if _private_urls_allowed():
        return True
    try:
        addresses = _resolve(host, 443)
    except socket.gaierror:
        return False
    return bool(addresses) and all(is_public_ip(a) for a in addresses)


_original_create_connection: Callable[..., Any] = _urllib3_connection.create_connection

# Endpoints the operator has configured themselves (the error-monitoring server), as (host, port). They
# are exempt from the check so a self-hosted Sentry or GlitchTip on a private address can be reached.
# Only the server's own configuration may add to this; nothing a user types ever does.
_trusted_endpoints: set[tuple[str, int]] = set()


def _endpoint_key(host: object, port: int) -> tuple[str, int]:
    return (str(host).strip('[]').lower(), int(port))


def trust_endpoint(host: object, port: int) -> None:
    """Lets connections to exactly this host and port through, even if it is a private address."""
    _trusted_endpoints.add(_endpoint_key(host, port))


def _guarded_create_connection(address: tuple[str, int], *args: Any, **kwargs: Any) -> Any:
    host, port = address
    if _private_urls_allowed() or _endpoint_key(host, port) in _trusted_endpoints:
        return _original_create_connection(address, *args, **kwargs)

    # Resolve once, validate, then connect to the validated IP itself. Resolving again
    # inside the connect would let a DNS answer change between check and use. TLS still
    # verifies against the original hostname, which urllib3 tracks separately.
    last_error: OSError | None = None
    for ip in _resolve(host.strip('[]'), port):
        if not is_public_ip(ip):
            raise UnsafeAddressError(f'Refusing to connect to non-public address {ip}')
        try:
            return _original_create_connection((ip, port), *args, **kwargs)
        except OSError as exc:
            last_error = exc
    raise last_error or OSError(f'Could not connect to {host}')


def install_connection_guard() -> None:
    _urllib3_connection.create_connection = _guarded_create_connection


# Installed on import so no code path that imports this module can forget to.
install_connection_guard()
