"""The ``match`` commands: list, accept, reject, remove and export (review m8 S4).

The accepted matches live in the database. A person reads the candidates of
``match search`` next to the description and the reference size of each item,
accepts one with ``match accept``, and can export the matches as CSV files for
version control. No command sends a request.
"""

import csv
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from collect_prices import db, sources
from collect_prices.config import Config, SourceConfig
from collect_prices.discovery import banner_key
from collect_prices.errors import UsageError
from collect_prices.matches import COLUMNS, Match, upsert_match
from collect_prices.sources import records


def default_person() -> str:
    """The person who runs the command, also through sudo."""
    return os.environ.get("SUDO_USER") or os.environ.get("USER") or "unknown"


@dataclass(frozen=True, slots=True)
class Accepted:
    source: str
    item_id: str
    source_product_id: str
    added: bool


def _source(config: Config, key: str) -> SourceConfig:
    source = config.sources.get(key)
    if source is None:
        raise UsageError(f"no [sources.{key}] in the configuration")
    return source


def check_item(conn: sqlite3.Connection, item_id: str) -> None:
    """Refuse an unknown basket item."""
    if conn.execute("SELECT 1 FROM basket_items WHERE item_id = ?", (item_id,)).fetchone() is None:
        raise UsageError(f"unknown basket item {item_id} (run `collect-prices load-basket`)")


def accept_candidate(
    conn: sqlite3.Connection,
    config: Config,
    candidate_id: int,
    now: datetime,
    *,
    source_key: str | None = None,
    by: str | None = None,
    confidence: str = "exact",
    url: str | None = None,
) -> Accepted:
    """Accept a candidate of ``match search`` for its source, or for another source
    of the same banner (the product codes are the same in every store of a banner).
    ``url``: the URL that the check at accept time found (smoke test 1, B2)."""
    row, source = candidate_target(conn, config, candidate_id, source_key)
    note = f"match search {row['query']!r}: {row['name']}"
    match = Match(
        item_id=row["item_id"], url=url or row["url"], source_product_id=row["source_product_id"],
        product_name=row["name"], confidence=confidence, accepted_by=by or default_person(),
        accepted_at=db.format_timestamp(now), note=note,
    )  # fmt: skip
    accepted = _accept(conn, source, match, now)
    with db.transaction(conn):
        conn.execute(
            """UPDATE match_candidates SET status = 'accepted', decided_by = ?, decided_at = ?
               WHERE id = ?""",
            (match.accepted_by, db.format_timestamp(now), candidate_id),
        )
    return accepted


def candidate_target(
    conn: sqlite3.Connection, config: Config, candidate_id: int, source_key: str | None
) -> tuple[sqlite3.Row, SourceConfig]:
    """The candidate row and the source that would accept it."""
    row = conn.execute("SELECT * FROM match_candidates WHERE id = ?", (candidate_id,)).fetchone()
    if row is None:
        raise UsageError(f"no candidate {candidate_id}: see `match list --candidates`")
    source = _source(config, source_key or row["source"])
    if banner_key(source) != row["banner"]:
        raise UsageError(f"candidate {candidate_id} is of {row['banner']}, not of {source.key}")
    return row, source


def product_target(
    config: Config, source_key: str, url: str, product_id: str | None
) -> tuple[SourceConfig, str]:
    """The source and the product id of a product page that a person found."""
    source = _source(config, source_key)
    adapter = sources.ADAPTERS.get(source.adapter)
    if adapter is None or not adapter.uses_network:
        raise UsageError(f"{source.key}: a source without network gets its matches from"
                         " import-manual")  # fmt: skip
    if not adapter.is_product_url(url):
        raise UsageError(f"{url} is not a product page of {source.key}")
    found = product_id or adapter.product_id_from_url(url)
    if not found or found == url:
        raise UsageError(f"{source.key}: give the product id with --product-id")
    return source, found


def accept_product(
    conn: sqlite3.Connection,
    config: Config,
    item_id: str,
    source_key: str,
    url: str,
    *,
    now: datetime,
    product_id: str | None = None,
    by: str | None = None,
    confidence: str = "exact",
    product_name: str = "",
) -> Accepted:
    """Accept a product page that a person found. ``product_id`` is required where
    the page URL does not give it (IGA: the article number)."""
    source, found = product_target(config, source_key, url, product_id)
    match = Match(
        item_id=item_id, url=url, source_product_id=found, product_name=product_name,
        confidence=confidence, accepted_by=by or default_person(),
        accepted_at=db.format_timestamp(now), note=None,
    )  # fmt: skip
    return _accept(conn, source, match, now)


def _accept(
    conn: sqlite3.Connection, source: SourceConfig, match: Match, now: datetime
) -> Accepted:
    if match.confidence not in {"exact", "approx"}:
        raise UsageError("confidence must be exact or approx")
    check_item(conn, match.item_id)
    with db.transaction(conn):
        source_id = records.ensure_source(conn, source)
        _id, added, _updated = upsert_match(
            conn, source_id, match, db.format_timestamp(now), keep_existing=False
        )
    return Accepted(source.key, match.item_id, match.source_product_id, added)


def reject(conn: sqlite3.Connection, ids: list[int], now: datetime, by: str | None = None) -> int:
    """Mark open candidates as rejected; return how many changed."""
    with db.transaction(conn):
        cursor = conn.executemany(
            """UPDATE match_candidates SET status = 'rejected', decided_by = ?, decided_at = ?
               WHERE id = ? AND status = 'open'""",
            [(by or default_person(), db.format_timestamp(now), i) for i in ids],
        )
    return cursor.rowcount


def remove(
    conn: sqlite3.Connection, source_key: str, item_id: str, now: datetime,
    product: str | None = None,
) -> int:  # fmt: skip
    """End the active matches of an item at a source (one product, or all). The past
    readings keep their item: the match gets a ``removed_at`` time."""
    query = """SELECT m.id FROM item_matches m JOIN products p ON p.id = m.product_id
               JOIN sources s ON s.id = p.source_id
               WHERE s.key = ? AND m.item_id = ? AND m.removed_at IS NULL"""
    params: list[str] = [source_key, item_id]
    if product is not None:
        query += " AND (p.source_product_id = ? OR p.url = ?)"
        params += [product, product]
    ids = [row[0] for row in conn.execute(query, params)]
    with db.transaction(conn):
        conn.executemany(
            "UPDATE item_matches SET removed_at = ? WHERE id = ?",
            [(db.format_timestamp(now), i) for i in ids],
        )
    return len(ids)


def list_matches(
    conn: sqlite3.Connection, source_key: str | None = None, item_id: str | None = None
) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT s.key AS source, m.item_id, b.name_fr AS item,
             b.reference_quantity || ' ' || b.reference_unit AS reference,
             p.source_product_id, p.name AS product, m.confidence, m.accepted_by,
             substr(m.accepted_at, 1, 10) AS accepted_at, p.url
           FROM item_matches m JOIN products p ON p.id = m.product_id
           JOIN sources s ON s.id = p.source_id JOIN basket_items b ON b.item_id = m.item_id
           WHERE m.removed_at IS NULL AND (? IS NULL OR s.key = ?) AND (? IS NULL OR m.item_id = ?)
           ORDER BY s.key, m.item_id, p.source_product_id""",
        (source_key, source_key, item_id, item_id),
    ).fetchall()


def list_candidates(
    conn: sqlite3.Connection,
    config: Config,
    source_key: str | None = None,
    item_id: str | None = None,
) -> list[sqlite3.Row]:
    """The open candidates, with the item description and its reference size."""
    banner = None if source_key is None else banner_key(_source(config, source_key))
    return conn.execute(
        """SELECT c.id, c.source, c.item_id, b.name_fr AS item,
             b.reference_quantity || ' ' || b.reference_unit AS reference,
             b.notes AS description, c.name AS product, c.brand, c.size_text AS size,
             c.price_text AS price, c.url
           FROM match_candidates c JOIN basket_items b ON b.item_id = c.item_id
           WHERE c.status = 'open' AND (? IS NULL OR c.banner = ?)
             AND (? IS NULL OR c.item_id = ?)
           ORDER BY c.banner, c.item_id, c.id""",
        (banner, banner, item_id, item_id),
    ).fetchall()


def export(conn: sqlite3.Connection, directory: Path) -> list[Path]:
    """Write one matches CSV per source with active matches, in the seed format, for
    version control. A file is replaced. Return the files written."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    rows = conn.execute(
        """SELECT s.key AS source, m.item_id, p.url, p.source_product_id,
             p.name AS product_name, m.confidence, m.accepted_by,
             substr(m.accepted_at, 1, 10) AS accepted_at, m.note
           FROM item_matches m JOIN products p ON p.id = m.product_id
           JOIN sources s ON s.id = p.source_id
           WHERE m.removed_at IS NULL ORDER BY s.key, m.item_id, p.source_product_id"""
    ).fetchall()
    by_source: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        by_source.setdefault(row["source"], []).append(row)
    for key, matches in by_source.items():
        path = directory / f"{key}.csv"
        with path.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=COLUMNS)
            writer.writeheader()
            for row in matches:
                writer.writerow({column: row[column] or "" for column in COLUMNS})
        written.append(path)
    return written
