"""A guard for the whole test suite: no test reaches a real site.

Every socket connection to an address outside the loopback network fails at once.
A test that forgets its fake transport then fails instead of sending a request
(docs/politeness.md 12). Name resolution is refused too, so a host name never leaks.

libcurl opens its sockets in C, out of reach of the Python guard. So the real
curl_cffi session is wrapped: it refuses any URL whose host is not loopback. The
pre-commit hook adds a second layer: it runs the suite without a network where the
machine allows it.
"""

import ipaddress
import socket
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import pytest

from collect_prices.http import curl


class RealNetworkError(AssertionError):
    pass


def _is_loopback(address: object) -> bool:
    if isinstance(address, str):
        return True  # a Unix socket path
    if not isinstance(address, tuple) or not address:
        return False
    host = address[0]
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def connect(self: socket.socket, address: object) -> None:
        if not _is_loopback(address):
            raise RealNetworkError(f"a test tried to reach {address!r}")
        return real_connect(self, address)  # ty: ignore[invalid-argument-type]

    def connect_ex(self: socket.socket, address: object) -> int:
        if not _is_loopback(address):
            raise RealNetworkError(f"a test tried to reach {address!r}")
        return real_connect_ex(self, address)  # ty: ignore[invalid-argument-type]

    def getaddrinfo(host: object, *args: object, **kwargs: object) -> list:
        if host not in {"127.0.0.1", "::1", "localhost", None}:
            raise RealNetworkError(f"a test tried to resolve {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    real_getaddrinfo = socket.getaddrinfo
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(curl, "_real_session", _guarded_session(curl._real_session))
    yield


class _GuardedSession:
    """A real curl_cffi session that sends only to the loopback network."""

    def __init__(self, session: Any) -> None:
        self._session = session
        self.cookies = session.cookies

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        host = urlsplit(url).hostname
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise RealNetworkError(f"a test tried to reach {url!r} through curl_cffi")
        return self._session.request(method, url, **kwargs)

    def close(self) -> None:
        self._session.close()


def _guarded_session(real: Any) -> Any:
    return lambda profile: _GuardedSession(real(profile))
