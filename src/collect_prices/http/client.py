"""The polite HTTP client: the only way for code to reach the network.

It implements docs/politeness.md, which is normative. In short, for each request:

1. The source's circuit breaker must be closed (section 9).
2. robots.txt of the host must allow the URL, with a copy less than 24 h old (4).
3. The run, day and week budgets of the host must have room, counted from the
   ``http_requests`` table (5).
4. The client waits until the end of the last request to the host plus
   ``max(min_delay, Crawl-delay) + uniform(0, jitter)``, across runs (2, 5).
5. One GET with honest headers and no cookies (3, 7). Each redirect hop is a new
   request, checked against robots.txt and the hosts of the source (4.2, 9.1).
6. Transient errors are retried with backoff or Retry-After (8). A block trips the
   breaker at once (9).

Everything that depends on time or chance comes from the injected clock and random
generator, and the transport is injectable, so tests never use the network.
"""

import json
import logging
import math
import random
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from typing import NoReturn
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from collect_prices.config import Config, DiscoveryConfig
from collect_prices.db import TIMESTAMP_FORMAT, format_timestamp
from collect_prices.http import challenges, raw
from collect_prices.http.clock import (
    Clock,
    SystemClock,
    day_start,
    iso_week,
    previous_iso_week,
    week_start,
)
from collect_prices.http.curl import CurlFetcher, CurlSession
from collect_prices.http.errors import (
    Blocked,
    BudgetExhausted,
    HostStopped,
    RequestFailed,
)
from collect_prices.http.fetch import Fetcher, HttpxFetcher, Transfer
from collect_prices.http.groups import site_group
from collect_prices.http.robots import Access, RobotsPolicy, decode_robots

log = logging.getLogger(__name__)

# The request headers that carry the public API key of a site's script.
API_KEY_HEADERS = frozenset({"x-apikey", "x-algolia-api-key"})

HTML_ACCEPT = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"
TRIP_STATUSES = frozenset({401, 403, 407, 418, 429, 451})
RETRY_STATUSES = frozenset({502, 503, 504})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
GONE_STATUSES = frozenset({404, 410})
# What a person reads first in the log of an incident (politeness review m3 N3).
_INCIDENT_HINTS = {
    "redirect:other-host": ": redirect to another host, check the hosts of the adapter"
    " before you read it as a block",
}
MAX_BODY_HARD_LIMIT = 20 * 1024 * 1024  # the hard limit of politeness section 2
MAX_SHORT_RETRY_AFTER = 900  # seconds; longer stops the host (section 8.3)
MAX_RETRY_AFTER = 30 * 86400  # the clamp of section 8.3
# A Retry-After that cannot be read counts as long: the host stops for a day.
UNREADABLE_RETRY_AFTER = 86400
BACKOFF_BASE = 60
BACKOFF_CAP = 900
FAILURE_STREAK_LIMIT = 3
# Two timeouts in a row in a group, within this time, stop it for TIMEOUT_PAUSE
# (politeness 8.1): often the first sign of a block (incident of 2026-12-08).
TIMEOUT_WINDOW = timedelta(hours=1)
TIMEOUT_PAUSE = timedelta(hours=6)
_TIMEOUTS = frozenset({"timeout", "total_timeout"})
# Smaller discovery limits of a group (politeness 10.4): searches per day, per ISO
# week, and the requests of the group in the last 24 hours above which it does not
# search. Metro and Super C are behind Cloudflare (incident of 2026-12-08).
GROUP_SEARCH_LIMITS: dict[str, tuple[int, int, int]] = {"metro": (5, 25, 20)}
UNPARSABLE_STREAK_LIMIT = 3
ROBOTS_STALE_GRACE = timedelta(days=7)
# probe and match suggest fetch robots.txt at most once per 30 days per host (4).
ROBOTS_REFRESH = timedelta(days=30)
# A stored time further ahead than this means a wrong clock (section 5, clock skew).
# not_before can legally be 30 days ahead (the Retry-After clamp), so it gets more.
SKEW_LIMIT = timedelta(days=1)
ROBOTS_UNREACHABLE_INCIDENT = timedelta(days=30)
_SECRET_KEY = re.compile(r"key|token|secret|sig|pass|auth|session|sid|code", re.IGNORECASE)
_TRANSIENT_ERRORS = frozenset({"timeout", "total_timeout", "connect", "network"})


def _package_version() -> str:
    try:
        return version("collect-prices")
    except PackageNotFoundError:  # pragma: no cover - running from a source tree
        return "0"


def accept_encoding() -> str:
    """gzip and deflate, and br only when a Brotli decoder is installed."""
    has_brotli = find_spec("brotli") is not None or find_spec("brotlicffi") is not None
    return "gzip, deflate, br" if has_brotli else "gzip, deflate"


def mask_url(url: str) -> str:
    """Hide query values whose name looks like a secret, for logs and the database."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    query = [
        (key, "***" if _SECRET_KEY.search(key) else value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit(parts._replace(query=urlencode(query, safe="*")))


def user_agent() -> str:
    """The neutral User-Agent of the HTTP backend: it names the software, never the
    owner, and never a library or a browser (docs/politeness.md 3.2)."""
    return f"collect-prices/{_package_version()}"


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait from a Retry-After header, in seconds or as an HTTP date.

    None when there is no header. The result is clamped to 30 days, and a value that
    cannot be read, or a negative number, counts as long (section 8.3), so that a bad
    header never raises.

    >>> now = datetime(2026, 12, 7, tzinfo=UTC)
    >>> parse_retry_after("120", now), parse_retry_after("999999999999", now) == MAX_RETRY_AFTER
    (120.0, True)
    >>> parse_retry_after("soon", now) == parse_retry_after("-5", now) == UNREADABLE_RETRY_AFTER
    True
    """
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(min(int(value), MAX_RETRY_AFTER))
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return float(UNREADABLE_RETRY_AFTER)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return min(max(0.0, (moment - now).total_seconds()), float(MAX_RETRY_AFTER))


def _host(url: str) -> str:
    host = urlsplit(url).hostname
    if not host:
        raise ValueError(f"URL without host: {url}")
    return host.lower()


def _parse_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.strptime(value, TIMESTAMP_FORMAT).replace(tzinfo=UTC)


def _ceil_timestamp(moment: datetime) -> str:
    """Round up to the second, so a stored end time is never earlier than the real one."""
    if moment.microsecond:
        moment = moment.replace(microsecond=0) + timedelta(seconds=1)
    return format_timestamp(moment)


def _safe_headers(headers: httpx.Headers) -> str:
    """Response headers as JSON, without cookie values (section 11.1)."""
    safe = {}
    for key, value in headers.multi_items():
        lowered = key.lower()
        if lowered in {"set-cookie", "cookie"}:
            safe.setdefault(lowered, []).append(value.split("=", 1)[0] + "=<removed>")
        else:
            safe.setdefault(lowered, []).append(value)
    return json.dumps(safe, sort_keys=True)


@dataclass(frozen=True, slots=True)
class SourceSpec:
    """What the client needs to know about a source."""

    key: str
    hosts: frozenset[str]
    accept_language: str | None = None
    # A larger body limit for this source only (a data file, not a page). It stays
    # under the hard limit of network.max_body_bytes (20 MiB, politeness section 2).
    max_body_bytes: int | None = None
    # The API headers that the site's own page sends (politeness 13.7 and 13.8), on
    # every request of the source. A value can be a secret: it is never logged.
    headers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Response:
    url: str
    status: int
    headers: httpx.Headers
    body: bytes
    not_modified: bool = False


class _Transient(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class PoliteClient:
    """One client per run. Not thread-safe, on purpose: one request at a time."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        config: Config,
        run_id: int,
        *,
        clock: Clock | None = None,
        rng: random.Random | None = None,
        transport: httpx.BaseTransport | None = None,
        max_retries: int | None = None,
        min_gap_between_requests: float = 0.0,
        curl_session_factory: Callable[[str], CurlSession] | None = None,
        fetch_robots: bool = False,
        purpose: str = "price",
    ) -> None:
        """``fetch_robots``: True for ``probe`` and ``match suggest`` only. The weekly
        run never fetches robots.txt (a real browser never does, docs/politeness.md 4):
        it reads the copy that those commands stored."""
        self._conn = conn
        self._net = config.network
        self._raw_dir = config.raw_dir
        self._run_id = run_id
        self._clock: Clock = clock or SystemClock()
        self._rng = rng or random.Random()  # jitter, not cryptography
        self._max_retries = self._net.max_retries if max_retries is None else max_retries
        self._min_gap = min_gap_between_requests
        self._config = config
        self._fetch_robots = fetch_robots
        # "search" for the discovery searches of `match search` (politeness 10.4).
        self.purpose = purpose
        self._robots_hints: set[str] = set()
        self._accept_encoding = accept_encoding()
        self._httpx = HttpxFetcher(
            self._clock,
            user_agent(),
            connect_timeout=self._net.connect_timeout_seconds,
            read_timeout=self._net.read_timeout_seconds,
            total_timeout=self._net.total_timeout_seconds,
            transport=transport,
        )
        self._curl: dict[str, CurlFetcher] = {}
        self._curl_session_factory = curl_session_factory
        self._robots: dict[str, RobotsPolicy] = {}
        # End of the last request of this run, on the monotonic clock: inside a run,
        # delays never depend on the wall clock (section 5).
        self._last_end: dict[str, float] = {}
        self._last_end_any: float | None = None
        self._stopped: dict[str, str] = {}
        self._blocked: set[str] = set()
        self._robots_incident_reported: set[str] = set()
        self.requests_sent = 0

    def close(self) -> None:
        self._httpx.close()
        for fetcher in self._curl.values():
            fetcher.close()

    def _fetcher(self, host: str, *, is_robots: bool) -> Fetcher:
        """The backend of the site group of ``host``. robots.txt always goes through
        httpx (docs/politeness.md 4); the browser has its own path (``navigate``)."""
        group = self._config.group(site_group(host))
        if is_robots or group.backend == "httpx":
            return self._httpx
        if group.backend == "curl_cffi":
            fetcher = self._curl.get(group.name)
            if fetcher is None:
                kwargs = {}
                if self._curl_session_factory is not None:
                    kwargs["session_factory"] = self._curl_session_factory
                fetcher = CurlFetcher(
                    group.name,
                    group.impersonate,
                    self._config.state_dir / "cookies",
                    self._clock,
                    connect_timeout=self._net.connect_timeout_seconds,
                    read_timeout=self._net.read_timeout_seconds,
                    total_timeout=self._net.total_timeout_seconds,
                    **kwargs,
                )
                self._curl[group.name] = fetcher
            return fetcher
        raise ValueError(f"site group {group.name} uses the browser: call navigate()")

    def __enter__(self) -> "PoliteClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @property
    def clock(self) -> Clock:
        return self._clock

    # ----------------------------------------------------------------- public API

    def get(
        self, source: SourceSpec, url: str, *, accept: str = HTML_ACCEPT, conditional: bool = True
    ) -> Response:
        """GET ``url`` for ``source``. Returns 2xx, 304 (``not_modified``), 404 and 410.

        Raises a ``NetworkError`` subclass for anything else; see ``errors``.
        """
        self._check_autocommit()
        self.check_source(source)
        if _host(url) not in source.hosts:
            raise ValueError(f"{url} is not on a host of source {source.key}")
        for _hop in range(self._net.max_redirects + 1):
            self._check_robots(source, url)
            validators = self._validators(url) if conditional else (None, None)
            response = self._send_with_retries(
                source, url, accept=accept, validators=validators, retries=self._max_retries
            )
            if response.status in REDIRECT_STATUSES and "location" in response.headers:
                target = urljoin(url, response.headers["location"])
                self._check_redirect_target(url, target)
                reason = challenges.detect_redirect(target)
                if reason is None and _host(target) not in source.hosts:
                    reason = "redirect:other-host"
                if reason is not None:
                    self._trip(
                        source,
                        url,
                        status=response.status,
                        signature=reason,
                        headers=response.headers,
                        body=b"",
                    )
                url = target
                continue
            if response.status == 304:
                return response
            if 200 <= response.status < 300:
                if self._net.keep_raw:
                    self._save_raw(source, _host(url), response.body)
                return response
            if response.status in GONE_STATUSES:
                log.warning(
                    "gone source=%s url=%s status=%d", source.key, mask_url(url), response.status
                )
                return response
            raise RequestFailed(f"status {response.status} for {mask_url(url)}")
        raise RequestFailed(f"more than {self._net.max_redirects} redirects from {mask_url(url)}")

    def post(
        self,
        source: SourceSpec,
        url: str,
        content: bytes,
        *,
        content_type: str,
        accept: str = "application/json",
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        """POST to an API or a form, with every rule of ``get``. A redirect is a
        failure: the APIs and the store form never redirect. ``headers`` are the
        request headers of the site's own script (Origin, Referer, a CSRF token)."""
        self._check_autocommit()
        self.check_source(source)
        if _host(url) not in source.hosts:
            raise ValueError(f"{url} is not on a host of source {source.key}")
        self._check_robots(source, url)
        extra = {"Content-Type": content_type, **(headers or {})}
        response = self._send_with_retries(
            source, url, accept=accept, validators=None, retries=self._max_retries,
            request=("POST", content, extra),
        )  # fmt: skip
        if 200 <= response.status < 300:
            if self._net.keep_raw:
                self._save_raw(source, _host(url), response.body)
            return response
        if response.status in GONE_STATUSES:
            return response
        raise RequestFailed(f"status {response.status} for POST {mask_url(url)}")

    @staticmethod
    def _check_redirect_target(url: str, target: str) -> None:
        """No downgrade from https to http and no other port: a failure, not a block."""
        before, after = urlsplit(url), urlsplit(target)
        if before.scheme == "https" and after.scheme != "https":
            raise RequestFailed(f"redirect from https to {after.scheme}: {mask_url(target)}")
        if after.port != before.port:
            raise RequestFailed(f"redirect to another port: {mask_url(target)}")

    def check_source(self, source: SourceSpec) -> None:
        """Raise ``Blocked`` if the breaker of the source is open or the source disabled."""
        if source.key in self._blocked:
            raise Blocked(f"source {source.key} is blocked for this run")
        for host in sorted(source.hosts):
            blocked_by = self.host_blocked_by(host)
            if blocked_by is not None and blocked_by != source.key:
                # A trip of one banner stops the whole company for the week (9.1).
                raise Blocked(
                    f"site group {site_group(host)} of source {source.key} is blocked"
                    f" after a breaker trip of source {blocked_by}"
                )
        row = self._conn.execute(
            "SELECT breaker, opened_week, reason FROM source_state WHERE source = ?",
            (source.key,),
        ).fetchone()
        if row is None:
            return
        if row["breaker"] == "disabled":
            raise Blocked(
                f"source {source.key} is disabled after blocks in two weeks in a row"
                f" ({row['reason']}); a person must run `collect-prices source reset {source.key}`"
            )
        if row["breaker"] == "open":
            if row["opened_week"] == iso_week(self._clock.now()):
                raise Blocked(f"source {source.key} is blocked until the end of the week")
            # A new week: the breaker closes by itself for one try (section 9.3).
            self._conn.execute(
                "UPDATE source_state SET breaker = 'closed' WHERE source = ?", (source.key,)
            )
            log.info("breaker source=%s state=closed reason=new-week", source.key)

    def earliest_request(self, host: str) -> datetime:
        """The earliest time of the next request to ``host``, without jitter."""
        now = self._clock.now()
        moment = now
        group = site_group(host)
        last_end = self._last_request_end(group)
        if last_end is not None:
            delay = max(self._net.min_delay_seconds, self._crawl_delay(host) or 0.0)
            moment = max(moment, last_end + timedelta(seconds=delay))
        row = self._conn.execute(
            "SELECT not_before FROM group_state WHERE site_group = ?", (group,)
        ).fetchone()
        not_before = None if row is None else _parse_time(row[0])
        if not_before is not None:
            moment = max(moment, not_before)
        return moment

    def budget_left(self, host: str) -> int:
        """Requests left for the site group of ``host`` (the smallest of its budgets).
        All the hosts of a company share it (politeness 2.1), and every command counts:
        timer runs and manual commands alike, from the request log.

        The budgets: this run; the last hour; today and the last 24 hours; this ISO
        week and the last 7 days. The rolling windows exist because a burst of
        manual commands across local midnight passed both calendar days and caused
        the Cloudflare challenge of 2026-12-08 (politeness 2.2 and 5)."""
        now = self._clock.now()
        week = min(week_start(now), now - timedelta(days=7))
        run, hour, day, last_24h, iso_week_count, last_7d = self._conn.execute(
            """SELECT
                 count(*) FILTER (WHERE run_id = ?),
                 count(*) FILTER (WHERE started_at > ?),
                 count(*) FILTER (WHERE started_at >= ?),
                 count(*) FILTER (WHERE started_at > ?),
                 count(*) FILTER (WHERE started_at >= ?),
                 count(*) FILTER (WHERE started_at > ?)
               FROM http_requests WHERE site_group = ? AND started_at >= ?""",
            (
                self._run_id,
                format_timestamp(now - timedelta(hours=1)),
                format_timestamp(day_start(now)),
                format_timestamp(now - timedelta(hours=24)),
                format_timestamp(week_start(now)),
                format_timestamp(now - timedelta(days=7)),
                site_group(host),
                format_timestamp(week),
            ),
        ).fetchone()
        return min(
            self._net.requests_per_run - run,
            self._net.requests_per_hour - hour,
            self._net.requests_per_day - max(day, last_24h),
            self._net.requests_per_week - max(iso_week_count, last_7d),
        )

    def search_budget_left(self, host: str, limits: DiscoveryConfig) -> int:
        """Searches left for the group of ``host`` under the discovery budget (10.4):
        per run, day and week, and the cap on all the requests of the group today.
        ``GROUP_SEARCH_LIMITS`` makes the limits of a group smaller (``metro``)."""
        now = self._clock.now()
        # The day is the calendar day or the last 24 hours, whichever has more.
        since = min(day_start(now), now - timedelta(hours=24))
        run, day, last_24h, week, everything, everything_24h = self._conn.execute(
            """SELECT
                 count(*) FILTER (WHERE purpose = 'search' AND run_id = ?),
                 count(*) FILTER (WHERE purpose = 'search' AND started_at >= ?),
                 count(*) FILTER (WHERE purpose = 'search' AND started_at > ?),
                 count(*) FILTER (WHERE purpose = 'search' AND started_at >= ?),
                 count(*) FILTER (WHERE started_at >= ?),
                 count(*) FILTER (WHERE started_at > ?)
               FROM http_requests WHERE site_group = ? AND started_at >= ?""",
            (
                self._run_id,
                format_timestamp(day_start(now)),
                format_timestamp(now - timedelta(hours=24)),
                format_timestamp(week_start(now)),
                format_timestamp(day_start(now)),
                format_timestamp(now - timedelta(hours=24)),
                site_group(host),
                format_timestamp(min(since, week_start(now))),
            ),
        ).fetchone()
        day, everything = max(day, last_24h), max(everything, everything_24h)
        per_day, per_week, cap = GROUP_SEARCH_LIMITS.get(
            site_group(host), (limits.searches_per_day, limits.searches_per_week, 10**9)
        )
        if everything_24h >= cap:
            return 0
        return min(
            per_day - day,
            per_week - week,
            limits.searches_per_run - run,
            limits.searches_per_day - day,
            limits.searches_per_week - week,
            limits.group_requests_per_day - everything,
            self.budget_left(host),
        )

    def robots_policy(self, source: SourceSpec, host: str) -> RobotsPolicy:
        """The robots.txt of ``host``: fetched if the copy is missing or older than 30
        days when the client may fetch it, else the stored copy (allow all if none)."""
        policy = self._robots.get(host)
        if policy is None:
            policy = self._load_robots(source, host)
            self._robots[host] = policy
            if policy.crawl_delay is not None:
                self._conn.execute(
                    "UPDATE host_state SET crawl_delay_seconds = ? WHERE host = ?",
                    (policy.crawl_delay, host),
                )
        return policy

    def report_unparsable(self, source: SourceSpec, url: str, body: bytes) -> None:
        """The adapter could not read a page. Three in a row trip the breaker (9.1)."""
        self._check_autocommit()
        path = self._save_raw(source, _host(url), body)
        self._ensure_source_row(source.key)
        streak = self._conn.execute(
            "UPDATE source_state SET unparsable_in_row = unparsable_in_row + 1"
            " WHERE source = ? RETURNING unparsable_in_row",
            (source.key,),
        ).fetchone()[0]
        log.warning(
            "unparsable source=%s url=%s raw=%s streak=%d", source.key, mask_url(url), path, streak
        )
        # One open incident per URL, for the quality page (smoke test 1, B4).
        open_one = self._conn.execute(
            """SELECT 1 FROM incidents WHERE source = ? AND url = ? AND kind = 'unparsable'
                 AND acknowledged = 0""",
            (source.key, mask_url(url)),
        ).fetchone()
        if open_one is None:
            self._incident(
                source.key, _host(url), url, "unparsable",
                signature=f"{streak} unparsable in a row", raw_path=path,
            )  # fmt: skip
        if streak >= UNPARSABLE_STREAK_LIMIT:
            self._trip(
                source,
                url,
                status=None,
                signature=f"{streak} unparsable responses in a row",
                headers=None,
                body=body,
                raw_path=path,
            )

    def forget_validators(self, url: str) -> None:
        """Drop the ETag and Last-Modified of a URL, so the next request is unconditional."""
        self._check_autocommit()
        self._conn.execute("DELETE FROM url_validators WHERE url = ?", (url,))

    def report_parsed(self, source: SourceSpec) -> None:
        self._check_autocommit()
        self._conn.execute(
            "UPDATE source_state SET unparsable_in_row = 0 WHERE source = ?", (source.key,)
        )

    def _check_autocommit(self) -> None:
        """The request log, the delays and the breaker must survive any rollback of
        the caller: they are written at once, never inside a transaction."""
        if self._conn.in_transaction:
            raise RuntimeError(
                "PoliteClient used inside a transaction: fetch first, then save the"
                " observation in its own transaction"
            )

    # ------------------------------------------------------------------- robots

    def _check_robots(self, source: SourceSpec, url: str) -> None:
        """robots.txt is a hint since 2026-12-06 (docs/politeness.md 4): a disallowed
        path is logged once per URL in a run, and the request is still sent."""
        host = _host(url)
        group = site_group(host)
        if group in self._stopped:
            raise HostStopped(f"{group}: {self._stopped[group]}")
        policy = self.robots_policy(source, host)
        if (
            policy.access is Access.RULES
            and not policy.allows(url)
            and url not in self._robots_hints
        ):
            self._robots_hints.add(url)
            log.info("robots-hint source=%s url=%s: disallowed, sent anyway", source.key,
                     mask_url(url))  # fmt: skip

    def _load_robots(self, source: SourceSpec, host: str) -> RobotsPolicy:
        self._conn.execute("INSERT OR IGNORE INTO host_state (host) VALUES (?)", (host,))
        state = self._host_state(host)
        now = self._clock.now()
        fetched_at = _parse_time(state["robots_fetched_at"])
        if not self._fetch_robots:
            return self._policy_from_state(state, "stored")
        if fetched_at is not None and now - fetched_at < ROBOTS_REFRESH:
            return self._policy_from_state(state, "cached")
        return self._fetch_robots_txt(source, host, state)

    @staticmethod
    def _policy_from_state(state: sqlite3.Row, how: str) -> RobotsPolicy:
        status = state["robots_status"]
        if status is not None and 200 <= status < 300:
            return RobotsPolicy(Access.RULES, f"robots.txt {how}", state["robots_body"])
        return RobotsPolicy(Access.ALLOW_ALL, f"robots.txt status {status} ({how})")

    def _fetch_robots_txt(self, source: SourceSpec, host: str, state: sqlite3.Row) -> RobotsPolicy:
        url = f"https://{host}/robots.txt"
        has_copy = state["robots_body"] is not None
        validators = (state["robots_etag"], state["robots_last_modified"]) if has_copy else None
        response: Response | None = None
        for hop in range(self._net.max_redirects + 1):
            try:
                response = self._send_with_retries(
                    source,
                    url,
                    accept="text/plain",
                    validators=validators if hop == 0 else None,
                    retries=0,
                    is_robots=True,
                )
            except RequestFailed as error:
                return self._robots_unreachable(source, host, state, str(error))
            if response.status in REDIRECT_STATUSES and "location" in response.headers:
                url = urljoin(url, response.headers["location"])  # may be another host
                continue
            break
        else:
            reason = f"more than {self._net.max_redirects} redirects for robots.txt"
            self._incident(source.key, host, url, "robots_redirects", signature=reason)
            return RobotsPolicy(Access.DISALLOW_ALL, reason)
        assert response is not None
        now = format_timestamp(self._clock.now())
        status = response.status
        if status == 304:
            self._conn.execute(
                "UPDATE host_state SET robots_fetched_at = ?, robots_unreachable_since = NULL"
                " WHERE host = ?",
                (now, host),
            )
            return self._policy_from_state(state, "not modified")
        if 200 <= status < 300:
            if "html" in response.headers.get("content-type", "").lower():
                # RFC 9309 parses it anyway (no rules: allow all), but a person should
                # look: robots.txt may redirect to a home or login page.
                log.warning("robots-html host=%s url=%s: robots.txt answered HTML", host, url)
            body = decode_robots(response.body)
            self._conn.execute(
                """UPDATE host_state SET robots_status = ?, robots_body = ?,
                   robots_fetched_at = ?, robots_etag = ?, robots_last_modified = ?,
                   robots_unreachable_since = NULL, crawl_delay_seconds = NULL
                   WHERE host = ?""",
                (
                    status,
                    body,
                    now,
                    response.headers.get("etag"),
                    response.headers.get("last-modified"),
                    host,
                ),
            )
            return RobotsPolicy(Access.RULES, "robots.txt fetched", body)
        if 400 <= status < 500:
            if status not in GONE_STATUSES:
                log.warning("robots-unavailable host=%s status=%d treated=allow-all", host, status)
            self._conn.execute(
                """UPDATE host_state SET robots_status = ?, robots_body = NULL,
                   robots_fetched_at = ?, robots_etag = NULL, robots_last_modified = NULL,
                   robots_unreachable_since = NULL, crawl_delay_seconds = NULL
                   WHERE host = ?""",
                (status, now, host),
            )
            return RobotsPolicy(Access.ALLOW_ALL, f"robots.txt status {status}")
        return self._robots_unreachable(source, host, state, f"status {status}")

    def _robots_unreachable(
        self, source: SourceSpec, host: str, state: sqlite3.Row, reason: str
    ) -> RobotsPolicy:
        now = self._clock.now()
        since = _parse_time(state["robots_unreachable_since"]) or now
        self._conn.execute(
            "UPDATE host_state SET robots_unreachable_since = ? WHERE host = ?",
            (format_timestamp(since), host),
        )
        log.warning("robots-unreachable host=%s reason=%s", host, reason)
        if now - since > ROBOTS_UNREACHABLE_INCIDENT and host not in self._robots_incident_reported:
            self._robots_incident_reported.add(host)
            self._incident(
                source.key,
                host,
                f"https://{host}/robots.txt",
                "robots_unreachable",
                signature=f"unreachable since {format_timestamp(since)}",
            )
        fetched_at = _parse_time(state["robots_fetched_at"])
        status = state["robots_status"]
        max_age = ROBOTS_REFRESH + ROBOTS_STALE_GRACE
        has_rules = status is not None and 200 <= status < 300
        if has_rules and fetched_at is not None and now - fetched_at < max_age:
            # RFC 9309 section 2.4 allows a cached copy for a while (section 4.3).
            return self._policy_from_state(state, "stale copy, host unreachable")
        return RobotsPolicy(Access.DISALLOW_ALL, f"robots.txt unreachable ({reason})")

    # ----------------------------------------------------------------- sending

    def _send_with_retries(
        self,
        source: SourceSpec,
        url: str,
        *,
        accept: str,
        validators: tuple[str | None, str | None] | None,
        retries: int,
        is_robots: bool = False,
        request: tuple[str, bytes, Mapping[str, str]] | None = None,
    ) -> Response:
        fetcher = self._fetcher(_host(url), is_robots=is_robots)
        host = site_group(_host(url))  # failures and stops count per site group
        headers = self._headers(fetcher, source, accept, validators)
        method, content = self._add_request_headers(headers, source, request, is_robots)
        attempt = 0
        not_before: float | None = None  # monotonic deadline of the next retry
        while True:
            try:
                response = self._send_once(
                    fetcher,
                    source,
                    url,
                    headers,
                    method=method,
                    content=content,
                    attempt=attempt,
                    not_before=not_before,
                    is_robots=is_robots,
                )
            except RequestFailed as error:
                self._note_failure(source, url, str(error))  # too_large, decoding...
                raise
            except _Transient as error:
                stopped = self._note_failure(source, url, error.kind)
                if attempt >= retries:
                    raise RequestFailed(f"{error.kind} for {mask_url(url)}") from None
                if stopped:
                    raise HostStopped(f"{host}: {self._stopped[host]}") from None
                attempt += 1
                not_before = self._clock.monotonic() + self._backoff(attempt)
                log.warning("retry host=%s attempt=%d reason=%s", host, attempt, error.kind)
                continue

            signature = challenges.detect(response.status, response.headers, response.body)
            if signature is not None or response.status in TRIP_STATUSES:
                # The trip comes first; _trip reads Retry-After itself (section 8.3).
                self._trip(
                    source,
                    url,
                    status=response.status,
                    signature=signature or f"status:{response.status}",
                    headers=response.headers,
                    body=response.body,
                )

            if response.status in RETRY_STATUSES or response.status == 408:
                wait = parse_retry_after(response.headers.get("retry-after"), self._clock.now())
                if wait is not None and wait > MAX_SHORT_RETRY_AFTER:
                    self._set_not_before(_host(url), wait)
                    self._stop_host(host, f"Retry-After of {wait:.0f} s")
                stopped = self._note_failure(source, url, f"status {response.status}")
                limit = min(retries, 1) if response.status == 408 else retries
                if attempt >= limit:
                    return response
                if stopped:
                    raise HostStopped(f"{host}: {self._stopped[host]}")
                attempt += 1
                if wait is None:
                    wait = self._backoff(attempt)
                else:
                    wait += self._rng.uniform(0, self._net.jitter_seconds)
                not_before = self._clock.monotonic() + wait
                log.warning(
                    "retry host=%s attempt=%d reason=status-%d", host, attempt, response.status
                )
                continue

            if response.status >= 400 and response.status not in GONE_STATUSES:
                self._note_failure(source, url, f"status {response.status}")  # 500, 400...
            elif response.status < 300 or response.status in {304, *GONE_STATUSES}:
                self._conn.execute(
                    "UPDATE group_state SET failure_streak = 0, last_timeout_at = NULL"
                    " WHERE site_group = ?",
                    (host,),
                )
            return response

    def _send_once(
        self,
        fetcher: Fetcher,
        source: SourceSpec,
        url: str,
        headers: Mapping[str, str],
        *,
        attempt: int,
        not_before: float | None,
        is_robots: bool,
        method: str = "GET",
        content: bytes | None = None,
    ) -> Response:
        host = _host(url)
        group = site_group(host)
        if group in self._stopped:
            raise HostStopped(f"{group}: {self._stopped[group]}")
        self._check_host_block(host)
        self._check_not_before(source, host)
        left = self.budget_left(host)
        if left <= 0:
            log.warning("budget-exhausted host=%s group=%s", host, group)
            raise BudgetExhausted(f"request budget of site group {group} is used up")

        slept = self._wait_for_slot(source, host, not_before)
        started_at = self._clock.now()
        start = self._clock.monotonic()
        # The row exists before the request goes out: a crash over-counts, never
        # under-counts (politeness 11.2).
        row_id = self._record_start(
            source, url, started_at=started_at, attempt=attempt, slept=slept,
            is_robots=is_robots, method=method,
        )  # fmt: skip

        result = Transfer()
        try:
            fetcher.send(
                url, headers, start, result=result, limit=self._body_limit(source),
                method=method, content=content,
            )  # fmt: skip
        finally:
            status, error_kind = result.status, result.error_kind
            if status is None and error_kind is None:
                error_kind = "interrupted"  # SIGTERM, Ctrl-C or a bug during the request
            downloaded = result.downloaded
            ended_at = self._clock.now()
            duration_ms = round((self._clock.monotonic() - start) * 1000)
            self._record_end(
                row_id,
                url,
                ended_at=ended_at,
                status=status if error_kind is None else None,
                error_kind=error_kind,
                downloaded=downloaded,
                duration_ms=duration_ms,
                attempt=attempt,
                slept=slept,
                headers=headers,
                method=method,
            )

        if error_kind in _TRANSIENT_ERRORS:
            raise _Transient(error_kind)
        if error_kind is not None:
            raise RequestFailed(f"{error_kind} for {mask_url(url)}")
        assert status is not None
        return Response(url, status, result.headers, result.body, not_modified=status == 304)

    def _body_limit(self, source: SourceSpec) -> int:
        if source.max_body_bytes is None:
            return self._net.max_body_bytes
        return min(max(source.max_body_bytes, self._net.max_body_bytes), MAX_BODY_HARD_LIMIT)

    @staticmethod
    def _add_request_headers(
        headers: dict[str, str],
        source: SourceSpec,
        request: tuple[str, bytes, Mapping[str, str]] | None,
        is_robots: bool,
    ) -> tuple[str, bytes | None]:
        """Add the API headers of the source and of the request; return the method
        and the body. robots.txt gets only the headers of section 3.2."""
        if not is_robots:
            headers.update(source.headers)
        if request is None:
            return "GET", None
        method, content, extra = request
        headers.update(extra)
        return method, content

    def _headers(
        self,
        fetcher: Fetcher,
        source: SourceSpec,
        accept: str,
        validators: tuple[str | None, str | None] | None,
    ) -> dict[str, str]:
        headers = fetcher.identity_headers()
        if fetcher is self._httpx:
            headers["Accept"] = accept
            headers["Accept-Encoding"] = self._accept_encoding
        elif accept != HTML_ACCEPT:
            # curl_cffi sends the Accept of a Chrome navigation; an API call says JSON.
            headers["Accept"] = accept
        headers["Accept-Language"] = source.accept_language or self._net.accept_language
        if validators is not None:
            etag, last_modified = validators
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified
        return headers

    def _wait_for_slot(self, source: SourceSpec, host: str, not_before: float | None) -> float:
        """Sleep until the host may get the next request. Return the seconds slept.

        Inside a run the delay counts on the monotonic clock from the end of the last
        request. The stored wall time is used only for the first request to a host.
        """
        now = self._clock.monotonic()
        wait = 0.0
        group = site_group(host)
        last_end = self._last_end.get(group)
        stored = None if last_end is not None else self._stored_last_end(group)
        if last_end is not None or stored is not None:
            delay = max(self._net.min_delay_seconds, self._crawl_delay(host) or 0.0)
            delay += self._rng.uniform(0, self._net.jitter_seconds)
            if last_end is not None:
                wait = last_end + delay - now
            elif stored is not None:
                self._check_skew(source, host, stored, "last_request_end_at", SKEW_LIMIT)
                wait = (stored - self._clock.now()).total_seconds() + delay
        if not_before is not None:
            wait = max(wait, not_before - now)
        if self._min_gap and self._last_end_any is not None:
            wait = max(wait, self._last_end_any + self._min_gap - now)
        if wait > 0:
            self._clock.sleep(wait)
            return wait
        return 0.0

    def _backoff(self, attempt: int) -> float:
        """Full jitter: uniform(0, min(900, 60 * 2 ** attempt)) (section 8.2)."""
        return self._rng.uniform(0, min(BACKOFF_CAP, BACKOFF_BASE * 2**attempt))

    def _last_request_end(self, group: str) -> datetime | None:
        """The end of the last request to the group as a wall time (for the plan)."""
        if group in self._last_end:
            ago = self._clock.monotonic() - self._last_end[group]
            return self._clock.now() - timedelta(seconds=ago)
        return self._stored_last_end(group)

    def _stored_last_end(self, group: str) -> datetime | None:
        row = self._conn.execute(
            "SELECT last_request_end_at FROM group_state WHERE site_group = ?", (group,)
        ).fetchone()
        return None if row is None else _parse_time(row[0])

    def _crawl_delay(self, host: str) -> float | None:
        policy = self._robots.get(host)
        if policy is not None:
            return policy.crawl_delay
        row = self._conn.execute(
            "SELECT crawl_delay_seconds FROM host_state WHERE host = ?", (host,)
        ).fetchone()
        return None if row is None else row[0]

    def _check_not_before(self, source: SourceSpec, host: str) -> None:
        row = self._conn.execute(
            "SELECT not_before FROM group_state WHERE site_group = ?", (site_group(host),)
        ).fetchone()
        not_before = None if row is None else _parse_time(row[0])
        if not_before is not None and self._clock.now() < not_before:
            limit = timedelta(seconds=MAX_RETRY_AFTER) + SKEW_LIMIT
            self._check_skew(source, host, not_before, "not_before", limit)
            self._stop_host(host, f"not before {format_timestamp(not_before)} (Retry-After)")

    def host_blocked_by(self, host: str) -> str | None:
        """The source whose breaker trip blocks the site group of ``host`` for every
        source, or None.

        The block lasts as long as that breaker: open in the week of the trip, or
        disabled until ``source reset`` (politeness 9.1). The company blocked the IP
        address, not a source name or a host.
        """
        row = self._conn.execute(
            """SELECT g.blocked_by FROM group_state g
               JOIN source_state s ON s.source = g.blocked_by
               WHERE g.site_group = ? AND (s.breaker = 'disabled'
                 OR (s.breaker = 'open' AND s.opened_week = ?))""",
            (site_group(host), iso_week(self._clock.now())),
        ).fetchone()
        return None if row is None else row[0]

    def _check_host_block(self, host: str) -> None:
        blocked_by = self.host_blocked_by(host)
        if blocked_by is not None:
            self._stop_host(host, f"blocked after a breaker trip of source {blocked_by}")

    def _check_skew(
        self, source: SourceSpec, host: str, moment: datetime, what: str, limit: timedelta
    ) -> None:
        """A stored time far in the future: the clock is wrong now, or was wrong when it
        was stored. Never sleep until then: stop the host and tell a person (section 5)."""
        ahead = moment - self._clock.now()
        if ahead <= limit:
            return
        reason = f"clock skew: {what} is {format_timestamp(moment)}, {ahead} ahead"
        log.error("clock-skew host=%s %s", host, reason)
        self._incident(source.key, host, None, "clock_skew", signature=reason)
        self._stop_host(host, reason)

    def _group_row(self, group: str) -> None:
        self._conn.execute("INSERT OR IGNORE INTO group_state (site_group) VALUES (?)", (group,))

    def _set_not_before(self, host: str, seconds: float) -> None:
        moment = self._clock.now() + timedelta(seconds=math.ceil(seconds))
        group = site_group(host)
        self._group_row(group)
        self._conn.execute(
            "UPDATE group_state SET not_before = max(coalesce(not_before, ''), ?)"
            " WHERE site_group = ?",
            (format_timestamp(moment), group),
        )

    def _stop_host(self, host: str, reason: str) -> NoReturn:
        group = site_group(host)
        self._stopped[group] = reason
        log.warning("host-stopped host=%s group=%s reason=%s", host, group, reason)
        raise HostStopped(f"{group}: {reason}")

    def _note_failure(self, source: SourceSpec, url: str, kind: str) -> bool:
        """Count a failed request: a network error, a timeout, any 5xx, a 4xx that does
        not trip the breaker (except 404 and 410), a body too large or that does not
        decode. Each retry counts. After 3 in a row, stop the group for the run (8.1).
        The streak is stored per group, so it goes on from one command to the next.
        Two timeouts in a row within an hour stop the group for 6 hours.

        Return True if the group is now stopped. The current request still ends as it
        would (failed after its retries); the next request to the group is refused.
        """
        group = site_group(_host(url))
        now = self._clock.now()
        self._group_row(group)
        streak, last_timeout = self._conn.execute(
            "SELECT failure_streak + 1, last_timeout_at FROM group_state WHERE site_group = ?",
            (group,),
        ).fetchone()
        timeout = kind in _TIMEOUTS
        self._conn.execute(
            "UPDATE group_state SET failure_streak = ?, last_timeout_at = ? WHERE site_group = ?",
            (streak, format_timestamp(now) if timeout else None, group),
        )
        previous = _parse_time(last_timeout)
        if timeout and previous is not None and now - previous <= TIMEOUT_WINDOW:
            self._set_not_before(_host(url), TIMEOUT_PAUSE.total_seconds())
            reason = (
                f"2 timeouts in a row: no request before {format_timestamp(now + TIMEOUT_PAUSE)}"
            )
            self._incident(source.key, _host(url), url, "timeouts", signature=reason)
            self._stopped.setdefault(group, reason)
            log.warning("host-stopped group=%s reason=%s", group, reason)
        if streak >= FAILURE_STREAK_LIMIT and group not in self._stopped:
            reason = f"{streak} failed requests in a row (last: {kind})"
            self._stopped[group] = reason
            log.warning("host-stopped group=%s reason=%s", group, reason)
        return group in self._stopped

    def _record_start(
        self,
        source: SourceSpec,
        url: str,
        *,
        started_at: datetime,
        attempt: int,
        slept: float,
        is_robots: bool,
        method: str = "GET",
    ) -> int:
        """Write the request row ("in_flight") and the host's last request time."""
        host = _host(url)
        row_id = self._conn.execute(
            """INSERT INTO http_requests (run_id, source, host, site_group, url, started_at,
               error_kind, attempt, slept_ms, is_robots, purpose, method)
               VALUES (?, ?, ?, ?, ?, ?, 'in_flight', ?, ?, ?, ?, ?) RETURNING id""",
            (
                self._run_id,
                source.key,
                host,
                site_group(host),
                mask_url(url),
                format_timestamp(started_at),
                attempt,
                round(slept * 1000),
                int(is_robots),
                self.purpose,
                method,
            ),
        ).fetchone()[0]
        self._set_last_end(host, started_at, self._clock.monotonic())
        self.requests_sent += 1
        return row_id

    def _set_last_end(self, host: str, moment: datetime, monotonic: float) -> None:
        group = site_group(host)
        self._group_row(group)
        self._conn.execute(
            "UPDATE group_state SET last_request_end_at = ? WHERE site_group = ?",
            (_ceil_timestamp(moment), group),
        )
        self._last_end[group] = monotonic
        self._last_end_any = monotonic

    def _record_end(
        self,
        row_id: int,
        url: str,
        *,
        ended_at: datetime,
        status: int | None,
        error_kind: str | None,
        downloaded: int,
        duration_ms: int,
        attempt: int,
        slept: float,
        headers: Mapping[str, str],
        method: str = "GET",
    ) -> None:
        host = _host(url)
        conditional = "If-None-Match" in headers or "If-Modified-Since" in headers
        cache = "hit-304" if status == 304 and conditional else "miss"
        self._conn.execute(
            """UPDATE http_requests SET status = ?, error_kind = ?, bytes = ?,
               duration_ms = ?, cache = ? WHERE id = ?""",
            (status, error_kind, downloaded, duration_ms, cache, row_id),
        )
        self._set_last_end(host, ended_at, self._clock.monotonic())
        log.info(
            "request method=%s host=%s path=%s status=%s bytes=%d ms=%d attempt=%d"
            " slept_ms=%d cache=%s",
            method,
            host,
            mask_url(urlunsplit(urlsplit(url)._replace(scheme="", netloc=""))),
            status if error_kind is None else error_kind,
            downloaded,
            duration_ms,
            attempt,
            round(slept * 1000),
            cache,
        )

    # ------------------------------------------------------------ validators

    def _validators(self, url: str) -> tuple[str | None, str | None]:
        row = self._conn.execute(
            "SELECT etag, last_modified FROM url_validators WHERE url = ?", (url,)
        ).fetchone()
        return (None, None) if row is None else (row["etag"], row["last_modified"])

    def save_validators(self, response: Response) -> None:
        """Keep the ETag and Last-Modified of a response that the adapter could read.

        ``get`` never keeps them itself (politeness 10.2): after a page that did not
        parse, the next request must ask in full. Call it in the transaction that
        saves the reading, so the validators always belong to the last reading.
        """
        url, headers = response.url, response.headers
        etag, last_modified = headers.get("etag"), headers.get("last-modified")
        if etag is None and last_modified is None:
            return
        self._conn.execute(
            """INSERT INTO url_validators (url, etag, last_modified, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (url) DO UPDATE SET etag = excluded.etag,
                 last_modified = excluded.last_modified, updated_at = excluded.updated_at""",
            (url, etag, last_modified, format_timestamp(self._clock.now())),
        )

    # -------------------------------------------------------------- breaker

    def _ensure_source_row(self, key: str) -> None:
        self._conn.execute("INSERT OR IGNORE INTO source_state (source) VALUES (?)", (key,))

    def _trip(
        self,
        source: SourceSpec,
        url: str,
        *,
        status: int | None,
        signature: str,
        headers: httpx.Headers | None,
        body: bytes,
        raw_path: str | None = None,
    ) -> NoReturn:
        now = self._clock.now()
        week = iso_week(now)
        self._ensure_source_row(source.key)
        row = self._conn.execute(
            "SELECT opened_week, trip_weeks_in_row FROM source_state WHERE source = ?",
            (source.key,),
        ).fetchone()
        if row["opened_week"] == week:
            in_row = max(1, row["trip_weeks_in_row"])
        elif row["opened_week"] == previous_iso_week(now):
            in_row = row["trip_weeks_in_row"] + 1
        else:
            in_row = 1
        state = "disabled" if in_row >= 2 else "open"
        self._conn.execute(
            """UPDATE source_state SET breaker = ?, reason = ?, opened_at = ?, opened_week = ?,
               trip_weeks_in_row = ?, unparsable_in_row = 0 WHERE source = ?""",
            (state, signature, format_timestamp(now), week, in_row, source.key),
        )
        host = _host(url)
        if raw_path is None and body:
            raw_path = self._save_raw(source, host, body)
        self._incident(
            source.key,
            host,
            url,
            "breaker",
            status=status,
            signature=signature,
            headers=None if headers is None else _safe_headers(headers),
            raw_path=raw_path,
        )
        self._blocked.add(source.key)
        # The whole company: every host of the group, for every source (9.1).
        group = site_group(host)
        self._group_row(group)
        self._conn.execute(
            "UPDATE group_state SET blocked_by = ? WHERE site_group = ?", (source.key, group)
        )
        self._stopped.setdefault(group, f"blocked after a breaker trip of source {source.key}")
        if headers is not None:
            try:
                wait = parse_retry_after(headers.get("retry-after"), now)
                if wait is not None:
                    self._set_not_before(host, wait)
            except Exception:  # a bad header must never cancel a trip
                log.exception("retry-after host=%s could not be stored", host)
        log.error(
            "breaker-trip source=%s host=%s url=%s status=%s signature=%s state=%s",
            source.key,
            host,
            mask_url(url),
            status,
            signature,
            state,
        )
        keys = {name.lower() for name, _value in source.headers} & API_KEY_HEADERS
        if status in {401, 403} and keys:
            # The site may have changed the public key of its script (politeness
            # review m8 Q2): the owner should not wait a week to learn it.
            log.error(
                "check the API key source=%s: %s %s can mean that the site changed its key;"
                " compare it with the key of the website's script, then run source reset",
                source.key,
                status,
                ", ".join(sorted(keys)),
            )
        raise Blocked(f"source {source.key} blocked: {signature} on {mask_url(url)}")

    def _incident(
        self,
        source: str,
        host: str | None,
        url: str | None,
        kind: str,
        *,
        status: int | None = None,
        signature: str | None = None,
        headers: str | None = None,
        raw_path: str | None = None,
    ) -> None:
        self._conn.execute(
            """INSERT INTO incidents (at, run_id, source, host, url, kind, status, signature,
               headers, raw_path) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                format_timestamp(self._clock.now()),
                self._run_id,
                source,
                host,
                None if url is None else mask_url(url),
                kind,
                status,
                signature,
                headers,
                raw_path,
            ),
        )
        hint = _INCIDENT_HINTS.get(signature or "", "")
        log.error(
            "incident source=%s host=%s kind=%s signature=%s%s", source, host, kind, signature, hint
        )

    def _save_raw(self, source: SourceSpec, host: str, body: bytes) -> str:
        now = self._clock.now()
        path = raw.save(
            self._raw_dir, source.key, week=iso_week(now), host=host, moment=now, body=body
        )
        return str(path)

    def _host_state(self, host: str) -> sqlite3.Row:
        return self._conn.execute("SELECT * FROM host_state WHERE host = ?", (host,)).fetchone()


def hosts_of(urls: Iterable[str]) -> frozenset[str]:
    return frozenset(_host(url) for url in urls)
