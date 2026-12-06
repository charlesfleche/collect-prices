"""The benchmark: Statistics Canada table 18-10-0245-01, monthly average retail prices.

The full table is a zip (``18100245-eng.zip``, about 1.7 MB) with ``18100245.csv``.
Its columns: REF_DATE, GEO, DGUID, Products, UOM, UOM_ID, SCALAR_FACTOR, SCALAR_ID,
VECTOR, COORDINATE, VALUE, STATUS, SYMBOL, TERMINATED, DECIMALS. Product names can
end with spaces, and a month without data has an empty VALUE (STATUS ".." or "x").

Only the Quebec and Canada series of the products in
``data/reference/statcan_18100245_products.csv`` are kept, found by their vector id.
The stored product name is the name of that reference file, so it matches
``basket_items.statcan_product``.

The weekly download is the job of the ``statcan`` adapter (``sources/statcan.py``);
``import-statcan --file`` reads a local zip or CSV.
"""

import csv
import io
import logging
import sqlite3
import zipfile
from collections.abc import Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import IO

from collect_prices import db
from collect_prices.config import packaged_file
from collect_prices.errors import CollectPricesError
from collect_prices.money import to_cents

log = logging.getLogger(__name__)

TABLE_URL = "https://www150.statcan.gc.ca/n1/tbl/csv/18100245-eng.zip"
CSV_MEMBER = "18100245.csv"
COLUMNS = (
    "REF_DATE", "GEO", "DGUID", "Products", "UOM", "UOM_ID", "SCALAR_FACTOR", "SCALAR_ID",
    "VECTOR", "COORDINATE", "VALUE", "STATUS", "SYMBOL", "TERMINATED", "DECIMALS",
)  # fmt: skip
USED_COLUMNS = ("REF_DATE", "GEO", "Products", "UOM", "SCALAR_FACTOR", "VECTOR", "VALUE")
# The uncompressed CSV is a few tens of MB; refuse a zip bomb.
MAX_CSV_BYTES = 512 * 1024 * 1024


class StatcanError(CollectPricesError):
    """The file is not the table 18-10-0245-01 as expected."""


@dataclass(frozen=True, slots=True)
class Series:
    product: str
    geography: str


@dataclass(frozen=True, slots=True)
class BenchmarkRow:
    product: str
    geography: str
    ref_month: str
    price: Decimal
    vector: str
    status: str | None = None  # StatCan STATUS, "E": use with caution


@dataclass(frozen=True, slots=True)
class ImportCounts:
    inserted: int
    updated: int
    unchanged: int
    skipped_empty: int


def reference_series(path: Path | None = None) -> dict[str, Series]:
    """Vector id -> product and geography, from the reference product list."""
    path = path or packaged_file("statcan_18100245_products.csv")
    series: dict[str, Series] = {}
    with path.open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            name = row["product_name"].strip()
            series[row["vector_quebec"].strip()] = Series(name, "Quebec")
            series[row["vector_canada"].strip()] = Series(name, "Canada")
    return series


@contextmanager
def open_table(source: Path | bytes) -> Generator[IO[str]]:
    """The CSV text of a zip (path or bytes) or of a plain CSV path; closes both."""
    data: Path | io.BytesIO = io.BytesIO(source) if isinstance(source, bytes) else source
    if isinstance(source, bytes) or zipfile.is_zipfile(source):
        try:
            archive = zipfile.ZipFile(data)
        except zipfile.BadZipFile as error:
            raise StatcanError(f"not the zip of table 18-10-0245-01: {error}") from error
        with archive:
            try:
                info = archive.getinfo(CSV_MEMBER)
            except KeyError as error:
                raise StatcanError(f"not the zip of table 18-10-0245-01: {error}") from error
            if info.file_size > MAX_CSV_BYTES:
                raise StatcanError(f"{CSV_MEMBER} is {info.file_size} bytes, more than expected")
            with io.TextIOWrapper(archive.open(info), encoding="utf-8-sig", newline="") as text:
                yield text
        return
    assert isinstance(source, Path)
    with source.open(encoding="utf-8-sig", newline="") as text:
        yield text


def read_rows(
    lines: Iterable[str], series: dict[str, Series], counts: dict[str, int] | None = None
) -> Iterator[BenchmarkRow]:
    """The rows of the wanted series. Never guess: a strange row is an error."""
    counts = {} if counts is None else counts
    reader = csv.DictReader(lines)
    missing = [name for name in USED_COLUMNS if name not in (reader.fieldnames or ())]
    if missing:
        raise StatcanError(f"missing columns: {', '.join(missing)}")
    for line, row in enumerate(reader, start=2):
        vector = (row["VECTOR"] or "").strip()
        wanted = series.get(vector)
        if wanted is None:
            continue
        geography = (row["GEO"] or "").strip()
        if geography != wanted.geography:
            raise StatcanError(f"line {line}: {vector} is {geography!r}, not {wanted.geography}")
        if (row["SCALAR_FACTOR"] or "").strip().lower() != "units" or (
            row["UOM"] or ""
        ).strip().lower() != "dollars":
            raise StatcanError(f"line {line}: {vector} is not in dollars (units)")
        month = (row["REF_DATE"] or "").strip()
        if len(month) != 7 or month[4] != "-" or not (month[:4] + month[5:]).isdigit():
            raise StatcanError(f"line {line}: REF_DATE {month!r} is not YYYY-MM")
        value = (row["VALUE"] or "").strip()
        if not value:
            counts["empty"] = counts.get("empty", 0) + 1  # no data for that month
            continue
        try:
            price = Decimal(value)
        except InvalidOperation as error:
            raise StatcanError(f"line {line}: VALUE {value!r} is not a number") from error
        if not price.is_finite() or price < 0:
            raise StatcanError(f"line {line}: VALUE {value!r} is not a price")
        status = (row.get("STATUS") or "").strip() or None
        yield BenchmarkRow(wanted.product, geography, month, price, vector, status)


def import_rows(
    conn: sqlite3.Connection, rows: Iterable[BenchmarkRow], now: datetime, skipped: int = 0
) -> ImportCounts:
    """Upsert the rows. Call inside a transaction."""
    stamp = db.format_timestamp(now)
    inserted = updated = unchanged = 0
    for row in rows:
        cents = to_cents(row.price)
        old = conn.execute(
            """SELECT price_cents, vector, status FROM benchmark_prices
               WHERE statcan_product = ? AND geography = ? AND ref_month = ?""",
            (row.product, row.geography, row.ref_month),
        ).fetchone()
        if old is None:
            conn.execute(
                """INSERT INTO benchmark_prices (statcan_product, geography, ref_month,
                     price_cents, vector, imported_at, status) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (row.product, row.geography, row.ref_month, cents, row.vector, stamp, row.status),
            )
            inserted += 1
        elif tuple(old) != (cents, row.vector, row.status):
            # StatCan revises recent months.
            conn.execute(
                """UPDATE benchmark_prices SET price_cents = ?, vector = ?, imported_at = ?,
                     status = ?
                   WHERE statcan_product = ? AND geography = ? AND ref_month = ?""",
                (cents, row.vector, stamp, row.status, row.product, row.geography, row.ref_month),
            )
            updated += 1
        else:
            unchanged += 1
    return ImportCounts(inserted, updated, unchanged, skipped)


def import_table(conn: sqlite3.Connection, source: Path | bytes, now: datetime) -> ImportCounts:
    """Read the whole table first, then store it in one transaction."""
    counts: dict[str, int] = {}
    with open_table(source) as text:
        try:
            rows = list(read_rows(text, reference_series(), counts))
        except (csv.Error, UnicodeDecodeError, zipfile.BadZipFile) as error:
            raise StatcanError(f"cannot read the table: {error}") from error
    if not rows:
        raise StatcanError("the table has none of the reference series")
    with db.transaction(conn):
        result = import_rows(conn, rows, now, counts.get("empty", 0))
    log.info(
        "statcan inserted=%d updated=%d unchanged=%d empty=%d",
        result.inserted,
        result.updated,
        result.unchanged,
        result.skipped_empty,
    )
    return result
