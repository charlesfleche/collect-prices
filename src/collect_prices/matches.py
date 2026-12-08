"""Accepted matches: which product of a source stands for which basket item.

The matches live in the database (``item_matches``). The CSV files of
``collect_prices/data/matches/<source>.csv`` (or of ``paths.matches_dir``) are a
seed: a source loads its file once, when it was never seeded, and the seed only adds
matches (review m8 S4). After that, the ``match`` commands change the matches, and
``match export`` writes the files again for version control. Columns:

- ``item_id``: the basket item (``basket_items.item_id``).
- ``url``: the product page. Required for a source read over the network.
- ``source_product_id``: optional; by default the adapter derives it from the URL.
- ``product_name``: optional; the page gives the real name at the first read.
- ``confidence``: ``exact`` (the product is the item) or ``approx`` (a close
  substitute: another size or variety).
- ``accepted_by`` and ``accepted_at`` (``YYYY-MM-DD``): who accepted it, and when.
- ``note``: free text.

``sync_matches`` makes the database follow a list of matches: it adds products and
matches, updates them, and, unless it seeds, removes the matches that left the list.
A product is never deleted, since its observations refer to it.
"""

import csv
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from collect_prices import db
from collect_prices.errors import CollectPricesError

COLUMNS = (
    "item_id", "url", "source_product_id", "product_name", "confidence", "accepted_by",
    "accepted_at", "note",
)  # fmt: skip
REQUIRED = ("item_id", "confidence", "accepted_by", "accepted_at")


class MatchError(CollectPricesError):
    """The matches file has a wrong row; nothing was changed."""


def matches_file(matches_dir: Path, source_key: str) -> Path:
    return matches_dir / f"{source_key}.csv"


@dataclass(frozen=True, slots=True)
class Match:
    item_id: str
    url: str | None
    source_product_id: str
    product_name: str
    confidence: str
    accepted_by: str
    accepted_at: str  # database timestamp
    note: str | None


def read_matches(
    path: Path,
    *,
    needs_url: bool,
    is_product_url: Callable[[str], bool],
    product_id_from_url: Callable[[str], str],
) -> list[Match] | None:
    """Read and check the whole file. Raise ``MatchError`` that lists every bad row.

    None when the file does not exist: the matches of the source are then left as they
    are (a manual source gets its matches from ``import-manual``).
    """
    if not path.is_file():
        return None
    errors: list[str] = []
    matches: list[Match] = []
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        missing = set(REQUIRED) - set(reader.fieldnames or ())
        if missing:
            raise MatchError(f"{path}: missing columns: {', '.join(sorted(missing))}")
        unknown = set(reader.fieldnames or ()) - set(COLUMNS)
        if unknown:
            raise MatchError(f"{path}: unknown columns: {', '.join(sorted(unknown))}")
        previous = reader.line_num  # the header
        for row in reader:
            # A quoted field can hold a line break: count lines, not rows (review m3 N1).
            line, previous = previous + 1, reader.line_num
            values = {key: (value or "").strip() for key, value in row.items() if key}
            if not any(values.values()):
                continue
            if values.get("confidence") == "candidate":
                continue  # a proposal of `match search`, not accepted yet
            try:
                matches.append(_match(values, needs_url, is_product_url, product_id_from_url))
            except ValueError as error:
                errors.append(f"line {line}: {error}")
    seen: set[tuple[str, str]] = set()
    for match in matches:
        key = (match.item_id, match.source_product_id)
        if key in seen:
            errors.append(f"{match.item_id} and {match.source_product_id} appear twice")
        seen.add(key)
    if errors:
        raise MatchError(f"{path}:\n  " + "\n  ".join(errors))
    return matches


def _match(
    values: dict[str, str],
    needs_url: bool,
    is_product_url: Callable[[str], bool],
    product_id_from_url: Callable[[str], str],
) -> Match:
    for name in REQUIRED:
        if not values.get(name):
            raise ValueError(f"{name} is empty")
    url = values.get("url") or None
    if url is None and needs_url:
        raise ValueError("url is empty; this source is read from its product pages")
    if url is not None and not is_product_url(url):
        raise ValueError(f"{url} is not a product page of this source")
    product_id = values.get("source_product_id") or (product_id_from_url(url) if url else "")
    if not product_id:
        raise ValueError("source_product_id is empty and there is no url")
    if values["confidence"] not in {"exact", "approx"}:
        raise ValueError(f"confidence must be exact or approx, not {values['confidence']!r}")
    accepted = values["accepted_at"]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", accepted):
        raise ValueError(f"accepted_at must be YYYY-MM-DD, not {accepted!r}")
    try:
        datetime.strptime(accepted, "%Y-%m-%d")  # noqa: DTZ007 - a date, checked only
    except ValueError as error:
        raise ValueError(f"accepted_at {accepted!r} is not a date") from error
    return Match(
        item_id=values["item_id"],
        url=url,
        source_product_id=product_id,
        product_name=values.get("product_name") or "",
        confidence=values["confidence"],
        accepted_by=values["accepted_by"],
        accepted_at=f"{accepted}T00:00:00Z",
        note=values.get("note") or None,
    )


def upsert_match(
    conn: sqlite3.Connection, source_id: int, match: Match, stamp: str, *, keep_existing: bool
) -> tuple[int, bool, bool]:
    """Add one match, or bring an existing one back and update it. Return its id and
    whether it was added or updated. With ``keep_existing``, a known match is left as
    it is (a seed never undoes a decision of a person)."""
    product_id = conn.execute(
        """INSERT INTO products (source_id, source_product_id, name, url,
             first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (source_id, source_product_id) DO UPDATE SET
             url = coalesce(excluded.url, url)
           RETURNING id""",
        (source_id, match.source_product_id,
         match.product_name or match.source_product_id, match.url, stamp, stamp),
    ).fetchone()[0]  # fmt: skip
    values = (match.confidence, match.accepted_by, match.accepted_at, match.note)
    row = conn.execute(
        """SELECT id, confidence, accepted_by, accepted_at, note, removed_at
           FROM item_matches WHERE item_id = ? AND product_id = ?""",
        (match.item_id, product_id),
    ).fetchone()
    if row is None:
        match_id = conn.execute(
            """INSERT INTO item_matches (item_id, product_id, confidence,
                 accepted_by, accepted_at, note, active_from)
               VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id""",
            (match.item_id, product_id, *values, stamp),
        ).fetchone()[0]
        return match_id, True, False
    match_id = row[0]
    if keep_existing:
        return match_id, False, False
    added = updated = False
    if row["removed_at"] is not None:  # accepted again: active again
        conn.execute("UPDATE item_matches SET removed_at = NULL WHERE id = ?", (match_id,))
        added = True
    if tuple(row[1:5]) != values:
        conn.execute(
            """UPDATE item_matches SET confidence = ?, accepted_by = ?,
                 accepted_at = ?, note = ? WHERE id = ?""",
            (*values, match_id),
        )
        updated = True
    return match_id, added, updated


@dataclass(frozen=True, slots=True)
class SyncResult:
    added: int
    updated: int
    removed: int


def sync_matches(
    conn: sqlite3.Connection,
    source_id: int,
    matches: list[Match],
    now: datetime,
    *,
    seed: bool = False,
) -> SyncResult:
    """Make products and item_matches of one source follow the list, in one transaction."""
    with db.transaction(conn):
        return sync_matches_in_transaction(conn, source_id, matches, now, seed=seed)


def sync_matches_in_transaction(
    conn: sqlite3.Connection,
    source_id: int,
    matches: list[Match],
    now: datetime,
    *,
    seed: bool = False,
) -> SyncResult:
    """``sync_matches`` inside the caller's transaction (the rolled-back dry run).

    With ``seed``, only new matches are added: a match that a person removed or
    changed with the ``match`` commands keeps its state."""
    stamp = db.format_timestamp(now)
    added = updated = 0
    known_items = {row[0] for row in conn.execute("SELECT item_id FROM basket_items")}
    unknown = sorted({match.item_id for match in matches} - known_items)
    if unknown:
        raise MatchError(
            f"unknown basket items: {', '.join(unknown)} (run `collect-prices load-basket`)"
        )
    keep: set[int] = set()
    for match in matches:
        match_id, was_added, was_updated = upsert_match(
            conn, source_id, match, stamp, keep_existing=seed
        )
        added += was_added
        updated += was_updated
        keep.add(match_id)
    if seed:
        return SyncResult(added, 0, 0)
    stale = [
        row[0]
        for row in conn.execute(
            """SELECT m.id FROM item_matches m JOIN products p ON p.id = m.product_id
               WHERE p.source_id = ? AND m.removed_at IS NULL""",
            (source_id,),
        )
        if row[0] not in keep
    ]
    # Never deleted: the readings taken while it was active keep their item.
    conn.executemany(
        "UPDATE item_matches SET removed_at = ? WHERE id = ?", [(stamp, i) for i in stale]
    )
    return SyncResult(added, updated, len(stale))
