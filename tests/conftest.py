"""A guard for the whole test suite: no test reaches a real site.

Every socket connection to an address outside the loopback network fails at once.
A test that forgets its fake transport then fails instead of sending a request
(docs/politeness.md 12). Name resolution is refused too, so a host name never leaks.
"""

import ipaddress
import socket
from collections.abc import Iterator

import pytest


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
    yield
