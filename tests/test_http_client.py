"""Tests of docs/politeness.md for the http module, with a fake clock and fake sites."""

import contextlib
import gzip
import random
import re
import sqlite3
from dataclasses import replace
from datetime import timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest
from fakes import START, FakeClock, FakeWeb, html, robots

from collect_prices import db
from collect_prices.config import Config, DiscoveryConfig, NetworkConfig
from collect_prices.http import (
    Blocked,
    BudgetExhausted,
    HostStopped,
    PoliteClient,
    RequestFailed,
    SourceSpec,
    site_group,
)
from collect_prices.http.client import mask_url, parse_retry_after

AVRIL = SourceSpec("avril", frozenset({"avril.ca"}))
ROBOTS = "https://avril.ca/robots.txt"
PAGE = "https://avril.ca/fr/lait-2-4-l-123.html"
PAGE2 = "https://avril.ca/fr/oeufs-12-456.html"
NETWORK = NetworkConfig()


@pytest.fixture
def conn() -> sqlite3.Connection:
    return db.open_database(":memory:")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def web(clock: FakeClock) -> FakeWeb:
    return FakeWeb(clock, {ROBOTS: robots(), PAGE: html(), PAGE2: html()})


class Env:
    """A database, a fake clock and fake sites; ``client()`` starts a new run."""

    def __init__(self, conn: sqlite3.Connection, clock: FakeClock, web: FakeWeb, tmp: Path):
        self.conn, self.clock, self.web, self.tmp = conn, clock, web, tmp
        self.network = NETWORK

    def client(self, **kwargs) -> PoliteClient:
        # Most tests here are about one host whose robots.txt the client reads, as
        # probe does; test_weekly_run_never_fetches_robots covers the collect run.
        kwargs.setdefault("fetch_robots", True)
        run_id = self.conn.execute(
            "INSERT INTO runs (command, started_at) VALUES ('test', ?) RETURNING id",
            (db.format_timestamp(self.clock.now()),),
        ).fetchone()[0]
        config = Config(self.tmp / "state", self.tmp / "db", self.tmp / "b.csv", self.network)
        return PoliteClient(
            self.conn,
            config,
            run_id,
            clock=self.clock,
            rng=random.Random(7),
            transport=self.web.transport,
            **kwargs,
        )

    def configure(self, **network) -> None:
        self.network = replace(self.network, **network)

    def count(self, table: str, where: str = "1") -> int:
        return self.conn.execute(f"SELECT count(*) FROM {table} WHERE {where}").fetchone()[0]


@pytest.fixture
def env(conn: sqlite3.Connection, clock: FakeClock, web: FakeWeb, tmp_path: Path) -> Env:
    return Env(conn, clock, web, tmp_path)


# --------------------------------------------------------------- identity


def test_headers_are_anonymous_and_complete(env: Env) -> None:
    """docs/politeness.md 3.1 and 3.2: no contact, a neutral User-Agent."""
    with env.client() as client:
        client.get(AVRIL, PAGE)
    assert env.web.urls() == [ROBOTS, PAGE]
    for request in env.web.requests:
        assert re.fullmatch(r"collect-prices/[0-9][0-9a-z.+-]*", request.headers["user-agent"])
        assert "from" not in request.headers
        assert request.headers["accept-language"] == "fr-CA,fr;q=0.9"
        assert "gzip" in request.headers["accept-encoding"]
        assert set(request.headers.keys()) <= {
            "host", "user-agent", "accept", "accept-encoding", "accept-language",
            "if-none-match", "if-modified-since",
        }  # fmt: skip
    assert env.web.requests[0].headers["accept"] == "text/plain"
    assert env.web.requests[1].headers["accept"].startswith("text/html")


def test_no_cookies_are_kept(env: Env) -> None:
    env.web.routes[PAGE] = html(headers={"set-cookie": "store=42; path=/"})
    with env.client() as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)
    assert all("cookie" not in request.headers for request in env.web.requests)


def test_compressed_body_is_decoded(env: Env) -> None:
    body = gzip.compress(b"<html><title>Lait</title></html>")
    env.web.routes[PAGE] = httpx.Response(
        200, headers={"content-encoding": "gzip", "content-type": "text/html"}, content=body
    )
    with env.client() as client:
        assert client.get(AVRIL, PAGE).body == b"<html><title>Lait</title></html>"


def test_url_outside_source_is_refused(env: Env) -> None:
    with env.client() as client, pytest.raises(ValueError, match="not on a host"):
        client.get(AVRIL, "https://www.metro.ca/")
    assert env.web.requests == []


# ------------------------------------------------------------------ robots.txt


def test_disallowed_url_is_logged_and_still_sent(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    """Politeness 4: robots.txt is a hint since 2026-12-06."""
    search = "https://avril.ca/catalogsearch/result/?q=lait"
    env.web.routes[search] = html()
    caplog.set_level("INFO")
    with env.client() as client:
        assert client.get(AVRIL, search).status == 200
        client.get(AVRIL, search)
    assert env.web.urls() == [ROBOTS, search, search]
    assert caplog.text.count("robots-hint") == 1  # once per URL
    assert env.count("incidents") == 0


def test_weekly_run_never_fetches_robots(env: Env) -> None:
    """A real browser never fetches robots.txt: the weekly run reads the stored copy,
    and its Crawl-delay stays a floor for the delay."""
    env.web.routes[ROBOTS] = robots("User-agent: *\nCrawl-delay: 120\n")
    with env.client() as client:  # as probe does
        client.get(AVRIL, PAGE)
    env.web.requests.clear()
    env.web.times.clear()
    with env.client(fetch_robots=False) as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)
    assert env.web.urls() == [PAGE, PAGE2]
    assert (env.web.times[1] - env.web.times[0]).total_seconds() >= 120


def test_allowed_redirect_is_followed_and_counted(env: Env) -> None:
    env.web.routes[PAGE] = httpx.Response(301, headers={"location": PAGE2})
    with env.client() as client:
        assert client.get(AVRIL, PAGE).url == PAGE2
    assert env.web.urls() == [ROBOTS, PAGE, PAGE2]
    assert env.count("http_requests") == 3


def test_robots_copy_lasts_30_days_then_conditional(env: Env) -> None:
    env.web.routes[ROBOTS] = robots(headers={"etag": '"r1"'})
    with env.client() as client:
        client.get(AVRIL, PAGE)
    env.clock.advance(29 * 86400)
    with env.client() as client:
        client.get(AVRIL, PAGE)
    assert env.web.urls().count(ROBOTS) == 1
    env.clock.advance(2 * 86400)
    env.web.routes[ROBOTS] = httpx.Response(304)
    with env.client() as client:
        client.get(AVRIL, PAGE)
    robots_requests = [r for r in env.web.requests if str(r.url) == ROBOTS]
    assert robots_requests[-1].headers["if-none-match"] == '"r1"'


@pytest.mark.parametrize("status", [404, 410, 400, 405])
def test_unavailable_robots_allows_all(env: Env, status: int) -> None:
    env.web.routes[ROBOTS] = robots("", status_code=status)
    with env.client() as client:
        assert client.get(AVRIL, "https://avril.ca/catalogsearch/x").status == 404
    assert env.count("source_state", "breaker != 'closed'") == 0


@pytest.mark.parametrize("status", [401, 403, 418, 429])
def test_refused_robots_trips_breaker(env: Env, status: int) -> None:
    env.web.routes[ROBOTS] = robots("", status_code=status)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE)
    assert env.web.urls() == [ROBOTS]
    assert env.count("source_state", "breaker = 'open'") == 1


def test_robots_challenge_page_trips_breaker(env: Env) -> None:
    env.web.routes[ROBOTS] = html("<title>Just a moment...</title>", status_code=200)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE)


@pytest.mark.parametrize(
    "answer",
    [
        robots("", status_code=500),
        robots("", status_code=503),
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
    ],
)
def test_unreachable_robots_does_not_stop_the_host(env: Env, answer: object) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, httpx.Response)
        return answer

    env.web.routes[ROBOTS] = handler
    with env.client() as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)
    assert env.web.urls() == [ROBOTS, PAGE, PAGE2]  # no retry of robots.txt


def test_robots_unreachable_for_30_days_records_incident(env: Env) -> None:
    env.web.routes[ROBOTS] = robots("", status_code=503)
    with env.client() as client:
        client.get(AVRIL, PAGE)
    assert env.count("incidents", "kind = 'robots_unreachable'") == 0
    env.clock.advance(31 * 86400)
    with env.client() as client:
        client.get(AVRIL, PAGE)
    assert env.count("incidents", "kind = 'robots_unreachable'") == 1


def test_robots_redirects_to_other_host_are_followed(env: Env) -> None:
    cdn = "https://cdn.avril-static.test/robots.txt"
    env.web.routes[ROBOTS] = httpx.Response(301, headers={"location": cdn})
    env.web.routes[cdn] = robots("User-agent: *\nDisallow: /fr/\n")
    with env.client() as client:
        client.get(AVRIL, PAGE)  # disallowed: a hint only
    assert env.web.urls() == [ROBOTS, cdn, PAGE]


def test_too_many_robots_redirects_record_an_incident(env: Env) -> None:
    for hop in range(7):
        url = ROBOTS if hop == 0 else f"https://avril.ca/robots{hop}.txt"
        env.web.routes[url] = httpx.Response(
            302, headers={"location": f"https://avril.ca/robots{hop + 1}.txt"}
        )
    with env.client() as client:
        client.get(AVRIL, PAGE)
    assert len(env.web.requests) == 7  # the first request, 5 redirects, the page
    assert env.count("incidents", "kind = 'robots_redirects'") == 1


# --------------------------------------------------------------------- delays


def test_delay_between_requests_to_one_host(env: Env) -> None:
    with env.client() as client:
        for url in [PAGE, PAGE2, PAGE, PAGE2]:
            client.get(AVRIL, url)
    gaps = [(b - a).total_seconds() for a, b in zip(env.web.times, env.web.times[1:], strict=False)]
    assert len(gaps) == 4
    assert all(45 <= gap <= 75 for gap in gaps)
    assert len({round(gap, 3) for gap in gaps}) > 1  # jitter changes each time


def test_crawl_delay_larger_than_min_delay(env: Env) -> None:
    env.web.routes[ROBOTS] = robots("User-agent: *\nCrawl-delay: 120\n")
    with env.client() as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)
    gap = (env.web.times[2] - env.web.times[1]).total_seconds()
    assert 120 <= gap <= 150


def test_crawl_delay_smaller_than_min_delay_is_ignored(env: Env) -> None:
    env.web.routes[ROBOTS] = robots("User-agent: *\nCrawl-delay: 2\n")
    with env.client() as client:
        client.get(AVRIL, PAGE)
    assert (env.web.times[1] - env.web.times[0]).total_seconds() >= 45


def test_delay_is_kept_across_runs(env: Env) -> None:
    with env.client() as client:
        client.get(AVRIL, PAGE)
    env.clock.advance(5)
    with env.client() as client:  # a new run, a new client: the delay comes from the db
        client.get(AVRIL, PAGE2)
    assert (env.web.times[-1] - env.web.times[-2]).total_seconds() >= 45


def test_jitter_is_in_range(env: Env) -> None:
    env.configure(jitter_seconds=0)
    with env.client() as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)
    assert (env.web.times[2] - env.web.times[1]).total_seconds() == 45


# -------------------------------------------------------------------- budgets


def test_run_budget_counts_robots_and_redirects(env: Env) -> None:
    env.configure(requests_per_run=3)
    env.web.routes[PAGE] = httpx.Response(301, headers={"location": PAGE2})
    with env.client() as client:
        client.get(AVRIL, PAGE)  # robots.txt, PAGE, PAGE2: 3 requests
        assert client.budget_left("avril.ca") == 0
        with pytest.raises(BudgetExhausted):
            client.get(AVRIL, PAGE2)
    assert len(env.web.requests) == 3
    with env.client() as client:  # a new run has a new run budget
        client.get(AVRIL, PAGE2)


def test_day_budget_is_read_from_the_database(env: Env) -> None:
    env.configure(requests_per_day=3)
    with env.client() as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)
    with env.client() as client, pytest.raises(BudgetExhausted):
        client.get(AVRIL, PAGE)
    env.clock.advance(86400)  # next day in Montreal
    with env.client() as client:
        client.get(AVRIL, PAGE)


def test_week_budget(env: Env) -> None:
    env.configure(requests_per_week=5)
    with env.client() as client:
        client.get(AVRIL, PAGE)  # robots.txt and the page
    env.clock.advance(86400)  # Tuesday
    with env.client() as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)
        client.get(AVRIL, PAGE)  # fifth request of the week
    env.clock.advance(86400)
    with env.client() as client, pytest.raises(BudgetExhausted):
        client.get(AVRIL, PAGE)
    env.clock.advance(5 * 86400)  # next Monday
    with env.client() as client:
        client.get(AVRIL, PAGE)


def test_hour_cap_counts_every_command(env: Env) -> None:
    """Incident of 2026-12-08: each manual command is a new run, so only a cap per
    rolling hour across runs limits a series of commands."""
    env.configure(requests_per_hour=3)
    for page in (PAGE, PAGE2):  # two commands: robots.txt and PAGE, then PAGE2
        with env.client() as client:
            client.get(AVRIL, page)
    with env.client() as client, pytest.raises(BudgetExhausted):
        client.get(AVRIL, PAGE)  # robots.txt was the first; the hour is still full
    assert len(env.web.requests) == 3
    env.clock.advance(3600)
    with env.client() as client:
        client.get(AVRIL, PAGE)


def test_day_budget_also_counts_the_last_24_hours(env: Env) -> None:
    """A burst across local midnight passed both calendar days (2026-12-08)."""
    env.configure(requests_per_day=3)
    env.clock.advance(13 * 3600)  # 23:00 in Montreal
    with env.client() as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)  # 3 requests with robots.txt
    env.clock.advance(2 * 3600)  # 01:00, a new calendar day
    with env.client() as client, pytest.raises(BudgetExhausted):
        client.get(AVRIL, PAGE)
    env.clock.advance(22 * 3600)  # 23:00: more than 24 hours after the burst
    with env.client() as client:
        client.get(AVRIL, PAGE)


def test_week_budget_also_counts_the_last_7_days(env: Env) -> None:
    env.configure(requests_per_week=3, requests_per_day=200)
    env.clock.advance(6 * 86400)  # Sunday
    with env.client() as client:
        client.get(AVRIL, PAGE)
        client.get(AVRIL, PAGE2)
    env.clock.advance(86400)  # Monday: a new ISO week, but the same 7 days
    with env.client() as client, pytest.raises(BudgetExhausted):
        client.get(AVRIL, PAGE)
    env.clock.advance(6 * 86400 + 3600)
    with env.client() as client:
        client.get(AVRIL, PAGE)


def test_retries_count_against_budget(env: Env) -> None:
    env.configure(requests_per_run=3)
    env.web.routes[PAGE] = [html(status_code=503), html(status_code=503), html()]
    with env.client() as client, pytest.raises(BudgetExhausted):
        client.get(AVRIL, PAGE)
    assert len(env.web.requests) == 3


# -------------------------------------------------------------------- retries


@pytest.mark.parametrize("status", [502, 503, 504])
def test_transient_status_is_retried_with_backoff(env: Env, status: int) -> None:
    env.web.routes[PAGE] = [html(status_code=status), html()]
    with env.client() as client:
        assert client.get(AVRIL, PAGE).status == 200
    assert env.web.urls() == [ROBOTS, PAGE, PAGE]
    gap = (env.web.times[2] - env.web.times[1]).total_seconds()
    assert 45 <= gap <= 120 + 30  # max(delay, backoff of attempt 1: 0..120 s)


def test_retries_give_up_after_two(env: Env) -> None:
    env.web.routes[PAGE] = html(status_code=503)
    with env.client() as client:
        with pytest.raises(RequestFailed):
            client.get(AVRIL, PAGE)
        with pytest.raises(HostStopped):  # three transient errors in a row
            client.get(AVRIL, PAGE2)
    assert env.web.urls().count(PAGE) == 3


def test_three_transient_errors_stop_the_host(env: Env) -> None:
    env.configure(max_retries=1)
    env.web.routes[PAGE] = html(status_code=503)
    with env.client() as client:
        with pytest.raises(RequestFailed):
            client.get(AVRIL, PAGE)  # two failures
        with pytest.raises(HostStopped):
            client.get(AVRIL, PAGE)  # third failure stops the host
        with pytest.raises(HostStopped):
            client.get(AVRIL, PAGE2)
    assert env.web.urls().count(PAGE) == 3


def test_408_is_retried_once(env: Env) -> None:
    env.web.routes[PAGE] = html(status_code=408)
    with env.client() as client, pytest.raises(RequestFailed):
        client.get(AVRIL, PAGE)
    assert env.web.urls().count(PAGE) == 2


@pytest.mark.parametrize("status", [500, 501, 400, 405])
def test_other_errors_are_not_retried(env: Env, status: int) -> None:
    env.web.routes[PAGE] = html(status_code=status)
    with env.client() as client, pytest.raises(RequestFailed):
        client.get(AVRIL, PAGE)
    assert env.web.urls().count(PAGE) == 1


@pytest.mark.parametrize("status", [404, 410])
def test_gone_is_returned_without_retry(env: Env, status: int) -> None:
    env.web.routes[PAGE] = html(status_code=status)
    with env.client() as client:
        assert client.get(AVRIL, PAGE).status == status
    assert env.web.urls().count(PAGE) == 1


def test_network_errors_are_retried(env: Env) -> None:
    calls = []

    def flaky(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectTimeout("slow")
        return html()

    env.web.routes[PAGE] = flaky
    with env.client() as client:
        assert client.get(AVRIL, PAGE).status == 200
    assert env.count("http_requests", "error_kind = 'timeout'") == 1


def test_retry_after_in_seconds(env: Env) -> None:
    env.web.routes[PAGE] = [html(status_code=503, headers={"retry-after": "600"}), html()]
    with env.client() as client:
        client.get(AVRIL, PAGE)
    gap = (env.web.times[2] - env.web.times[1]).total_seconds()
    assert 600 <= gap <= 630


def test_retry_after_as_date(env: Env) -> None:
    answers = []

    def later(request: httpx.Request) -> httpx.Response:
        answers.append(request)
        if len(answers) > 1:
            return html()
        moment = env.clock.now() + timedelta(seconds=300)
        return html(status_code=503, headers={"retry-after": format_datetime(moment, usegmt=True)})

    env.web.routes[PAGE] = later
    with env.client() as client:
        client.get(AVRIL, PAGE)
    gap = (env.web.times[2] - env.web.times[1]).total_seconds()
    assert 300 <= gap <= 330


def test_long_retry_after_sets_not_before(env: Env) -> None:
    env.web.routes[PAGE] = html(status_code=503, headers={"retry-after": "7200"})
    with env.client() as client:
        with pytest.raises(HostStopped):
            client.get(AVRIL, PAGE)
        with pytest.raises(HostStopped):
            client.get(AVRIL, PAGE2)
    sent = len(env.web.requests)
    env.clock.advance(3600)
    with env.client() as client, pytest.raises(HostStopped):
        client.get(AVRIL, PAGE)
    assert len(env.web.requests) == sent
    env.clock.advance(3601)
    env.web.routes[PAGE] = html()
    with env.client() as client:
        client.get(AVRIL, PAGE)


def test_parse_retry_after() -> None:
    assert parse_retry_after("120", START) == 120
    assert (
        parse_retry_after(format_datetime(START + timedelta(minutes=2), usegmt=True), START) == 120
    )
    assert parse_retry_after(format_datetime(START - timedelta(minutes=2), usegmt=True), START) == 0
    assert parse_retry_after(None, START) is None
    day, month = 86400, 30 * 86400
    assert parse_retry_after("soon", START) == day  # unreadable counts as long
    assert parse_retry_after("-5", START) == day
    assert parse_retry_after("999999999999", START) == month
    assert parse_retry_after("Fri, 31 Dec 9999 23:59:59 GMT", START) == month


@pytest.mark.parametrize("value", ["999999999999", "Fri, 31 Dec 9999 23:59:59 GMT", "never"])
@pytest.mark.parametrize("status", [429, 503])
def test_bad_retry_after_never_prevents_the_stop(env: Env, status: int, value: str) -> None:
    """Review of milestone 2 (politeness B1): a huge Retry-After crashed the client."""
    env.web.routes[PAGE] = html(status_code=status, headers={"retry-after": value})
    with env.client() as client, pytest.raises(Blocked if status == 429 else HostStopped):
        client.get(AVRIL, PAGE)
    not_before = env.conn.execute("SELECT not_before FROM group_state").fetchone()[0]
    assert not_before is not None
    if status == 429:
        assert env.count("incidents", "kind = 'breaker'") == 1
    wait_days = 1 if value == "never" else 30
    expected = env.clock.now() + timedelta(days=wait_days)
    assert abs((db.parse_timestamp(not_before) - expected).total_seconds()) < 5
    env.clock.advance(wait_days * 86400 - 3600)  # the host still waits
    with env.client() as client, pytest.raises((HostStopped, Blocked)):
        client.get(AVRIL, PAGE)
    assert env.web.urls().count(PAGE) == 1


def test_body_too_large_fails_without_retry(env: Env) -> None:
    env.configure(max_body_bytes=1024)
    env.web.routes[PAGE] = html("x" * 5000)
    with env.client() as client, pytest.raises(RequestFailed, match="too_large"):
        client.get(AVRIL, PAGE)
    assert env.web.urls().count(PAGE) == 1


# -------------------------------------------------------------------- breaker


def test_a_refused_api_key_says_to_check_it(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    """Politeness review m8 Q2: a 401 or 403 with an API key in the request."""
    api = SourceSpec("avril", frozenset({"avril.ca"}), headers=(("x-apikey", "s3cret"),))
    env.web.routes[PAGE] = html("<p>no</p>", status_code=401)
    with env.client() as client, pytest.raises(Blocked):
        client.get(api, PAGE)
    assert "check the API key source=avril" in caplog.text
    assert "x-apikey" in caplog.text and "s3cret" not in caplog.text


@pytest.mark.parametrize("status", [401, 403, 407, 418, 429, 451])
def test_blocking_status_trips_the_breaker(env: Env, status: int) -> None:
    env.web.routes[PAGE] = html("<p>no</p>", status_code=status, headers={"retry-after": "60"})
    with env.client() as client:
        with pytest.raises(Blocked):
            client.get(AVRIL, PAGE)
        with pytest.raises(Blocked):
            client.get(AVRIL, PAGE2)
    assert env.web.urls() == [ROBOTS, PAGE]  # never retried
    incident = env.conn.execute("SELECT * FROM incidents").fetchone()
    assert (incident["kind"], incident["status"]) == ("breaker", status)
    assert Path(incident["raw_path"]).is_file()
    with env.client() as client, pytest.raises(Blocked):  # closed for the rest of the week
        client.get(AVRIL, PAGE)
    assert len(env.web.requests) == 2


def test_challenge_with_200_trips_the_breaker(env: Env) -> None:
    env.web.routes[PAGE] = html("<title>Just a moment...</title>")
    with env.client() as client, pytest.raises(Blocked, match="cloudflare:body"):
        client.get(AVRIL, PAGE)


def test_captcha_widget_in_a_normal_page_does_not_trip(env: Env) -> None:
    env.web.routes[PAGE] = html('<footer><div class="g-recaptcha"></div></footer>')
    with env.client() as client:
        assert client.get(AVRIL, PAGE).status == 200


def test_normal_cloudflare_page_does_not_trip(env: Env) -> None:
    env.web.routes[PAGE] = html(headers={"server": "cloudflare", "set-cookie": "__cf_bm=x"})
    with env.client() as client:
        assert client.get(AVRIL, PAGE).status == 200


@pytest.mark.parametrize(
    "location",
    [
        "https://avril.ca/cdn-cgi/challenge-platform/x",
        "https://avril.ca/fr/customer/account/login/",
        "https://other-host.test/fr/page.html",
    ],
)
def test_bad_redirect_trips_the_breaker(env: Env, location: str) -> None:
    env.web.routes[PAGE] = httpx.Response(302, headers={"location": location})
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE)
    assert location not in env.web.urls()


def test_breaker_closes_next_week_then_disables_on_second_trip(env: Env) -> None:
    env.web.routes[PAGE] = html(status_code=403)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE)
    env.clock.advance(7 * 86400)
    env.web.routes[PAGE] = html()
    with env.client() as client:  # one try in the new week
        client.get(AVRIL, PAGE)
    env.web.routes[PAGE] = html(status_code=403)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE2)
        client.get(AVRIL, PAGE)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE2)
    env.web.routes[PAGE2] = html(status_code=403)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE2)
    state = env.conn.execute("SELECT breaker FROM source_state").fetchone()[0]
    assert state == "disabled"
    env.clock.advance(14 * 86400)
    sent = len(env.web.requests)
    with env.client() as client, pytest.raises(Blocked, match="source reset"):
        client.get(AVRIL, PAGE)
    assert len(env.web.requests) == sent


def test_trip_in_non_consecutive_weeks_does_not_disable(env: Env) -> None:
    env.web.routes[PAGE] = html(status_code=403)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE)
    env.clock.advance(14 * 86400)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE)
    assert env.conn.execute("SELECT breaker FROM source_state").fetchone()[0] == "open"


def test_three_unparsable_pages_trip_the_breaker(env: Env) -> None:
    with env.client() as client:
        client.report_unparsable(AVRIL, PAGE, b"<html>?</html>")
        client.report_parsed(AVRIL)
        client.report_unparsable(AVRIL, PAGE, b"<html>?</html>")
        client.report_unparsable(AVRIL, PAGE, b"<html>?</html>")
        assert env.count("source_state", "breaker = 'closed'") == 1
        with pytest.raises(Blocked, match="3 unparsable"):
            client.report_unparsable(AVRIL, PAGE, b"<html>?</html>")
    assert len(list((env.tmp / "state" / "raw").rglob("*.gz"))) == 4


def test_incident_headers_have_no_cookie_value(env: Env) -> None:
    env.web.routes[PAGE] = html(status_code=403, headers={"set-cookie": "session=SECRET"})
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE)
    headers = env.conn.execute("SELECT headers FROM incidents").fetchone()[0]
    assert "SECRET" not in headers
    assert "session=<removed>" in headers


# ------------------------------------------------------- conditional requests


def test_etag_and_last_modified_are_sent_back(env: Env) -> None:
    validators = {"etag": '"v1"', "last-modified": "Mon, 07 Dec 2026 10:00:00 GMT"}
    env.web.routes[PAGE] = [html(headers=validators), httpx.Response(304)]
    with env.client() as client:
        first = client.get(AVRIL, PAGE)
        assert not first.not_modified
        assert env.count("url_validators") == 0  # kept only when the adapter says so
        client.save_validators(first)
        response = client.get(AVRIL, PAGE)
    assert response.not_modified
    last = env.web.requests[-1]
    assert last.headers["if-none-match"] == '"v1"'
    assert last.headers["if-modified-since"] == "Mon, 07 Dec 2026 10:00:00 GMT"
    assert env.count("http_requests", "cache = 'hit-304'") == 1


# ---------------------------------------------------------------------- misc


def test_request_rows_and_masked_urls(env: Env) -> None:
    url = "https://avril.ca/fr/page.html?token=abc&q=lait"
    env.web.routes[url] = html()
    with env.client() as client:
        client.get(AVRIL, url)
    stored = env.conn.execute("SELECT url FROM http_requests WHERE is_robots = 0").fetchone()[0]
    assert "abc" not in stored
    assert mask_url(url) == "https://avril.ca/fr/page.html?token=***&q=lait"
    assert mask_url(PAGE) == PAGE


def test_keep_raw_saves_successful_bodies(env: Env) -> None:
    env.configure(keep_raw=True)
    with env.client() as client:
        client.get(AVRIL, PAGE)
    assert len(list((env.tmp / "state" / "raw" / "avril").rglob("*.gz"))) == 1


def test_min_gap_between_hosts(env: Env) -> None:
    other = SourceSpec("other", frozenset({"other.test"}))
    env.web.routes["https://other.test/robots.txt"] = robots("", status_code=404)
    env.web.routes["https://other.test/"] = html()
    with env.client(min_gap_between_requests=10) as client:
        client.get(AVRIL, PAGE)
        client.get(other, "https://other.test/")
    gaps = [(b - a).total_seconds() for a, b in zip(env.web.times, env.web.times[1:], strict=False)]
    assert gaps[1] >= 10  # avril page, then other.test robots.txt


def test_earliest_request(env: Env) -> None:
    with env.client() as client:
        assert client.earliest_request("avril.ca") == env.clock.now()
        client.get(AVRIL, PAGE)
        assert client.earliest_request("avril.ca") == env.clock.now() + timedelta(seconds=45)


def test_client_refuses_to_run_inside_a_transaction(env: Env) -> None:
    """Review of milestone 2, S2: a rollback of the caller would erase the request log
    and the breaker state."""
    with env.client() as client:
        with db.transaction(env.conn), pytest.raises(RuntimeError, match="transaction"):
            client.get(AVRIL, PAGE)
        with db.transaction(env.conn), pytest.raises(RuntimeError, match="transaction"):
            client.report_unparsable(AVRIL, PAGE, b"x")
    assert env.web.requests == []


def test_request_row_exists_before_the_answer(env: Env) -> None:
    """Politeness S1: an interrupted request is counted, and the host gets its delay."""
    seen = []

    def interrupted(request: httpx.Request) -> httpx.Response:
        seen.append(env.conn.execute("SELECT error_kind FROM http_requests").fetchall())
        raise KeyboardInterrupt

    env.web.routes[PAGE] = interrupted
    with env.client() as client, pytest.raises(KeyboardInterrupt):
        client.get(AVRIL, PAGE)
    assert [row[0] for row in seen[0]] == [None, "in_flight"]  # robots.txt, then the page
    rows = env.conn.execute("SELECT status, error_kind FROM http_requests").fetchall()
    assert [tuple(row) for row in rows] == [(200, None), (None, "interrupted")]
    assert env.conn.execute("SELECT last_request_end_at FROM group_state").fetchone()[0]


@pytest.mark.parametrize("status", [500, 400, 406, 501])
def test_repeated_failures_stop_the_host(env: Env, status: int) -> None:
    """Politeness S2 and 8.1: any 5xx and other 4xx count in the failure streak."""
    pages = [f"https://avril.ca/fr/p{n}.html" for n in range(10)]
    env.web.routes.update({page: html(status_code=status) for page in pages})
    failures = stops = 0
    with env.client() as client:
        for page in pages:
            try:
                client.get(AVRIL, page)
            except RequestFailed:
                failures += 1
            except HostStopped:
                stops += 1
    assert (failures, stops) == (3, 7)
    assert env.web.urls() == [ROBOTS, *pages[:3]]  # no retry of a 500, no 4th page


def test_success_404_and_410_reset_the_failure_streak(env: Env) -> None:
    answers = [500, 500, 404, 500, 500, 410, 500, 500, 200, 500, 500]
    env.configure(requests_per_hour=20)
    pages = [f"https://avril.ca/fr/p{n}.html" for n in range(len(answers))]
    env.web.routes.update({p: html(status_code=s) for p, s in zip(pages, answers, strict=True)})
    with env.client() as client:
        for page in pages:
            with contextlib.suppress(RequestFailed):
                client.get(AVRIL, page)
    assert env.web.urls() == [ROBOTS, *pages]  # never three failures in a row


def test_the_failure_streak_goes_on_across_commands(env: Env) -> None:
    """Politeness 8.1 after the incident of 2026-12-08: each manual command is a new
    run, so the streak is stored per group."""
    pages = [f"https://avril.ca/fr/p{n}.html" for n in range(4)]
    env.web.routes.update({page: html(status_code=500) for page in pages})
    for page in pages[:2]:  # two commands, one failure each
        with env.client(max_retries=0) as client, pytest.raises(RequestFailed):
            client.get(AVRIL, page)
    with env.client(max_retries=0) as client:
        with pytest.raises(RequestFailed):
            client.get(AVRIL, pages[2])  # the third failure in a row stops the group
        with pytest.raises(HostStopped):
            client.get(AVRIL, PAGE)
    with env.client(max_retries=0) as client:
        with pytest.raises(RequestFailed):
            client.get(AVRIL, pages[3])  # one try: the streak goes on at 4
        with pytest.raises(HostStopped):
            client.get(AVRIL, PAGE)
    env.web.routes[PAGE] = html()
    with env.client(max_retries=0) as client:  # a new command tries once more
        assert client.get(AVRIL, PAGE).status == 200
    assert env.conn.execute("SELECT failure_streak FROM group_state").fetchone()[0] == 0


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectTimeout("slow")


def test_two_timeouts_in_a_row_stop_the_group_for_6_hours(env: Env) -> None:
    """Incident of 2026-12-08: two connect timeouts, from two commands, were the
    first sign of the block."""
    env.web.routes[PAGE] = _timeout
    with env.client(max_retries=0) as client, pytest.raises(RequestFailed):
        client.get(AVRIL, PAGE)  # robots.txt, then the first timeout
    with env.client(max_retries=0) as client, pytest.raises(RequestFailed):
        client.get(AVRIL, PAGE)  # the second, in another command
    assert env.count("incidents", "kind = 'timeouts'") == 1
    env.clock.advance(5 * 3600)
    with env.client() as client, pytest.raises(HostStopped):
        client.get(AVRIL, PAGE2)
    assert env.web.urls() == [ROBOTS, PAGE, PAGE]
    env.clock.advance(3600)
    with env.client() as client:
        assert client.get(AVRIL, PAGE2).status == 200


def test_timeouts_far_apart_or_with_an_answer_between_do_not_stop(env: Env) -> None:
    env.web.routes[PAGE] = _timeout
    with env.client(max_retries=0) as client, pytest.raises(RequestFailed):
        client.get(AVRIL, PAGE)
    env.clock.advance(3601)
    with env.client(max_retries=0) as client, pytest.raises(RequestFailed):
        client.get(AVRIL, PAGE)  # more than an hour after the first
    with env.client(max_retries=0) as client:
        client.get(AVRIL, PAGE2)  # an answer: the next timeout starts again
    with env.client(max_retries=0) as client, pytest.raises(RequestFailed):
        client.get(AVRIL, PAGE)
    assert env.count("incidents", "kind = 'timeouts'") == 0


def test_body_failures_count_in_the_streak(env: Env) -> None:
    env.configure(max_body_bytes=1024)
    pages = [f"https://avril.ca/fr/p{n}.html" for n in range(4)]
    env.web.routes.update({page: html("x" * 5000) for page in pages})
    with env.client() as client:
        for page in pages[:3]:
            with pytest.raises(RequestFailed, match="too_large"):
                client.get(AVRIL, page)
        with pytest.raises(HostStopped):
            client.get(AVRIL, pages[3])


def test_wall_clock_step_does_not_shorten_the_delay(env: Env) -> None:
    """Politeness S4, scenario A: inside a run, the delay uses the monotonic clock."""
    with env.client() as client:
        client.get(AVRIL, PAGE)
        env.clock.step(3600)  # NTP moves the wall clock one hour forward
        before = env.clock.monotonic()
        client.get(AVRIL, PAGE2)
    assert env.clock.monotonic() - before >= NETWORK.min_delay_seconds


def test_stored_time_in_the_future_stops_the_host(env: Env) -> None:
    """Politeness S4, scenario B: a run with a clock 53 days ahead stored its times."""
    with env.client() as client:
        client.get(AVRIL, PAGE)
    env.conn.execute("UPDATE group_state SET last_request_end_at = '2027-01-30T00:00:00Z'")
    env.clock.advance(3600)
    with env.client() as client, pytest.raises(HostStopped, match="clock skew"):
        client.get(AVRIL, PAGE2)
    assert env.clock.sleeps == [] or max(env.clock.sleeps) < 3600
    incident = env.conn.execute("SELECT kind, source FROM incidents").fetchone()
    assert tuple(incident) == ("clock_skew", "avril")
    assert PAGE2 not in env.web.urls()


def test_not_before_far_beyond_the_clamp_is_skew(env: Env) -> None:
    with env.client() as client:
        client.get(AVRIL, PAGE)
    env.conn.execute("UPDATE group_state SET not_before = '2027-06-01T00:00:00Z'")
    env.clock.advance(3600)
    with env.client() as client, pytest.raises(HostStopped, match="clock skew"):
        client.get(AVRIL, PAGE2)
    assert env.count("incidents", "kind = 'clock_skew'") == 1


def test_a_trip_blocks_the_host_for_every_source(env: Env) -> None:
    """Politeness S5 and 9.1: the site blocked the IP address, not the source name."""
    other = SourceSpec("avril_en", frozenset({"avril.ca"}))
    env.web.routes[PAGE] = html(status_code=403)
    with env.client() as client:
        with pytest.raises(Blocked):
            client.get(AVRIL, PAGE)
        with pytest.raises(Blocked, match="source avril"):
            client.get(other, PAGE2)
    with env.client() as client, pytest.raises(Blocked, match="source avril"):
        client.get(other, PAGE2)  # a later run in the same week
    assert env.web.urls() == [ROBOTS, PAGE]
    env.clock.advance(7 * 86400)  # next week: the breaker closes by itself for one try
    with env.client() as client:
        assert client.get(other, PAGE2).status == 200


def test_source_reset_clears_the_host_block(env: Env) -> None:
    from collect_prices import operations

    other = SourceSpec("avril_en", frozenset({"avril.ca"}))
    env.web.routes[PAGE] = html(status_code=403)
    with env.client() as client, pytest.raises(Blocked):
        client.get(AVRIL, PAGE)
    operations.reset_source(env.conn, "avril", lambda _q: "yes", lambda _m: None, "now")
    with env.client() as client:
        assert client.get(other, PAGE2).status == 200


@pytest.mark.parametrize(
    ("location", "reason"),
    [
        ("http://avril.ca/fr/oeufs-12-456.html", "https to http"),
        ("https://avril.ca:8443/fr/oeufs-12-456.html", "another port"),
    ],
)
def test_redirect_downgrade_or_other_port_fails(env: Env, location: str, reason: str) -> None:
    """Politeness Q2: a failure, not a block, and nothing is sent to the target."""
    env.web.routes[PAGE] = httpx.Response(301, headers={"location": location})
    with env.client() as client, pytest.raises(RequestFailed, match=reason):
        client.get(AVRIL, PAGE)
    assert env.web.urls() == [ROBOTS, PAGE]
    assert env.count("incidents") == 0


def test_robots_txt_in_html_is_logged(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    """Politeness Q3: kept as RFC 9309 says (no rules, allow all), with a WARNING."""
    env.web.routes[ROBOTS] = html("<html><title>Accueil</title></html>")
    with env.client() as client:
        assert client.get(AVRIL, PAGE).status == 200
    assert "robots-html host=avril.ca" in caplog.text


def test_a_source_can_raise_its_own_body_limit(env: Env) -> None:
    """A data file may be larger than a page, for its source only, under the hard limit."""
    env.configure(max_body_bytes=1024)
    big = SourceSpec("statcan", frozenset({"avril.ca"}), max_body_bytes=10_000)
    env.web.routes[PAGE] = html("x" * 5000)
    env.web.routes[PAGE2] = html("x" * 5000)
    with env.client() as client:
        assert len(client.get(big, PAGE).body) == 5000
    huge = SourceSpec("statcan", frozenset({"avril.ca"}), max_body_bytes=10**9)
    with env.client() as client:
        assert client._body_limit(huge) == 20 * 1024 * 1024
        with pytest.raises(RequestFailed, match="too_large"):
            client.get(AVRIL, PAGE2)


def _logged(env: Env, host: str, purpose: str, count: int, *, hours_ago: float = 0) -> None:
    at = db.format_timestamp(env.clock.now() - timedelta(hours=hours_ago))
    run_id = env.conn.execute(
        "INSERT INTO runs (command, started_at) VALUES ('test', ?) RETURNING id", (at,)
    ).fetchone()[0]
    env.conn.executemany(
        """INSERT INTO http_requests (run_id, source, host, site_group, url, started_at,
           status, attempt, slept_ms, is_robots, purpose)
           VALUES (?, 's', ?, ?, ?, ?, 200, 0, 0, 0, ?)""",
        [(run_id, host, site_group(host), f"https://{host}/{n}", at, purpose)
         for n in range(count)],
    )  # fmt: skip


@pytest.mark.parametrize(
    ("host", "per_day"), [("www.metro.ca", 5), ("www.superc.ca", 5), ("www.iga.ca", 20)]
)
def test_the_metro_group_searches_less(env: Env, host: str, per_day: int) -> None:
    """Politeness 10.4 after the incident of 2026-12-08: 5 searches a day and 25 a
    week for the metro group, and none after 20 of its requests in 24 hours."""
    limits = DiscoveryConfig()
    metro = per_day == 5
    with env.client(purpose="search") as client:
        assert client.search_budget_left(host, limits) == min(10, per_day)
        _logged(env, host, "search", 3, hours_ago=2)
        assert client.search_budget_left(host, limits) == min(10, per_day - 3)
        _logged(env, host, "price", 17, hours_ago=12)
        assert client.search_budget_left(host, limits) == (0 if metro else 10)
    env.clock.advance(3 * 86400)  # Thursday: the day is new, the ISO week is not
    _logged(env, host, "search", 21, hours_ago=30)
    with env.client(purpose="search") as client:
        assert client.search_budget_left(host, limits) == (1 if metro else 10)


def test_hosts_of_one_company_share_delay_budget_and_block(env: Env) -> None:
    """Politeness 2.1: budgets, delays and breakers count per site group."""
    maxi = SourceSpec("maxi", frozenset({"www.maxi.ca"}))
    provigo = SourceSpec("provigo", frozenset({"www.provigo.ca"}))
    page_m, page_p = "https://www.maxi.ca/p/1", "https://www.provigo.ca/p/2"
    env.configure(requests_per_run=4)
    with env.client() as client:
        client.get(maxi, page_m)
        assert client.budget_left("www.provigo.ca") == 2  # maxi robots + page
        client.get(provigo, page_p)
        assert client.budget_left("www.maxi.ca") == 0
    gaps = [(b - a).total_seconds() for a, b in zip(env.web.times, env.web.times[1:], strict=False)]
    assert min(gaps) >= env.network.min_delay_seconds  # one delay across both hosts
    rows = env.conn.execute("SELECT DISTINCT site_group FROM http_requests").fetchall()
    assert [row[0] for row in rows] == ["loblaw"]


def test_post_with_api_headers_follows_the_same_rules(env: Env) -> None:
    """An API POST (13.7, 13.8): the source's API headers, the delays and the log."""
    api = SourceSpec(
        "iga", frozenset({"l0apusih50-dsn.algolia.net"}),
        headers=(("x-algolia-api-key", "k"), ("Origin", "https://www.iga.ca")),
    )  # fmt: skip
    url = "https://l0apusih50-dsn.algolia.net/1/indexes/*/queries"
    env.web.routes[url] = httpx.Response(200, json={"results": []})
    with env.client(fetch_robots=False) as client:
        response = client.post(api, url, b'{"requests":[]}', content_type="text/plain")
        client.post(api, url, b'{"requests":[]}', content_type="text/plain")
    assert response.status == 200
    request = env.web.requests[0]
    assert request.method == "POST" and request.content == b'{"requests":[]}'
    assert request.headers["x-algolia-api-key"] == "k"
    assert request.headers["content-type"] == "text/plain"
    assert request.headers["user-agent"].startswith("collect-prices/")
    assert "cookie" not in request.headers
    gap = (env.web.times[1] - env.web.times[0]).total_seconds()
    assert gap >= env.network.min_delay_seconds
    assert env.count("http_requests", "site_group = 'sobeys'") == 2
