"""Load the reference basket CSV files (``collect_prices/data/reference/``).

Two files, one per basket, with the same header:

- ``nnfb``: ``nnfb_2019_basket.csv``, the Montreal Nutritious Food Basket, kept as
  published. It is the main comparison.
- ``extra``: ``extra_basket.csv``, the items the owner added (2 L milk, cheese ...).
  The extended basket is both files.

Each item has the ``basket`` of its file. The load is an idempotent upsert: a second
load of the same files changes nothing. An item of a loaded basket that is in none of
the loaded files becomes inactive; it is not deleted, because matches and
observations refer to it. An item id is in one file only.
"""

import csv
import logging
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from collect_prices import db
from collect_prices.errors import CollectPricesError
from collect_prices.units import (
    NORMALIZATION_UNITS,
    IncompatibleUnitsError,
    UnitParseError,
    convert,
    parse_size,
)

CSV_COLUMNS = (
    "item_id",
    "official_name",
    "name_en",
    "name_fr",
    "category",
    "reference_quantity",
    "reference_unit",
    "normalization_unit",
    "size_basis",
    "statcan_product",
    "statcan_match",
    "statcan_vector_quebec",
    "statcan_vector_canada",
    "notes",
)
# Database columns besides item_id: the same names as the CSV, and the basket.
DB_COLUMNS = (*CSV_COLUMNS[1:], "basket")
BASKETS = ("nnfb", "extra")
_OPTIONAL = frozenset({"statcan_product", "statcan_vector_quebec", "statcan_vector_canada"})
_ITEM_ID = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
_VECTOR = re.compile(r"^v\d+$")


log = logging.getLogger(__name__)


class BasketError(CollectPricesError, ValueError):
    """The basket CSV has a wrong header or a wrong value."""


@dataclass(frozen=True, slots=True)
class BasketItem:
    item_id: str
    values: tuple[str | None, ...]  # in the order of DB_COLUMNS


@dataclass(frozen=True, slots=True)
class LoadResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    deactivated: int = 0


def read_basket(path: Path) -> list[BasketItem]:
    """Read and check the basket CSV. Errors name the line and the column."""
    with path.open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        if tuple(reader.fieldnames or ()) != CSV_COLUMNS:
            raise BasketError(f"{path}: header must be {','.join(CSV_COLUMNS)}")
        items: list[BasketItem] = []
        seen: set[str] = set()
        for row in reader:
            where = f"{path}:{reader.line_num}"
            if None in row:
                raise BasketError(f"{where}: too many fields")
            item = _check_row(row, where)
            if item.item_id in seen:
                raise BasketError(f"{where}: duplicate item_id {item.item_id!r}")
            seen.add(item.item_id)
            items.append(item)
    if not items:
        raise BasketError(f"{path}: no items")
    return items


def _check_row(row: dict[str, str], where: str) -> BasketItem:
    values = {key: (value or "").strip() for key, value in row.items()}
    for column in CSV_COLUMNS:
        if column not in _OPTIONAL and column != "notes" and not values[column]:
            raise BasketError(f"{where}: {column} is empty")
    if not _ITEM_ID.match(values["item_id"]):
        raise BasketError(f"{where}: item_id must be lower_snake_case: {values['item_id']!r}")
    if values["normalization_unit"] not in NORMALIZATION_UNITS:
        raise BasketError(
            f"{where}: normalization_unit must be one of {', '.join(NORMALIZATION_UNITS)}"
        )
    try:
        quantity = Decimal(values["reference_quantity"])
    except InvalidOperation:
        quantity = Decimal(0)
    if not quantity.is_finite() or quantity <= 0:
        raise BasketError(f"{where}: reference_quantity must be a positive number")
    size = f"{values['reference_quantity']} {values['reference_unit']}"
    try:
        convert(parse_size(size), values["normalization_unit"])
    except (UnitParseError, IncompatibleUnitsError) as error:
        raise BasketError(f"{where}: reference size {size!r}: {error}") from error
    if values["size_basis"] not in {"statcan", "proposed"}:
        raise BasketError(f"{where}: size_basis must be statcan or proposed")
    if values["statcan_match"] not in {"exact", "approx", "none"}:
        raise BasketError(f"{where}: statcan_match must be exact, approx or none")
    if (values["statcan_match"] == "none") != (not values["statcan_product"]):
        raise BasketError(f"{where}: statcan_product must be empty exactly when match is none")
    for column in ("statcan_vector_quebec", "statcan_vector_canada"):
        if values[column] and not _VECTOR.match(values[column]):
            raise BasketError(f"{where}: {column} must look like v1234: {values[column]!r}")
    ordered = tuple(
        None if column in _OPTIONAL and not values[column] else values[column]
        for column in CSV_COLUMNS[1:]
    )
    return BasketItem(item_id=values["item_id"], values=ordered)


def load_basket(
    conn: sqlite3.Connection, path: Path, *, basket: str = "nnfb", force: bool = False
) -> LoadResult:
    """Load one basket file; the items of the other basket stay as they are."""
    return load_baskets(conn, {basket: path}, force=force)


def load_baskets(
    conn: sqlite3.Connection, files: Mapping[str, Path], *, force: bool = False
) -> LoadResult:
    """Upsert the items of the files in one transaction and deactivate the missing ones.

    ``files`` maps a basket (``BASKETS``) to its CSV. Only the items of these baskets
    can be deactivated. A load that would deactivate more than a quarter of their
    active items is probably the wrong file: it is refused unless ``force`` is set.
    """
    items: list[BasketItem] = []
    origin: dict[str, Path] = {}
    for basket, path in files.items():
        if basket not in BASKETS:
            raise BasketError(f"unknown basket {basket!r}: one of {', '.join(BASKETS)}")
        for item in read_basket(path):
            if item.item_id in origin:
                raise BasketError(
                    f"{path}: item_id {item.item_id!r} is also in {origin[item.item_id]}"
                )
            origin[item.item_id] = path
            items.append(BasketItem(item.item_id, (*item.values, basket)))
    names = ", ".join(str(path) for path in files.values())
    columns = DB_COLUMNS
    now = db.utc_now()
    inserted = updated = unchanged = 0
    with db.transaction(conn):
        existing = {
            row["item_id"]: (tuple(row[column] for column in columns), row["active"])
            for row in conn.execute(
                f"SELECT item_id, active, {', '.join(columns)} FROM basket_items"  # noqa: S608
            )
        }
        loaded = set(files)
        for item in items:
            previous = existing.get(item.item_id)
            if previous is not None and previous[0][-1] not in loaded:
                raise BasketError(
                    f"{origin[item.item_id]}: item_id {item.item_id!r} belongs to the"
                    f" {previous[0][-1]} basket; load both files to move it"
                )
        mine = {key: value for key, value in existing.items() if value[0][-1] in loaded}
        active_count = sum(active for _, active in mine.values())
        for item in items:
            previous = mine.pop(item.item_id, None)
            if previous is None:
                conn.execute(
                    f"INSERT INTO basket_items (item_id, {', '.join(columns)}, created_at,"  # noqa: S608
                    f" updated_at) VALUES ({', '.join('?' * (len(columns) + 3))})",
                    (item.item_id, *item.values, now, now),
                )
                inserted += 1
            elif previous == (item.values, 1):
                unchanged += 1
            else:
                assignments = ", ".join(f"{column} = ?" for column in columns)
                conn.execute(
                    f"UPDATE basket_items SET {assignments}, active = 1, updated_at = ?"  # noqa: S608
                    " WHERE item_id = ?",
                    (*item.values, now, item.item_id),
                )
                updated += 1
        to_deactivate = sorted(item_id for item_id, (_, active) in mine.items() if active)
        if to_deactivate and len(to_deactivate) * 4 > active_count and not force:
            raise BasketError(
                f"{names} would deactivate {len(to_deactivate)} of {active_count} active"
                " items; is it the right file? Use --force to load it anyway"
            )
        if to_deactivate:
            log.warning(
                "%s: deactivating %d item(s) missing from the file: %s",
                names,
                len(to_deactivate),
                ", ".join(to_deactivate),
            )
        conn.executemany(
            "UPDATE basket_items SET active = 0, updated_at = ? WHERE item_id = ?",
            [(now, item_id) for item_id in to_deactivate],
        )
    return LoadResult(inserted, updated, unchanged, len(to_deactivate))
