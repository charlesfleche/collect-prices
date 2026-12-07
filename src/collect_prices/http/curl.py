"""The impersonating HTTP backend: curl_cffi with one fixed Chrome profile per site
group (docs/politeness.md 3.4).

It only moves bytes. The ``PoliteClient`` keeps every rule: budgets, delays, the
breaker, retries, challenge detection and the request log are the same as for httpx.

curl_cffi sets the headers of the Chrome version of the profile (``sec-ch-ua``, the
``Accept`` of a navigation, ``Accept-Encoding``, ``Sec-Fetch-*``). Its profiles are
macOS ones, and section 3.4 asks for the Linux values on both machines. So the
User-Agent and ``sec-ch-ua-platform`` are the Linux values of the same Chrome
version, built from the profile name, like the browser backend (14.3); a test checks
that the versions of ``User-Agent`` and ``sec-ch-ua`` agree. A request that the
site's own script sends gets the ``Sec-Fetch-*`` headers of a ``fetch`` instead of the
navigation ones (``script_headers``).

curl_cffi is an optional extra (``uv sync --extra curl``): it is imported only when a
group uses this backend.
"""

import logging
import os
import re
from collections.abc import Callable, Iterator, Mapping
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import httpx

from collect_prices.http.clock import Clock
from collect_prices.http.fetch import Transfer

log = logging.getLogger(__name__)

PROFILE = re.compile(r"chrome([0-9]+)")


def chrome_major(profile: str) -> int:
    """
    >>> chrome_major("chrome142")
    142
    """
    match = PROFILE.fullmatch(profile)
    if match is None:
        raise ValueError(f"not a Chrome profile of curl_cffi: {profile}")
    return int(match.group(1))


def linux_user_agent(major: int) -> str:
    """The reduced User-Agent of Chrome on Linux, the same on x86_64 and arm64 (14.3)."""
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko)"
        f" Chrome/{major}.0.0.0 Safari/537.36"
    )


HTML = "text/html"


def script_headers(url: str, headers: Mapping[str, str], method: str) -> dict[str, str | None]:
    """The headers of a request that the site's own script sends (section 3.4).

    curl_cffi adds the navigation headers of the profile to every request. A
    ``fetch`` from the page has other ones: ``Sec-Fetch-Mode: cors``, ``Sec-Fetch-Dest:
    empty``, the site relation, and no ``Sec-Fetch-User`` and no
    ``Upgrade-Insecure-Requests``. A value of ``None`` makes curl_cffi drop the
    header. A page ``GET`` keeps the headers of the profile.

    >>> script_headers("https://a.ca/p", {}, "GET")
    {}
    >>> script_headers("https://a.ca/s", {"Origin": "https://a.ca"}, "POST")["Sec-Fetch-Site"]
    'same-origin'
    """
    lower = {key.lower(): value for key, value in headers.items()}
    accept = lower.get("accept")
    if method == "GET" and "x-requested-with" not in lower and (accept is None or HTML in accept):
        return {}
    target = urlsplit(url)
    origin = lower.get("origin") or lower.get("referer")
    site = "same-origin"
    if origin is not None:
        source = urlsplit(origin)
        if (source.scheme, source.netloc) != (target.scheme, target.netloc):
            # The two last labels name the site well enough for .ca and .com hosts.
            same = _site(source.hostname) == _site(target.hostname)
            site = "same-site" if same else "cross-site"
    return {
        "Sec-Fetch-Site": site,
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-User": None,
        "Upgrade-Insecure-Requests": None,
    }


def _site(host: str | None) -> str:
    return ".".join((host or "").split(".")[-2:])


class CurlResponse(Protocol):
    status_code: int
    headers: Any

    def iter_content(self) -> Iterator[bytes]: ...

    def close(self) -> None: ...


class CurlSession(Protocol):
    """The part of ``curl_cffi.requests.Session`` that the backend uses."""

    cookies: Any

    def request(self, method: str, url: str, **kwargs: Any) -> CurlResponse: ...

    def close(self) -> None: ...


def _real_session(profile: str) -> CurlSession:  # pragma: no cover - needs curl_cffi
    try:
        from curl_cffi import requests  # noqa: PLC0415 - an optional extra
    except ImportError as error:
        raise RuntimeError(
            "the curl_cffi backend needs the curl extra: uv sync --extra curl"
        ) from error
    if profile not in {b.value for b in requests.BrowserType}:
        raise RuntimeError(f"curl_cffi {requests.__name__} has no profile {profile}")
    # trust_env=False: no proxy from the environment (section 7).
    return cast("CurlSession", requests.Session(impersonate=profile, trust_env=False))


class CurlFetcher:
    """One session and one persistent cookie jar per site group."""

    def __init__(
        self,
        group: str,
        profile: str,
        cookie_dir: Path,
        clock: Clock,
        *,
        connect_timeout: float,
        read_timeout: float,
        total_timeout: float,
        session_factory: Callable[[str], CurlSession] | None = None,
    ) -> None:
        self.group = group
        self.profile = profile
        self.major = chrome_major(profile)
        self._clock = clock
        self._timeouts = (connect_timeout, read_timeout)
        self._total_timeout = total_timeout
        # _real_session is looked up at each call, so the test guard can replace it.
        self._session = (session_factory or _real_session)(profile)
        # One jar per group, kept from run to run and never deleted by the code, as
        # for a browser profile (sections 3.4 and 14.2).
        cookie_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._jar_path = cookie_dir / f"{group}.txt"
        self._jar = MozillaCookieJar(self._jar_path)
        if self._jar_path.exists():
            self._jar.load(ignore_discard=True, ignore_expires=False)
        for cookie in self._jar:
            self._session.cookies.jar.set_cookie(cookie)

    def identity_headers(self) -> dict[str, str]:
        """The headers that replace the macOS values of the profile (module docstring)."""
        return {
            "User-Agent": linux_user_agent(self.major),
            "sec-ch-ua-platform": '"Linux"',
        }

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
        sent: dict[str, str | None] = dict(headers)
        sent.update(script_headers(url, headers, method))
        try:
            response = self._session.request(
                method,
                url,
                headers=sent,
                data=content,
                allow_redirects=False,  # each hop is checked and counted by the client
                stream=True,
                timeout=self._timeouts,
                verify=True,
            )
        except Exception as error:  # curl_cffi raises its own RequestsError tree
            result.error_kind = _error_kind(error)
            return
        try:
            result.status = response.status_code
            result.headers = httpx.Headers(list(response.headers.multi_items()))
            chunks, size = [], 0
            for chunk in response.iter_content():
                size += len(chunk)
                if size > limit:
                    result.error_kind = "too_large"
                    return
                if self._clock.monotonic() - start > self._total_timeout:
                    result.error_kind = "total_timeout"
                    return
                chunks.append(chunk)
            result.body = b"".join(chunks)
            result.downloaded = size
        except Exception as error:
            result.error_kind = _error_kind(error)
        finally:
            response.close()
            self._save_cookies()

    def _save_cookies(self) -> None:
        self._jar.clear()
        for cookie in self._session.cookies.jar:
            self._jar.set_cookie(cookie)
        self._jar.save(ignore_discard=True)
        os.chmod(self._jar_path, 0o600)

    def close(self) -> None:
        self._session.close()


def _error_kind(error: Exception) -> str:
    """Map a curl_cffi error to the kinds of the request log (section 8.1)."""
    name = type(error).__name__.lower()
    text = str(error).lower()
    if "timeout" in name or "timed out" in text or "curl: (28)" in text:
        return "timeout"
    if "connect" in name or "curl: (7)" in text or "curl: (6)" in text:
        return "connect"
    return "network"
