"""Store rows: sources, products and observations, shared by every adapter."""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from collect_prices import db
from collect_prices.config import SourceConfig
from collect_prices.money import Multibuy, decimal_text, to_cents
from collect_prices.sources.base import Unparsable
from collect_prices.units import IncompatibleUnitsError, Quantity, UnitPrice, price_per


@dataclass(frozen=True, slots=True)
class ProductInfo:
    """A product as the source describes it."""

    source_product_id: str
    name: str
    brand: str | None = None
    url: str | None = None
    size_text: str | None = None
    size: Quantity | None = None


@dataclass(frozen=True, slots=True)
class Reading:
    """One price reading, before it becomes an observation."""

    shelf_price: Decimal
    shelf_price_text: str | None = None
    regular_price: Decimal | None = None
    on_sale: bool = False
    multibuy: Multibuy | None = None
    multibuy_text: str | None = None
    unit_price: UnitPrice | None = None
    unit_price_text: str | None = None
    in_stock: bool | None = None
    note: str | None = None
    # The store that the answer shows, or that the request named (review m8 B1).
    store_id: str | None = None
    # A member or loyalty-card price, never the shelf price (review m8 S2).
    member_price: Decimal | None = None
    # The container deposit, never part of the shelf price (review m8 S3).
    deposit: Decimal | None = None


def check_reading(reading: Reading) -> None:
    """The rules of a reading for every adapter. Raise ``Unparsable`` rather than guess.

    A sale price must be lower than the regular price (review m8 S1).
    """
    if reading.shelf_price <= 0:  # review m3 S2
        raise Unparsable(f"shelf price {reading.shelf_price} is not positive")
    regular = reading.regular_price
    if reading.on_sale and regular is not None and reading.shelf_price >= regular:
        raise Unparsable(
            f"sale price {reading.shelf_price} is not lower than the regular price {regular}"
        )


class StoreChanged(ValueError):
    """The configuration gives another store to a source key that has observations."""


# A shown unit price that differs more than this from the computed one gets a note.
UNIT_PRICE_TOLERANCE = Decimal("0.05")


def unit_price_note(shelf: Decimal, size: Quantity | None, shown: UnitPrice | None) -> str | None:
    """A note when the unit price that the store shows does not agree with the shelf
    price and the size: the size is probably wrong (review m8 S3)."""
    if size is None or shown is None or shown.price <= 0:
        return None
    if size.dimension is not shown.basis.dimension:
        return None
    computed = shelf * shown.basis.amount / size.amount
    if abs(computed - shown.price) / shown.price <= UNIT_PRICE_TOLERANCE:
        return None
    return f"unit price shown {shown.price} $ but {computed:.3f} $ computed: check the size"


def ensure_source(conn: sqlite3.Connection, source: SourceConfig) -> int:
    """Insert or update the ``sources`` row of a configured source; return its id.

    A source key is one store. A new store id for a key with observations would mix
    two stores in one series of prices, so it is refused: give the new store a new
    key (review m8 B1).
    """
    known = conn.execute(
        """SELECT s.website_store_id FROM sources s WHERE s.key = ?
             AND EXISTS (SELECT 1 FROM products p JOIN observations o ON o.product_id = p.id
                         WHERE p.source_id = s.id)""",
        (source.key,),
    ).fetchone()
    if known is not None and known[0] is not None and known[0] != source.store_id:
        raise StoreChanged(
            f"sources.{source.key}: store_id {source.store_id} is not {known[0]}, the store"
            " of its observations. Give the new store a new source key."
        )
    return conn.execute(
        """INSERT INTO sources (key, banner, store_name, address, website_store_id)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (key) DO UPDATE SET banner = excluded.banner,
             store_name = excluded.store_name, address = excluded.address,
             website_store_id = excluded.website_store_id
           RETURNING id""",
        (source.key, source.banner, source.store_name, source.address, source.store_id),
    ).fetchone()[0]


def size_columns(size: Quantity | None) -> tuple[str | None, str | None, int | None]:
    if size is None:
        return None, None, None
    return decimal_text(size.amount), size.base_unit, size.pieces


def upsert_product(
    conn: sqlite3.Connection, source_id: int, info: ProductInfo, now: datetime
) -> int:
    """Insert a product, or update its description; return its id."""
    stamp = db.format_timestamp(now)
    amount, unit, pieces = size_columns(info.size)
    return conn.execute(
        """INSERT INTO products (source_id, source_product_id, name, brand, size_text,
             size_amount, size_unit, size_pieces, url, first_seen_at, last_seen_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (source_id, source_product_id) DO UPDATE SET
             name = excluded.name, brand = coalesce(excluded.brand, brand),
             size_text = excluded.size_text, size_amount = excluded.size_amount,
             size_unit = excluded.size_unit, size_pieces = excluded.size_pieces,
             url = coalesce(excluded.url, url), last_seen_at = excluded.last_seen_at
           RETURNING id""",
        (
            source_id, info.source_product_id, info.name, info.brand, info.size_text,
            amount, unit, pieces, info.url, stamp, stamp,
        ),
    ).fetchone()[0]  # fmt: skip


def update_product(conn: sqlite3.Connection, product_id: int, info: ProductInfo, now: datetime):
    """Refresh the description of a known product from a page that was just read."""
    amount, unit, pieces = size_columns(info.size)
    conn.execute(
        """UPDATE products SET name = ?, brand = coalesce(?, brand), size_text = ?,
             size_amount = ?, size_unit = ?, size_pieces = ?, last_seen_at = ?
           WHERE id = ?""",
        (info.name, info.brand, info.size_text, amount, unit, pieces,
         db.format_timestamp(now), product_id),
    )  # fmt: skip


def normalization_unit(conn: sqlite3.Connection, product_id: int) -> str | None:
    """The normalization unit of the basket item the product is matched to.

    A product matched to several items uses the first item id; reports can compute
    the other prices again from the observation.
    """
    row = conn.execute(
        """SELECT b.normalization_unit FROM item_matches m
           JOIN basket_items b ON b.item_id = m.item_id
           WHERE m.product_id = ? AND m.removed_at IS NULL ORDER BY m.item_id LIMIT 1""",
        (product_id,),
    ).fetchone()
    return None if row is None else row[0]


def normalized_cents(
    price: Decimal, size: Quantity | None, unit: str | None
) -> tuple[int | None, str | None]:
    """The price per normalization unit, in cents, or (None, None) if it cannot be known."""
    if size is None or unit is None:
        return None, None
    try:
        return to_cents(price_per(price, size, unit)), unit
    except IncompatibleUnitsError:
        return None, None


def record_observation(
    conn: sqlite3.Connection,
    *,
    run_id: int,
    product_id: int,
    observed_at: datetime,
    reading: Reading,
    size_text: str | None,
    size: Quantity | None,
) -> int | None:
    """Insert an observation; return its id, or None if this product already has a
    reading at this time (a manual file imported twice)."""
    amount, unit, pieces = size_columns(size)
    normalized, norm_unit = normalized_cents(
        reading.shelf_price, size, normalization_unit(conn, product_id)
    )
    unit_price = reading.unit_price
    row = conn.execute(
        """INSERT INTO observations (run_id, product_id, observed_at, not_modified,
             shelf_price_cents, shelf_price_text, regular_price_cents, on_sale,
             multibuy_count, multibuy_total_cents, multibuy_text,
             unit_price, unit_price_basis, unit_price_text,
             size_text, size_amount, size_unit, size_pieces,
             normalized_price_cents, normalization_unit, in_stock, note, store_id,
             member_price_cents, deposit_cents)
           VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (product_id, observed_at) DO NOTHING
           RETURNING id""",
        (
            run_id, product_id, db.format_timestamp(observed_at),
            to_cents(reading.shelf_price), reading.shelf_price_text,
            None if reading.regular_price is None else to_cents(reading.regular_price),
            int(reading.on_sale),
            None if reading.multibuy is None else reading.multibuy.count,
            None if reading.multibuy is None else to_cents(reading.multibuy.total),
            reading.multibuy_text,
            None if unit_price is None else decimal_text(unit_price.price),
            None if unit_price is None else str(unit_price.basis),
            reading.unit_price_text,
            size_text, amount, unit, pieces,
            normalized, norm_unit,
            None if reading.in_stock is None else int(reading.in_stock),
            reading.note,
            reading.store_id,
            None if reading.member_price is None else to_cents(reading.member_price),
            None if reading.deposit is None else to_cents(reading.deposit),
        ),
    ).fetchone()  # fmt: skip
    return None if row is None else row[0]


def copy_last_observation(
    conn: sqlite3.Connection, product_id: int, run_id: int, observed_at: datetime
) -> bool:
    """After a 304: record the last reading again, flagged not_modified (politeness 10.2)."""
    columns = (
        "shelf_price_cents, shelf_price_text, regular_price_cents, on_sale, multibuy_count,"
        " multibuy_total_cents, multibuy_text, unit_price, unit_price_basis, unit_price_text,"
        " size_text, size_amount, size_unit, size_pieces, normalized_price_cents,"
        " normalization_unit, in_stock, store_id, member_price_cents, deposit_cents"
    )
    cursor = conn.execute(
        f"""INSERT INTO observations (run_id, product_id, observed_at, not_modified, {columns})
            SELECT ?, product_id, ?, 1, {columns} FROM observations
            WHERE product_id = ? ORDER BY observed_at DESC LIMIT 1
            ON CONFLICT (product_id, observed_at) DO NOTHING""",  # noqa: S608
        (run_id, db.format_timestamp(observed_at), product_id),
    )
    return cursor.rowcount == 1
