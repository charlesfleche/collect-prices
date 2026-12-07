"""The curl_cffi backend (docs/politeness.md 3.4), with a fake session, and once
against a local server on 127.0.0.1 to check the headers that curl_cffi really sends.
"""

import http.server
import random
import re
import sqlite3
import threading
from collections.abc import Iterator
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import FakeClock

from collect_prices import db
from collect_prices.config import Config, GroupConfig, NetworkConfig
from collect_prices.http import Blocked, PoliteClient, SourceSpec
from collect_prices.http.curl import CurlFetcher, chrome_major, linux_user_agent, script_headers
from collect_prices.http.fetch import Transfer

METRO = SourceSpec("metro", frozenset({"www.metro.ca"}))
PAGE = "https://www.metro.ca/epicerie-en-ligne/allees/lait-123"
GROUPS = {"metro": GroupConfig("metro", backend="curl_cffi", impersonate="chrome152")}


def _cookie(name: str, value: str) -> Cookie:
    return Cookie(
        0, name, value, None, False, "www.metro.ca", True, False, "/", True, True,
        2_000_000_000, False, None, None, {},
    )  # fmt: skip


class FakeResponse:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status_code = status
        self.headers = SimpleNamespace(multi_items=lambda: list(headers.items()))
        self._body = body

    def iter_content(self) -> Iterator[bytes]:
        yield self._body

    def close(self) -> None:
        pass


class FakeSession:
    def __init__(self, routes: dict[str, FakeResponse]) -> None:
        self.routes = routes
        self.cookies = SimpleNamespace(jar=CookieJar())
        self.sent: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.profiles: list[str] = []

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        headers = kwargs.pop("headers")
        kwargs["method"] = method
        self.sent.append((url, headers, kwargs))
        self.cookies.jar.set_cookie(_cookie("session", "abc"))
        return self.routes[url]

    def close(self) -> None:
        pass


def _client(conn: sqlite3.Connection, tmp_path: Path, session: FakeSession) -> PoliteClient:
    run_id = conn.execute(
        "INSERT INTO runs (command, started_at) VALUES ('test', '2026-12-07T10:00:00Z')"
        " RETURNING id"
    ).fetchone()[0]
    config = Config(
        tmp_path / "state", tmp_path / "db", tmp_path / "b.csv", NetworkConfig(), groups=GROUPS
    )

    def factory(profile: str) -> FakeSession:
        session.profiles.append(profile)
        return session

    return PoliteClient(
        conn, config, run_id, clock=FakeClock(), rng=random.Random(1),
        curl_session_factory=factory,
    )  # fmt: skip


def test_same_rules_and_a_linux_identity(tmp_path: Path) -> None:
    conn = db.open_database(":memory:")
    session = FakeSession({PAGE: FakeResponse(200, {"etag": '"1"'}, b"<html>ok</html>")})
    with _client(conn, tmp_path, session) as client:
        assert client.get(METRO, PAGE).body == b"<html>ok</html>"
    assert session.profiles == ["chrome152"]
    # The weekly run sends no robots.txt through curl_cffi.
    [(url, headers, options)] = session.sent
    assert url == PAGE
    assert headers["User-Agent"] == linux_user_agent(152)
    assert headers["sec-ch-ua-platform"] == '"Linux"'
    assert "From" not in headers and "Accept" not in headers  # Chrome's own Accept
    assert headers["Accept-Language"] == "fr-CA,fr;q=0.9"
    assert options["allow_redirects"] is False and options["verify"] is True
    row = conn.execute("SELECT site_group, status FROM http_requests").fetchone()
    assert tuple(row) == ("metro", 200)
    jar = tmp_path / "state" / "cookies" / "metro.txt"
    assert jar.stat().st_mode & 0o777 == 0o600
    assert "session\tabc" in jar.read_text()


def test_the_cookie_jar_is_kept_between_runs(tmp_path: Path) -> None:
    conn = db.open_database(":memory:")
    first = FakeSession({PAGE: FakeResponse(200, {}, b"ok")})
    with _client(conn, tmp_path, first) as client:
        client.get(METRO, PAGE)
    second = FakeSession({PAGE: FakeResponse(200, {}, b"ok")})
    CurlFetcher(
        "metro", "chrome152", tmp_path / "state" / "cookies", FakeClock(),
        connect_timeout=1, read_timeout=1, total_timeout=1, session_factory=lambda _p: second,
    )  # fmt: skip
    assert [cookie.name for cookie in second.cookies.jar] == ["session"]


def test_a_challenge_trips_the_breaker_as_for_httpx(tmp_path: Path) -> None:
    conn = db.open_database(":memory:")
    body = b"<html><title>Just a moment...</title></html>"
    session = FakeSession({PAGE: FakeResponse(403, {"cf-mitigated": "challenge"}, body)})
    with _client(conn, tmp_path, session) as client, pytest.raises(Blocked):
        client.get(METRO, PAGE)
    breaker = conn.execute("SELECT breaker FROM source_state WHERE source = 'metro'").fetchone()
    assert breaker[0] == "open"
    assert len(session.sent) == 1  # never a retry


def test_profile_names() -> None:
    assert chrome_major("chrome131") == 131
    with pytest.raises(ValueError, match="not a Chrome profile"):
        chrome_major("safari17")


def _echo(
    tmp_path: Path, headers: dict[str, str], *, method: str = "GET", path: str = "/"
) -> dict[str, str]:
    """Send one request with the real curl_cffi to a server on 127.0.0.1, and return
    the headers that the server received."""
    pytest.importorskip("curl_cffi")
    seen: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self) -> None:
            seen.update({key.lower(): value for key, value in self.headers.items()})
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        do_GET = do_POST = _answer

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        fetcher = CurlFetcher(
            "local", "chrome152", tmp_path / "cookies", FakeClock(),
            connect_timeout=5, read_timeout=5, total_timeout=1e9,
        )  # fmt: skip
        result = Transfer()
        sent = fetcher.identity_headers() | {"Accept-Language": "fr-CA,fr;q=0.9"}
        sent |= {key: value.replace("BASE", base) for key, value in headers.items()}
        content = b"a=1" if method == "POST" else None
        fetcher.send(base + path, sent, 0.0, 1024, result, method=method, content=content)
        fetcher.close()
    finally:
        server.shutdown()
    assert result.status == 200, result.error_kind
    return seen


def test_real_curl_cffi_headers_agree_on_a_local_server(tmp_path: Path) -> None:
    """Section 3.4: User-Agent and sec-ch-ua name the version of the profile, with the
    Linux platform. A server on 127.0.0.1 records what curl_cffi really sends."""
    seen = _echo(tmp_path, {})
    ua_major = re.search(r"Chrome/([0-9]+)\.", seen["user-agent"])
    ch_major = re.search(r'"Google Chrome";v="([0-9]+)"', seen["sec-ch-ua"])
    assert ua_major and ch_major and ua_major.group(1) == ch_major.group(1) == "152"
    assert "X11; Linux x86_64" in seen["user-agent"]
    assert seen["sec-ch-ua-platform"] == '"Linux"'
    assert "from" not in seen
    # Section 3.4: no macOS or Windows value is left in any header.
    for value in seen.values():
        for platform in ("mac", "Macintosh", "Windows", "Win64"):
            assert platform not in value, value
    # A page GET keeps the navigation headers of the profile.
    assert seen["sec-fetch-mode"] == "navigate"
    assert seen["sec-fetch-dest"] == "document"
    assert seen["sec-fetch-user"] == "?1"
    assert seen["upgrade-insecure-requests"] == "1"


def test_a_script_post_has_the_headers_of_a_fetch(tmp_path: Path) -> None:
    """Section 3.4: the store POST carries the headers of a same-origin fetch."""
    headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Origin": "BASE",
        "Referer": "BASE/fr/allee/p/1",
        "Accept": "*/*",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }
    seen = _echo(tmp_path, headers, method="POST", path="/stores/my-store/51")
    assert seen["sec-fetch-mode"] == "cors"
    assert seen["sec-fetch-dest"] == "empty"
    assert seen["sec-fetch-site"] == "same-origin"
    assert "sec-fetch-user" not in seen
    assert "upgrade-insecure-requests" not in seen
    assert seen["x-requested-with"] == "XMLHttpRequest"
    assert seen["accept"] == "*/*"


def test_script_headers() -> None:
    assert script_headers("https://a.ca/p", {"Accept": "text/html,*/*"}, "GET") == {}
    json = script_headers("https://api.a.ca/x", {"Accept": "application/json"}, "GET")
    assert json["Sec-Fetch-Mode"] == "cors"
    assert json["Sec-Fetch-Site"] == "same-origin"
    other = script_headers("https://api.a.ca/x", {"Origin": "https://www.a.ca"}, "POST")
    assert other["Sec-Fetch-Site"] == "same-site"
    away = script_headers("https://b.ca/x", {"Referer": "https://a.ca/"}, "POST")
    assert away["Sec-Fetch-Site"] == "cross-site"


def test_the_guard_refuses_a_real_host_through_curl_cffi(tmp_path: Path) -> None:
    """docs/politeness.md 12: the test guard covers libcurl too."""
    pytest.importorskip("curl_cffi")
    fetcher = CurlFetcher(
        "metro", "chrome152", tmp_path / "cookies", FakeClock(),
        connect_timeout=1, read_timeout=1, total_timeout=1,
    )  # fmt: skip
    with pytest.raises(AssertionError, match="through curl_cffi"):
        fetcher._session.request("GET", "https://www.metro.ca/robots.txt")
    fetcher.close()
