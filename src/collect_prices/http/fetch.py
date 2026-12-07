"""The HTTP backends of the ``PoliteClient``: they only move bytes.

A backend sends one GET without following redirects and reads the body within the
size and time limits. Everything else (the budgets, delays, breaker, retries,
challenge detection and the request log) stays in the client, the same for every
backend (docs/politeness.md 2.2). Two backends exist: httpx with the neutral
User-Agent (3.2), and curl_cffi with a fixed Chrome profile (3.4, ``curl.py``).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Protocol

import httpx

from collect_prices.http.clock import Clock


@dataclass(slots=True)
class Transfer:
    """What one request gave: the status and body, or the kind of error."""

    status: int | None = None
    headers: httpx.Headers = field(default_factory=httpx.Headers)
    body: bytes = b""
    downloaded: int = 0
    error_kind: str | None = None


class Fetcher(Protocol):
    def identity_headers(self) -> dict[str, str]:
        """The headers that say who sends the request (User-Agent and the like)."""
        ...

    def send(
        self,
        url: str,
        headers: Mapping[str, str],
        start: float,
        limit: int,
        result: Transfer,
        *,
        method: str = "GET",
        content: bytes | None = None,
    ) -> None:
        """Send one request and fill ``result``; never raise for a network error."""
        ...

    def close(self) -> None: ...


# Section 3.2: the only request headers of the httpx backend, with Host.
ALLOWED_HEADERS = frozenset(
    {
        "host",
        "user-agent",
        "accept",
        "accept-encoding",
        "accept-language",
        "if-none-match",
        "if-modified-since",
    }
)


class HttpxFetcher:
    """The plain backend: no cookies, no proxy, the neutral User-Agent."""

    def __init__(
        self,
        clock: Clock,
        user_agent: str,
        *,
        connect_timeout: float,
        read_timeout: float,
        total_timeout: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._clock = clock
        self._user_agent = user_agent
        self._total_timeout = total_timeout
        if transport is None:
            transport = httpx.HTTPTransport(
                verify=True,
                trust_env=False,
                retries=0,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            )
        self._client = httpx.Client(
            transport=transport,
            trust_env=False,  # no proxy from the environment (section 7)
            follow_redirects=False,  # each hop is checked and counted by the client
            timeout=httpx.Timeout(
                connect=connect_timeout, read=read_timeout, write=read_timeout, pool=connect_timeout
            ),
            # A cookie jar that accepts no cookie: none is stored, none is sent.
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
        )

    def identity_headers(self) -> dict[str, str]:
        return {"User-Agent": self._user_agent}

    def send(
        self,
        url: str,
        headers: Mapping[str, str],
        start: float,
        limit: int,
        result: Transfer,
        *,
        method: str = "GET",
        content: bytes | None = None,
    ) -> None:
        request = self._client.build_request(method, url, headers=headers, content=content)
        # Only the headers of section 3.2, the API headers that the caller gives
        # (13.7, 13.8), and Content-Length for a body: never a default of httpx.
        allowed = ALLOWED_HEADERS | {name.lower() for name in headers}
        if content is not None:
            allowed |= {"content-length"}
        for name in list(request.headers.keys()):
            if name.lower() not in allowed:
                del request.headers[name]
        try:
            response = self._client.send(request, stream=True)
            try:
                result.status = response.status_code
                result.headers = response.headers
                result.body, result.error_kind = self._read_body(response, start, limit)
                result.downloaded = response.num_bytes_downloaded
            finally:
                response.close()
        except httpx.TimeoutException:
            result.error_kind = "timeout"
        except httpx.ConnectError:
            result.error_kind = "connect"
        except httpx.DecodingError:
            result.error_kind = "decoding"
        except httpx.TransportError:
            result.error_kind = "network"

    def _read_body(
        self, response: httpx.Response, start: float, limit: int
    ) -> tuple[bytes, str | None]:
        chunks = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > limit:
                return b"", "too_large"
            if self._clock.monotonic() - start > self._total_timeout:
                return b"", "total_timeout"
            chunks.append(chunk)
        return b"".join(chunks), None

    def close(self) -> None:
        self._client.close()
