"""A synthetic database for ``collect-prices demo-report``: invented stores and prices.

It lets the owner see the report before any real data exists. Everything is fixed by
a seed and a date, so the demo report is the same at each run (the committed copy in
docs/demo-report/ and its test rely on it). The store names say "demo": the pages
also carry a banner, so nobody can take these prices for real ones.
"""

import csv
import random
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from collect_prices import db, runs, statcan
from collect_prices.basket import load_baskets
from collect_prices.config import (
    DEFAULT_BASKET_CSV,
    DEFAULT_EXTRA_BASKET_CSV,
    SourceConfig,
    packaged_file,
)
from collect_prices.sources import records
from collect_prices.units import parse_size

DEMO_NOW = datetime(2026, 12, 6, 20, 0, tzinfo=UTC)
WEEKS = 12
STORES = (
    # key, name, price level, share of the basket the store carries, weeks read
    # (None: every week; Store E is a store that a person visited once, long ago)
    ("demo_a", "Store A (demo)", Decimal("0.96"), 0.98, None),
    ("demo_b", "Store B (demo)", Decimal("1.00"), 0.9, None),
    ("demo_c", "Store C (demo)", Decimal("1.07"), 0.95, None),
    ("demo_d", "Store D (demo)", Decimal("1.02"), 0.55, None),
    ("demo_e", "Store E (demo)", Decimal("0.90"), 0.4, (3,)),
)
CENT = Decimal("0.01")


def _statcan_prices() -> dict[str, Decimal]:
    path = packaged_file("statcan_18100245_products.csv")
    with path.open(encoding="utf-8", newline="") as file:
        return {
            row["product_name"].strip(): Decimal(row["latest_price_quebec_cad"])
            for row in csv.DictReader(file)
            if row["latest_price_quebec_cad"]
        }


def demo_database(seed: int = 6) -> sqlite3.Connection:
    """An in-memory database with 12 weeks of invented prices at 4 invented stores."""
    rng = random.Random(seed)
    conn = db.open_database(":memory:")
    load_baskets(conn, {"nnfb": DEFAULT_BASKET_CSV, "extra": DEFAULT_EXTRA_BASKET_CSV})
    items = conn.execute(
        """SELECT item_id, name_fr, reference_quantity, reference_unit, size_basis,
             statcan_product FROM basket_items WHERE active = 1 ORDER BY item_id"""
    ).fetchall()
    statcan_prices = _statcan_prices()
    base: dict[str, Decimal] = {}
    for item in items:
        known = statcan_prices.get(item["statcan_product"] or "")
        if known is not None and item["size_basis"] == "statcan":
            base[item["item_id"]] = known
        else:
            base[item["item_id"]] = Decimal(rng.randint(200, 1200)) / 100
    today = DEMO_NOW.date()
    first_week = today - timedelta(days=today.weekday(), weeks=WEEKS - 1)  # a Monday
    run_id = runs.start_run(conn, "collect", DEMO_NOW - timedelta(hours=2))
    count = 0
    with db.transaction(conn):
        for position, (key, name, level, share, visits) in enumerate(STORES):
            source_id = records.ensure_source(
                conn, SourceConfig(key, True, adapter="manual", banner=name, store_name=name)
            )
            for item in items:
                if rng.random() > share:
                    continue  # the store does not carry this item
                size_text = f"{item['reference_quantity']} {item['reference_unit']}"
                size = parse_size(size_text)
                info = records.ProductInfo(
                    f"{item['item_id']}:1",
                    f"{item['name_fr']} {size_text}",
                    size_text=size_text,
                    size=size,
                )
                product_id = records.upsert_product(conn, source_id, info, DEMO_NOW)
                confidence = "approx" if rng.random() < 0.08 else "exact"
                conn.execute(
                    """INSERT INTO item_matches (item_id, product_id, confidence, accepted_by,
                         accepted_at) VALUES (?, ?, ?, 'demo', ?)""",
                    (item["item_id"], product_id, confidence, db.format_timestamp(DEMO_NOW)),
                )
                trend = Decimal(rng.randint(-4, 8)) / 1000  # per week
                price = base[item["item_id"]] * level
                for week in visits or range(WEEKS):
                    if rng.random() < 0.06 and visits is None:
                        continue  # not read that week
                    day = first_week + timedelta(weeks=week, days=position % 4)
                    moment = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=16)
                    noise = Decimal(rng.randint(-15, 15)) / 1000
                    regular = (price * (1 + trend * week + noise)).quantize(CENT, ROUND_HALF_UP)
                    on_sale = rng.random() < 0.1
                    shelf = (regular * Decimal("0.8")).quantize(CENT) if on_sale else regular
                    records.record_observation(
                        conn,
                        run_id=run_id,
                        product_id=product_id,
                        observed_at=moment,
                        reading=records.Reading(
                            shelf, regular_price=regular if on_sale else None, on_sale=on_sale
                        ),
                        size_text=size_text,
                        size=size,
                    )
                    count += 1
        rows = []
        for item in items:
            if not item["statcan_product"]:
                continue
            for back in range(5, 0, -1):
                month = _month(DEMO_NOW.date(), back + 1)
                drift = Decimal(1) + Decimal(rng.randint(-20, 20)) / 1000
                rows.append(
                    statcan.BenchmarkRow(
                        item["statcan_product"],
                        "Quebec",
                        month,
                        (base[item["item_id"]] * drift).quantize(CENT),
                        "v0",
                    )
                )
        statcan.import_rows(conn, rows, DEMO_NOW)
        conn.execute(
            """INSERT INTO incidents (at, run_id, source, url, kind, status, signature)
               VALUES (?, ?, 'demo_b', 'https://store-b.invalid/fr/lait-2-4-l.html', 'gone',
                 404, 'gone two weeks in a row')""",
            (db.format_timestamp(DEMO_NOW - timedelta(days=1)), run_id),
        )
    runs.finish_run(conn, run_id, DEMO_NOW - timedelta(hours=1), status="ok", observations=count)
    return conn


def _month(day: date, back: int) -> str:
    """The month ``back`` months before the month of ``day``, as YYYY-MM."""
    index = day.year * 12 + day.month - 1 - back
    return f"{index // 12:04d}-{index % 12 + 1:02d}"
