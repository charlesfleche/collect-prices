"""Load the reference basket CSV (``data/reference/nnfb_2019_basket.csv``) into the database.

The load is an idempotent upsert: a second load of the same file changes nothing. An
item that is no longer in the file becomes inactive; it is not deleted, because matches
and observations refer to it.
"""

import csv
import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from collect_prices import db
from collect_prices.units import (
    NORMALIZATION_UNITS,
    IncompatibleUnitsError,
    UnitParseError,
    convert,
    parse_size,
)

CSV_COLUMNS = (
    "item_id",
    "source_id",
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
# Database columns, in the order of CSV_COLUMNS. The CSV calls the official Health
# Canada name "source_id"; the database calls it "official_name".
DB_COLUMNS = ("official_name", *CSV_COLUMNS[2:])
_OPTIONAL = frozenset({"statcan_product", "statcan_vector_quebec", "statcan_vector_canada"})
_ITEM_ID = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
_VECTOR = re.compile(r"^v\d+$")


class BasketError(ValueError):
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


def load_basket(conn: sqlite3.Connection, path: Path) -> LoadResult:
    """Upsert the items of the CSV in one transaction and deactivate the missing ones."""
    items = read_basket(path)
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
        for item in items:
            previous = existing.pop(item.item_id, None)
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
        to_deactivate = [item_id for item_id, (_, active) in existing.items() if active]
        conn.executemany(
            "UPDATE basket_items SET active = 0, updated_at = ? WHERE item_id = ?",
            [(now, item_id) for item_id in to_deactivate],
        )
    return LoadResult(inserted, updated, unchanged, len(to_deactivate))
