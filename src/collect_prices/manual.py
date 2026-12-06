"""Shelf prices that a person reads in a store: the CSV of ``import-manual``.

``manual-template --source X`` writes the file to fill: one row per active basket
item. The person fills the rows of the items they found and leaves the others empty.

Columns (the order does not matter; ``item_name`` only helps the person):

- ``source``: the store, a ``[sources.<key>]`` with ``adapter = "manual"``.
- ``date``: the visit, ``YYYY-MM-DD`` or ``YYYY-MM-DD HH:MM``, Montreal time.
- ``item_id``: the basket item.
- ``product``: the product as the label says ("Lait 2 % Natrel 4 L").
- ``price``: the shelf price, "2,99 $", "2.99" or "$2.99".
- ``size``: the package size ("4 L", "12 x 355 ml"). Empty: read from ``product``,
  else no size (and no normalized price).
- ``regular_price``: the price before a sale, if the label shows one.
- ``sale``: oui/yes if the price is a sale price.
- ``multibuy``: a multi-buy offer ("2/5,00 $", "2 pour 5 $"), kept beside the price.
- ``note``: free text.

French spreadsheets are welcome: a semicolon separator, a comma as decimal mark, a
UTF-8 BOM. The whole file is checked first: one bad row and nothing is imported.

A price per pound: write the price in ``price`` and ``lb`` in ``size``
("0,79 $" and "lb" for bananas at 0,79 $/lb). The same works with ``kg`` and ``100 g``.

The readings of one item at one visit (store, item, date and time) form a group.
Importing a file again adds nothing. If a group of the file differs from the
group already recorded (another price, another product), the import refuses the
file and names the lines. ``--replace`` replaces those groups with the file.
"""

import csv
import io
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import TextIO

from collect_prices import db, runs
from collect_prices.config import Config, SourceConfig
from collect_prices.errors import CollectPricesError
from collect_prices.http.clock import MONTREAL, local
from collect_prices.money import (
    Multibuy,
    PriceParseError,
    from_cents,
    parse_multibuy,
    parse_price,
    to_cents,
)
from collect_prices.sources import records
from collect_prices.textnorm import normalize_text
from collect_prices.units import Quantity, UnitParseError, find_size, parse_size

COLUMNS = (
    "source", "date", "item_id", "item_name", "product", "price", "size", "regular_price",
    "sale", "multibuy", "note",
)  # fmt: skip
REQUIRED = ("source", "date", "item_id", "price")
_YES = frozenset({"oui", "o", "yes", "y", "1", "x", "vrai", "true"})
_NO = frozenset({"", "non", "n", "no", "0", "faux", "false"})
# A visit without a time is recorded at noon, Montreal time.
DEFAULT_VISIT_TIME = time(12, 0)


TOO_MANY_FIELDS = (
    'too many fields: put a price with a comma in quotes ("6,49 $"), or use ; as the separator'
)


class ManualImportError(CollectPricesError):
    """The manual CSV has wrong rows; nothing was imported."""


@dataclass(frozen=True, slots=True)
class Entry:
    line: int
    source: str
    observed_at: datetime
    item_id: str
    product: str
    product_id: str
    size_text: str | None
    size: Quantity | None
    reading: records.Reading


@dataclass(frozen=True, slots=True)
class ImportResult:
    run_id: int
    imported: int
    already_known: int
    skipped_empty: int
    replaced: int = 0


def manual_sources(config: Config) -> dict[str, SourceConfig]:
    return {key: s for key, s in config.sources.items() if s.adapter == "manual"}


def _open_csv(text: str) -> csv.DictReader:
    first = text.split("\n", 1)[0]
    delimiter = ";" if first.count(";") > first.count(",") else ","
    return csv.DictReader(io.StringIO(text), delimiter=delimiter)


def read_entries(
    text: str, sources: Mapping[str, SourceConfig], items: Mapping[str, str], now: datetime
) -> tuple[list[Entry], int]:
    """Check every row. Return the entries and the number of rows without a price.

    ``items`` maps the active basket items to their French name.
    """
    reader = _open_csv(text)
    fields = set(reader.fieldnames or ())
    missing = set(REQUIRED) - fields
    if missing:
        raise ManualImportError(f"missing columns: {', '.join(sorted(missing))}")
    unknown = fields - set(COLUMNS)
    if unknown:
        raise ManualImportError(f"unknown columns: {', '.join(sorted(unknown))}")
    entries: list[Entry] = []
    errors: list[str] = []
    empty = 0
    previous = reader.line_num  # the header
    for row in reader:
        # A quoted field can hold a line break: count lines, not rows (review m3 N1).
        line, previous = previous + 1, reader.line_num
        extra = row.get(None) or []  # type: ignore[call-overload]
        if any(value.strip() for value in extra):
            errors.append(f"line {line}: {TOO_MANY_FIELDS}")
            continue
        values = {key: (value or "").strip() for key, value in row.items() if key}
        if not values.get("price"):
            empty += 1  # an item of the template that the person did not find
            continue
        try:
            entries.append(_entry(line, values, sources, items, now))
        except (ValueError, PriceParseError, UnitParseError) as error:
            # Empty extra fields are harmless, unless the row is wrong (review m3 N2).
            hint = f" ({TOO_MANY_FIELDS})" if extra else ""
            errors.append(f"line {line}: {error}{hint}")
    if errors:
        raise ManualImportError("nothing imported:\n  " + "\n  ".join(errors))
    return entries, empty


def _entry(
    line: int,
    values: dict[str, str],
    sources: Mapping[str, SourceConfig],
    items: Mapping[str, str],
    now: datetime,
) -> Entry:
    for name in REQUIRED:
        if not values.get(name):
            raise ValueError(f"{name} is empty")
    source = values["source"]
    if source not in sources:
        known = ", ".join(sorted(sources)) or "none"
        raise ValueError(f"source {source!r} is not a manual source (configured: {known})")
    item_id = values["item_id"]
    if item_id not in items:
        raise ValueError(f"item_id {item_id!r} is not an active basket item")
    observed_at = _visit_time(values["date"])
    if observed_at > now:
        raise ValueError(f"date {values['date']!r} is in the future")
    price = parse_price(values["price"])
    if price <= 0:
        raise ValueError("price must be more than 0")
    regular = parse_price(values["regular_price"]) if values.get("regular_price") else None
    sale_text = values.get("sale", "").lower()
    if sale_text not in _YES | _NO:
        raise ValueError(f"sale must be oui or non, not {values['sale']!r}")
    on_sale = sale_text in _YES or (regular is not None and regular > price)
    if regular is not None and regular <= price:
        raise ValueError(f"regular_price {regular} is not more than the price {price}")
    multibuy: Multibuy | None = None
    if values.get("multibuy"):
        multibuy = parse_multibuy(values["multibuy"])
    product = values.get("product", "")
    size_text: str | None = values.get("size") or None
    size = parse_size(size_text) if size_text else None
    if size is None and product and (found := find_size(product)) is not None:
        size_text, size = found
    product_id = f"{item_id}:{product_key(product)}" if product else item_id
    reading = records.Reading(
        shelf_price=price,
        shelf_price_text=values["price"],
        regular_price=regular,
        on_sale=on_sale,
        multibuy=multibuy,
        multibuy_text=values.get("multibuy") or None,
        note=values.get("note") or None,
    )
    return Entry(
        line=line,
        source=source,
        observed_at=observed_at,
        item_id=item_id,
        product=product or items[item_id],
        product_id=product_id,
        size_text=size_text,
        size=size,
        reading=reading,
    )


_NUMBER_UNIT = re.compile(r"(\d)\s+(?=(?:kg|g|mg|l|ml|cl|lb|lbs|oz|un|x)\b)")


def product_key(product: str) -> str:
    """The product text as an id: "Natrel 4 L" and "natrel  4L" are one product.

    >>> product_key("Lait 2 % Natrel 4 L")
    'lait 2 % natrel 4l'
    """
    return _NUMBER_UNIT.sub(r"\1", normalize_text(product))


def _visit_time(text: str) -> datetime:
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2}))?", text)
    if match is None:
        raise ValueError(f"date must be YYYY-MM-DD or YYYY-MM-DD HH:MM, not {text!r}")
    try:
        day = datetime.strptime(match[1], "%Y-%m-%d").replace(tzinfo=MONTREAL)
        moment = (
            day.replace(hour=int(match[2]), minute=int(match[3]))
            if match[2]
            else datetime.combine(day.date(), DEFAULT_VISIT_TIME, tzinfo=MONTREAL)
        )
    except ValueError as error:
        raise ValueError(f"date {text!r} does not exist") from error
    return moment


def active_items(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT item_id, name_fr FROM basket_items WHERE active = 1")
    return {row[0]: row[1] for row in rows}


def import_file(
    config: Config, path: Path, now: datetime, *, replace: bool = False
) -> ImportResult:
    """Check the whole file, then record it in one run and one transaction."""
    text = path.read_text(encoding="utf-8-sig")
    sources = manual_sources(config)
    with runs.process_lock(config.state_dir):
        conn = db.open_database(config.database)
        try:
            entries, empty = read_entries(text, sources, active_items(conn), now)
            run_id = runs.start_run(conn, "import-manual", now)
            try:
                with db.transaction(conn):
                    imported, known, replaced = _record(
                        conn, run_id, sources, entries, path.name, replace=replace
                    )
            except BaseException:
                runs.finish_run(conn, run_id, now, status="failed", error_text="import failed")
                raise
            runs.finish_run(conn, run_id, now, status="ok", observations=imported)
            return ImportResult(run_id, imported, known, empty, replaced)
        finally:
            conn.close()


def _record(
    conn: sqlite3.Connection,
    run_id: int,
    sources: Mapping[str, SourceConfig],
    entries: list[Entry],
    file_name: str,
    *,
    replace: bool,
) -> tuple[int, int, int]:
    source_ids = {
        key: records.ensure_source(conn, sources[key]) for key in {e.source for e in entries}
    }
    groups: dict[tuple[str, str, datetime], list[Entry]] = {}
    for entry in entries:
        groups.setdefault((entry.source, entry.item_id, entry.observed_at), []).append(entry)
    to_record: list[Entry] = []
    conflicts: list[str] = []
    known = replaced = 0
    for (source, item_id, moment), group in groups.items():
        stored = _stored_group(conn, source_ids[source], item_id, moment)
        new = sorted(_entry_key(entry) for entry in group)
        if not stored:
            to_record.extend(group)
        elif sorted(stored.values()) == new:
            known += len(group)
        elif replace:
            conn.executemany("DELETE FROM observations WHERE id = ?", [(i,) for i in stored])
            replaced += len(stored)
            to_record.extend(group)
        else:
            lines = ", ".join(str(entry.line) for entry in group)
            was = "; ".join(
                f"{key[0].partition(':')[2] or key[0]} at {from_cents(key[1])} $"
                for key in sorted(stored.values())
            )
            conflicts.append(f"line {lines}: {item_id} at this visit is already recorded"
                             f" as {was}")  # fmt: skip
    if conflicts:
        raise ManualImportError(
            "nothing imported, the file changes readings already recorded"
            " (use --replace to correct them):\n  " + "\n  ".join(conflicts)
        )
    imported = 0
    for entry in to_record:
        info = records.ProductInfo(
            entry.product_id, entry.product, size_text=entry.size_text, size=entry.size
        )
        product_id = records.upsert_product(conn, source_ids[entry.source], info, entry.observed_at)
        conn.execute(
            """INSERT INTO item_matches (item_id, product_id, confidence, accepted_by,
                 accepted_at, note) VALUES (?, ?, 'exact', 'import-manual', ?, ?)
               ON CONFLICT (item_id, product_id) DO UPDATE SET removed_at = NULL""",
            (entry.item_id, product_id, db.format_timestamp(entry.observed_at),
             f"entered in {file_name}"),
        )  # fmt: skip
        observation = records.record_observation(
            conn,
            run_id=run_id,
            product_id=product_id,
            observed_at=entry.observed_at,
            reading=entry.reading,
            size_text=entry.size_text,
            size=entry.size,
        )
        if observation is None:
            raise ManualImportError(f"line {entry.line}: the same product twice at one visit")
        imported += 1
    return imported, known, replaced


def _entry_key(entry: Entry) -> tuple:
    """What a person entered for one reading, in the form it is stored."""
    reading = entry.reading
    regular = None if reading.regular_price is None else to_cents(reading.regular_price)
    return (entry.product_id, to_cents(reading.shelf_price), regular, int(reading.on_sale),
            reading.multibuy_text, *records.size_columns(entry.size), reading.note)  # fmt: skip


def _stored_group(
    conn: sqlite3.Connection, source_id: int, item_id: str, moment: datetime
) -> dict[int, tuple]:
    """The readings already recorded for one item at one visit, by observation id."""
    rows = conn.execute(
        """SELECT o.id, p.source_product_id, o.shelf_price_cents, o.regular_price_cents,
             o.on_sale, o.multibuy_text, o.size_amount, o.size_unit, o.size_pieces, o.note
           FROM observations o JOIN products p ON p.id = o.product_id
           JOIN item_matches m ON m.product_id = p.id AND m.item_id = ?
           WHERE p.source_id = ? AND o.observed_at = ?""",
        (item_id, source_id, db.format_timestamp(moment)),
    ).fetchall()
    return {row[0]: tuple(row[1:]) for row in rows}


def write_template(conn: sqlite3.Connection, source: str, now: datetime, out: TextIO) -> int:
    """Write the CSV to fill for one store: one row per active basket item.

    Semicolons and a BOM, so a French spreadsheet opens it as columns. The date is
    today's; the person changes it if the visit was another day.
    """
    rows = conn.execute(
        """SELECT item_id, name_fr, reference_quantity, reference_unit, normalization_unit
           FROM basket_items
           WHERE active = 1 ORDER BY category, item_id"""
    ).fetchall()
    out.write("﻿")
    writer = csv.writer(out, delimiter=";", lineterminator="\n")
    writer.writerow(COLUMNS)
    today = local(now).date().isoformat()
    for row in rows:
        hint = f"{row['name_fr']} (référence {row['reference_quantity']} {row['reference_unit']})"
        # An item priced per unit is sold by the piece: its size is 1 unit, unless the
        # person changes it for a pack (review m4-m5 S2).
        size = "1 un." if row["normalization_unit"] == "unit" else ""
        writer.writerow([source, today, row["item_id"], hint, "", "", size, "", "", "", ""])
    return len(rows)
