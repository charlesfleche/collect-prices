"""Common code of the adapters that read product pages through the http module."""

import logging
from abc import ABC, abstractmethod
from typing import ClassVar
from urllib.parse import urlsplit

from collect_prices import db
from collect_prices.http import RequestFailed, SourceSpec
from collect_prices.http.clock import previous_iso_week
from collect_prices.scheduler import SourceJob, Task, finish_task, match_candidates
from collect_prices.sources.base import SourceContext, Unparsable
from collect_prices.sources.records import (
    ProductInfo,
    Reading,
    copy_last_observation,
    record_observation,
    update_product,
)

log = logging.getLogger(__name__)


class WebAdapter(ABC):
    """An adapter for a site whose product pages carry the price.

    A subclass sets ``name`` and ``hosts`` and implements ``parse``. Everything else
    (scheduling, delays, robots.txt, 304, 404, breaker, observations) is common.
    """

    name: ClassVar[str]
    uses_network: ClassVar[bool] = True
    hosts: ClassVar[frozenset[str]]
    accept_language: ClassVar[str | None] = None

    @abstractmethod
    def parse(self, url: str, body: bytes) -> tuple[ProductInfo, Reading]:
        """Read one product page. Raise ``Unparsable`` rather than guess."""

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
        spec = self.spec(context.source.key)
        candidates = match_candidates(context.conn, context.source.key)
        return SourceJob(spec, candidates, lambda task: self._execute(context, spec, task))

    def _execute(self, context: SourceContext, spec: SourceSpec, task: Task) -> str | None:
        conn, client = context.conn, context.client
        if task.product_id is None:
            raise ValueError(f"task {task.id} has no product")
        response = client.get(spec, task.url)
        now = client.clock.now()
        if response.status in {404, 410}:
            _check_gone_twice(context, task, response.status)
            return "gone"
        if response.not_modified:
            with db.transaction(conn):
                if copy_last_observation(conn, task.product_id, context.run_id, now):
                    finish_task(conn, task, "not_modified", now)
                    return None
            # A 304 with nothing to copy (the last 200 did not parse): ask again in full.
            client.forget_validators(task.url)
            raise RequestFailed(f"304 without a previous reading for {task.url}")
        try:
            info, reading = self.parse(response.url, response.body)
            if reading.shelf_price <= 0:  # for every adapter (review m3 S2)
                raise Unparsable(f"shelf price {reading.shelf_price} is not positive")
        except Unparsable as error:
            # The validators are not kept: next week asks in full (politeness 10.2).
            client.report_unparsable(spec, task.url, response.body)  # may trip the breaker
            raise RequestFailed(f"unparsable page {task.url}: {error}") from error
        client.report_parsed(spec)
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
        conn.execute(
            """INSERT INTO incidents (at, run_id, source, host, url, kind, status, signature)
               VALUES (?, ?, ?, NULL, ?, 'gone', ?, 'gone two weeks in a row')""",
            (db.format_timestamp(now), context.run_id, task.source, task.url, status),
        )
        log.error("incident source=%s kind=gone url=%s: fix the match", task.source, task.url)
