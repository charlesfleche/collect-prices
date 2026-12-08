"""Common code of the adapters that read product pages through the http module."""

import logging
import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar
from urllib.parse import urlsplit

from collect_prices import db
from collect_prices.config import SourceConfig
from collect_prices.http import (
    HTML_ACCEPT,
    HostStopped,
    RequestFailed,
    Response,
    SourceSpec,
    Unreadable,
)
from collect_prices.http.clock import previous_iso_week
from collect_prices.scheduler import SourceJob, Task, finish_task, match_candidates
from collect_prices.sources.base import SourceContext, Unparsable
from collect_prices.sources.records import (
    ProductInfo,
    Reading,
    check_reading,
    copy_last_observation,
    record_observation,
    update_product,
)

log = logging.getLogger(__name__)


class WebAdapter(ABC):
    """An adapter for a site whose product pages carry the price in the HTML.

    A subclass sets ``name`` and ``hosts`` and implements ``parse``. Everything else
    (scheduling, delays, robots.txt, 304, 404, breaker, observations) is common.

    It fits a site with one HTML page per product. For a banner that prices per
    store, ``page_url`` and ``parse_page`` receive the store configuration
    (``store_id``, ``address``, ``options``). A site that gives prices only through
    a JSON API needs its own adapter: see docs/adding-a-source.md.
    """

    name: ClassVar[str]
    uses_network: ClassVar[bool] = True
    hosts: ClassVar[frozenset[str]]
    accept_language: ClassVar[str | None] = None

    @abstractmethod
    def parse(self, url: str, body: bytes) -> tuple[ProductInfo, Reading]:
        """Read one product page. Raise ``Unparsable`` rather than guess."""

    accept: ClassVar[str] = HTML_ACCEPT

    def page_url(self, store: SourceConfig, url: str, now: datetime) -> str:
        """The URL to request for the product URL of a match, at this store."""
        return url

    def fetch(self, context: SourceContext, spec: SourceSpec, url: str) -> Response:
        """Request one product. An adapter that must check the store first overrides it."""
        return context.client.get(spec, url, accept=self.accept)

    def spec_for(self, source: SourceConfig) -> SourceSpec:
        """The client view of a configured source: an API adapter adds its headers."""
        return self.spec(source.key)

    def parse_page(self, store: SourceConfig, url: str, body: bytes) -> tuple[ProductInfo, Reading]:
        """``parse``, for an adapter whose page depends on the store."""
        return self.parse(url, body)

    # A part of the sitemap URL to prefer among those that robots.txt lists, such as
    # "sitemap_ca_fr" for the French catalogue (used by `match suggest`).
    sitemap_hint: ClassVar[str | None] = None

    def is_product_url(self, url: str) -> bool:
        """True for a URL that can be a product page (used by `match suggest`)."""
        return urlsplit(url).hostname in self.hosts

    def product_id_from_url(self, url: str) -> str:
        return url

    def spec(self, key: str) -> SourceSpec:
        return SourceSpec(key, self.hosts, self.accept_language)

    def job(self, context: SourceContext) -> SourceJob:
        spec = self.spec_for(context.source)
        candidates = match_candidates(context.conn, context.source.key)
        gone = _GoneCount()
        return SourceJob(spec, candidates, lambda task: self._execute(context, spec, task, gone))

    def _execute(
        self, context: SourceContext, spec: SourceSpec, task: Task, gone: "_GoneCount"
    ) -> str | None:
        conn, client = context.conn, context.client
        if task.product_id is None:
            raise ValueError(f"task {task.id} has no product")
        if gone.in_row >= MANY_GONE:
            raise HostStopped(f"{MANY_GONE} product pages gone in a row: check the matches")
        page_url = self.page_url(context.source, task.url, client.clock.now())
        response = self.fetch(context, spec, page_url)
        now = client.clock.now()
        if response.status in {404, 410}:
            if not gone.store_checked:
                gone.store_checked = True
                self.check_store_on_gone(context, spec, task)  # may stop the source
            gone.add(context, task)
            _check_gone_twice(context, task, response.status)
            return "gone"
        if response.url != page_url and not self._same_product(conn, task, response.url):
            # A retired product sent to another product or to a category page. Not a
            # block and not an unparsable page: a match for a person to fix (review
            # m3 S5). Nothing is recorded on the product.
            gone.add(context, task)
            reason = f"moved to {response.url}"
            log.warning("moved source=%s url=%s to=%s", task.source, task.url, response.url)
            _incident_once(context, task, "moved", reason)
            with db.transaction(conn):
                finish_task(conn, task, "gone", now, reason)
            return None
        gone.in_row = 0
        if response.not_modified:
            with db.transaction(conn):
                if copy_last_observation(conn, task.product_id, context.run_id, now):
                    finish_task(conn, task, "not_modified", now)
                    return None
            # A 304 with nothing to copy (the last 200 did not parse): ask again in full.
            client.forget_validators(task.url)
            raise RequestFailed(f"304 without a previous reading for {task.url}")
        try:
            info, reading = self.parse_page(context.source, response.url, response.body)
            check_reading(reading)  # for every adapter (reviews m3 S2, m8 S1)
        except Unparsable as error:
            # The validators are not kept: next week asks in full (politeness 10.2).
            client.report_unparsable(spec, task.url, response.body)  # may trip the breaker
            raise Unreadable(f"unparsable page {task.url}: {error}") from error
        client.report_parsed(spec)
        stored_id = _source_product_id(conn, task.product_id)
        if info.source_product_id != stored_id:
            # The page is another product than the match (review m3 S5).
            reason = f"page of product {info.source_product_id}, match is {stored_id}"
            log.warning("identity source=%s url=%s: %s", task.source, task.url, reason)
            _incident_once(context, task, "identity", reason)
            with db.transaction(conn):
                finish_task(conn, task, "gone", now, reason)
            return None
        with db.transaction(conn):
            update_product(conn, task.product_id, info, now)
            record_observation(
                conn,
                run_id=context.run_id,
                product_id=task.product_id,
                observed_at=now,
                reading=reading,
                size_text=info.size_text,
                size=info.size,
            )
            client.save_validators(response)
            finish_task(conn, task, "done", now)
        return None

    def check_store_on_gone(self, context: SourceContext, spec: SourceSpec, task: Task) -> None:
        """The first gone product of a run: an adapter whose site answers 404 for an
        unknown store checks the store here (smoke test 1, B10). Default: nothing."""
        return

    def _same_product(self, conn: sqlite3.Connection, task: Task, final_url: str) -> bool:
        """A redirect to a new URL of the same product (a renamed slug) is accepted."""
        if not self.is_product_url(final_url):
            return False
        same = self.product_id_from_url(final_url) == _source_product_id(conn, task.product_id)
        if same:
            # The match keeps the new URL, so later reads cost one request, not two
            # (politeness 10.1, smoke test 1, B2). Next week's task uses it.
            log.info("renamed source=%s url=%s now=%s", task.source, task.url, final_url)
            with db.transaction(conn):
                conn.execute(
                    "UPDATE products SET url = ? WHERE id = ?", (final_url, task.product_id)
                )
        return same


# Product pages gone (404, 410, moved) in a row before the source stops for the run:
# the site probably changed its URLs (politeness review m3 Q1).
MANY_GONE = 5


@dataclass(slots=True)
class _GoneCount:
    in_row: int = 0
    store_checked: bool = False  # once per run of the source (smoke test 1, B10)

    def add(self, context: SourceContext, task: Task) -> None:
        self.in_row += 1
        if self.in_row == MANY_GONE:
            log.error("incident source=%s kind=many_gone: check the matches", task.source)
            _incident(context, task, "many_gone", f"{MANY_GONE} product pages gone in a row")


def _source_product_id(conn: sqlite3.Connection, product_id: int | None) -> str | None:
    row = conn.execute(
        "SELECT source_product_id FROM products WHERE id = ?", (product_id,)
    ).fetchone()
    return None if row is None else row[0]


def _incident(
    context: SourceContext, task: Task, kind: str, reason: str, status: int | None = None
) -> None:
    context.conn.execute(
        """INSERT INTO incidents (at, run_id, source, host, url, kind, status, signature)
           VALUES (?, ?, ?, NULL, ?, ?, ?, ?)""",
        (db.format_timestamp(context.client.clock.now()), context.run_id, task.source,
         task.url, kind, status, reason),
    )  # fmt: skip


def _incident_once(
    context: SourceContext, task: Task, kind: str, reason: str, status: int | None = None
) -> None:
    """One open incident per URL and kind, not one each week (politeness review m3 N4)."""
    open_one = context.conn.execute(
        """SELECT 1 FROM incidents WHERE source = ? AND url = ? AND kind = ?
             AND acknowledged = 0""",
        (task.source, task.url, kind),
    ).fetchone()
    if open_one is None:
        _incident(context, task, kind, reason, status)


def _check_gone_twice(context: SourceContext, task: Task, status: int) -> None:
    """A product gone two weeks in a row needs a person to fix the match (politeness 8.1)."""
    conn = context.conn
    now = context.client.clock.now()
    last_week = conn.execute(
        "SELECT state FROM tasks WHERE source = ? AND iso_week = ? AND url = ?",
        (task.source, previous_iso_week(now), task.url),
    ).fetchone()
    log.warning("gone source=%s url=%s status=%d", task.source, task.url, status)
    if last_week is not None and last_week[0] == "gone":
        _incident_once(context, task, "gone", "gone two weeks in a row", status)
        log.error("incident source=%s kind=gone url=%s: fix the match", task.source, task.url)
