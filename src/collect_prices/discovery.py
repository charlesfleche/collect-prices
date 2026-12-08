"""``match search``: find the products of the basket items with the site's own search
(docs/politeness.md 10.1 and 10.4).

One keyword search per basket item and per banner (product codes are the same in
every store of a banner), done once and stored in ``discovery_searches``. The
searches have their own budget per site group, and they wait while the group made
many requests today: the price run comes first. The collect timer runs them after
the price run, so the phase spreads over days; a person can also run them by hand.

The proposals go to the ``match_candidates`` table, with the product name, size,
price and URL. A person reads them with ``match list --candidates``, next to the
description and reference size of the item, and accepts one with ``match accept``
(review m8 S4).
"""

import csv
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from collect_prices import db
from collect_prices.config import Config, SourceConfig, packaged_file
from collect_prices.http import (
    Blocked,
    BudgetExhausted,
    HostStopped,
    PoliteClient,
    RequestFailed,
    SourceSpec,
)
from collect_prices.http.clock import week_start
from collect_prices.sources.base import Unparsable
from collect_prices.sources.candidates import Candidate

log = logging.getLogger(__name__)


class Searchable(Protocol):
    def spec_for(self, source: SourceConfig) -> SourceSpec: ...

    def search(
        self, client: PoliteClient, source: SourceConfig, spec: SourceSpec, query: str
    ) -> list[Candidate]: ...


@dataclass(slots=True)
class DiscoveryResult:
    searched: int = 0
    failed: int = 0
    left: int = 0
    stopped_by: str | None = None
    # Items answered by a search of the same query this ISO week: no request.
    reused: int = 0
    # Items that --again did not search: their query was searched this ISO week.
    kept: list[str] = field(default_factory=list)


def banner_key(source: SourceConfig) -> str:
    """
    >>> banner_key(SourceConfig("superc_atwater", True, adapter="metro", banner="Super C"))
    'metro-super-c'
    """
    return f"{source.adapter}-{_slug(source.banner)}"


SEARCH_TERMS = packaged_file("search_terms.csv")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def search_terms(source: SourceConfig, path: Path = SEARCH_TERMS) -> dict[str, str]:
    """The query of each item for the banner of the source, from the optional file
    ``data/reference/search_terms.csv`` (item_id, banner or ``*``, query).

    A row of the banner (its name or its adapter, such as ``iga``) comes before a
    ``*`` row; among rows of the same kind, the first one. Only one query per item
    is used: one search per item and banner (politeness 10.4). An item without a
    row is searched by its French name (review m8 Q1).
    """
    if not path.is_file():
        return {}
    names = {_slug(source.banner), _slug(source.adapter)}
    chosen: dict[str, tuple[int, str]] = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            item, banner, query = (
                (row.get(key) or "").strip() for key in ("item_id", "banner", "query")
            )
            if not item or not query:
                continue
            rank = 0 if _slug(banner) in names else 1 if banner == "*" else None
            if rank is not None and (item not in chosen or rank < chosen[item][0]):
                chosen[item] = (rank, query)
    return {item: query for item, (_rank, query) in chosen.items()}


def pending_items(
    conn: sqlite3.Connection, source: SourceConfig, items: set[str] | None = None
) -> list[tuple[str, str]]:
    """(item id, French name) of the active items not yet searched for the banner of
    the source, and without an accepted match at this source."""
    rows = conn.execute(
        """SELECT b.item_id, b.name_fr FROM basket_items b
           WHERE b.active = 1
             AND NOT EXISTS (SELECT 1 FROM discovery_searches d
                             WHERE d.source = ? AND d.item_id = b.item_id)
             AND NOT EXISTS (SELECT 1 FROM item_matches m
                             JOIN products p ON p.id = m.product_id
                             JOIN sources s ON s.id = p.source_id
                             WHERE m.item_id = b.item_id AND s.key = ?
                               AND m.removed_at IS NULL)
           ORDER BY b.item_id""",
        (banner_key(source), source.key),
    ).fetchall()
    return [(row[0], row[1]) for row in rows if items is None or row[0] in items]


def forget(
    conn: sqlite3.Connection, source: SourceConfig, items: set[str], now: datetime
) -> list[str]:
    """Search these items again at the next discovery (a person asked for it), unless
    the same query was searched for the banner in this ISO week (politeness 10.4,
    incident of 2026-12-08). Return the items kept as they are."""
    banner, terms = banner_key(source), search_terms(source)
    names = dict(conn.execute("SELECT item_id, name_fr FROM basket_items"))
    kept = []
    with db.transaction(conn):
        for item in sorted(items):
            query = terms.get(item, names.get(item, ""))
            if _searched_this_week(conn, banner, query, now) is not None:
                kept.append(item)
                continue
            conn.execute(
                "DELETE FROM discovery_searches WHERE source = ? AND item_id = ?", (banner, item)
            )
    return kept


def _searched_this_week(
    conn: sqlite3.Connection, banner: str, query: str, now: datetime
) -> sqlite3.Row | None:
    """The last search of ``query`` for the banner in the ISO week of ``now``."""
    return conn.execute(
        """SELECT item_id, status FROM discovery_searches
           WHERE source = ? AND query = ? AND searched_at >= ?
           ORDER BY searched_at DESC LIMIT 1""",
        (banner, query, db.format_timestamp(week_start(now))),
    ).fetchone()


def _reuse(
    conn: sqlite3.Connection, client: PoliteClient, source: SourceConfig, *,
    item_id: str, query: str, earlier: str,
) -> int:  # fmt: skip
    """Give ``item_id`` the candidates of an earlier search of the same query, with
    their first ``found_at``: the stored result answers a repeat (10.4)."""
    banner = banner_key(source)
    with db.transaction(conn):
        conn.execute(
            "DELETE FROM match_candidates WHERE banner = ? AND item_id = ? AND status = 'open'",
            (banner, item_id),
        )
        count = conn.execute(
            """INSERT INTO match_candidates (source, banner, item_id, query,
                 source_product_id, name, url, brand, size_text, price_text, found_at)
               SELECT source, banner, ?, query, source_product_id, name, url, brand,
                 size_text, price_text, found_at
               FROM match_candidates WHERE banner = ? AND item_id = ? AND query = ?
               ON CONFLICT (banner, item_id, source_product_id) DO NOTHING""",
            (item_id, banner, earlier, query),
        ).rowcount
        conn.execute(
            """INSERT OR REPLACE INTO discovery_searches
               (source, item_id, query, searched_at, status, candidates)
               VALUES (?, ?, ?, ?, 'ok', ?)""",
            (banner, item_id, query, db.format_timestamp(client.clock.now()), count),
        )
    return count


def run_discovery(
    conn: sqlite3.Connection,
    config: Config,
    client: PoliteClient,
    source: SourceConfig,
    adapter: Searchable,
    *,
    items: set[str] | None = None,
) -> DiscoveryResult:
    """Search the pending items of a source within the discovery budget."""
    if client.purpose != "search":
        raise ValueError("discovery needs a client made with purpose='search'")
    spec = adapter.spec_for(source)
    host = sorted(spec.hosts)[0]  # the budget is per site group, the same for each host
    todo = pending_items(conn, source, items)
    terms = search_terms(source)
    result = DiscoveryResult(left=len(todo))
    for item_id, french_name in todo:
        name = terms.get(item_id, french_name)
        earlier = _searched_this_week(conn, banner_key(source), name, client.clock.now())
        if earlier is not None:
            # The same query this ISO week: never a second request (10.4).
            if earlier["status"] == "ok":
                count = _reuse(
                    conn, client, source, item_id=item_id, query=name, earlier=earlier["item_id"]
                )
                result.reused += 1
                result.left -= 1
                log.info("search-reused source=%s item=%s from=%s candidates=%d",
                         source.key, item_id, earlier["item_id"], count)  # fmt: skip
            continue
        if client.search_budget_left(host, config.discovery) <= 0:
            result.stopped_by = "budget"
            break
        try:
            found = adapter.search(client, source, spec, name)
        except (Blocked, HostStopped, BudgetExhausted) as error:
            result.stopped_by = type(error).__name__
            log.warning("search-stopped source=%s reason=%s", source.key, error)
            break
        except (RequestFailed, Unparsable) as error:
            log.warning("search-failed source=%s item=%s %s", source.key, item_id, error)
            _store(conn, client, source, item_id=item_id, query=name, status="failed", found=[])
            result.failed += 1
            continue
        _store(conn, client, source, item_id=item_id, query=name, status="ok", found=found)
        _store_candidates(conn, client, source, item_id=item_id, query=name, found=found)
        result.searched += 1
        result.left -= 1
        log.info("search source=%s item=%s candidates=%d", source.key, item_id, len(found))
    return result


def _store(
    conn: sqlite3.Connection,
    client: PoliteClient,
    source: SourceConfig,
    *,
    item_id: str,
    query: str,
    status: str,
    found: list[Candidate],
) -> None:
    with db.transaction(conn):
        conn.execute(
            """INSERT OR REPLACE INTO discovery_searches
               (source, item_id, query, searched_at, status, candidates)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (banner_key(source), item_id, query, db.format_timestamp(client.clock.now()),
             status, len(found)),
        )  # fmt: skip


def _store_candidates(
    conn: sqlite3.Connection,
    client: PoliteClient,
    source: SourceConfig,
    *,
    item_id: str,
    query: str,
    found: list[Candidate],
) -> None:
    """Replace the open candidates of the item at this banner. A candidate that a
    person already accepted or rejected keeps its decision."""
    banner = banner_key(source)
    stamp = db.format_timestamp(client.clock.now())
    with db.transaction(conn):
        conn.execute(
            "DELETE FROM match_candidates WHERE banner = ? AND item_id = ? AND status = 'open'",
            (banner, item_id),
        )
        conn.executemany(
            """INSERT INTO match_candidates (source, banner, item_id, query,
                 source_product_id, name, url, brand, size_text, price_text, found_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (banner, item_id, source_product_id) DO NOTHING""",
            [
                (source.key, banner, item_id, query, c.source_product_id, c.name, c.url,
                 c.brand, c.size_text, c.price, stamp)
                for c in found
            ],
        )  # fmt: skip
