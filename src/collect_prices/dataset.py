"""The tables that the exports (milestone 5) and the reports (milestone 6) show.

Every table is a ``Table``: a name, column names and rows of plain values (``str``,
``int``, ``bool``, ``Decimal`` dollars, or ``None``). The exporters only format them.

One price per store and basket item (``choose``), decided in milestone 5 and written
in docs/architecture.md, "From observations to prices":

1. Within one ISO week (for the latest prices, the latest week in which the store
   has a reading for the item), take the latest reading of each product matched to
   the item at the store. A product seen weeks ago but not since does not count.
2. Prefer the ``exact`` matches. Use an ``approx`` match (a close substitute) only
   when no exact match has a reading in the period.
3. Among those, take the lowest price per normalization unit (per kg, L, unit or
   dozen). A reading without a size has no such price; it is used only when no
   reading has one, and then it cannot enter a basket cost.
4. The price is the shelf price, a sale included. A multi-buy offer is shown beside
   it but never replaces it.

The basket cost of an item is its price per normalization unit times its reference
quantity (``milk_2pct``: the price per L times 4). A week's comparable basket holds
the items priced at every store that has a reading that week; the full cost of each
store is shown too, with its number of items.
"""

import csv
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from collect_prices import db
from collect_prices.config import packaged_file
from collect_prices.http.clock import iso_week, local
from collect_prices.money import from_cents
from collect_prices.units import (
    Dimension,
    IncompatibleUnitsError,
    Quantity,
    UnitParseError,
    convert,
    parse_size,
    price_per,
)

CENT = Decimal("0.01")
_DIMENSIONS = {"g": Dimension.MASS, "ml": Dimension.VOLUME, "unit": Dimension.COUNT}


@dataclass(frozen=True, slots=True)
class Table:
    name: str
    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]


@dataclass(frozen=True, slots=True)
class Reading:
    """One observation seen through one matched basket item."""

    observation_id: int
    observed_at: str
    week: str
    date: str  # Montreal date
    source: str
    banner: str
    store_name: str
    item_id: str
    item_name: str
    category: str
    confidence: str
    product_id: int
    product: str
    url: str | None
    shelf_price: Decimal
    regular_price: Decimal | None
    on_sale: bool
    multibuy: str | None
    unit_price: str | None  # the store's own unit price, "0.006 $/g"
    size_text: str | None
    normalization_unit: str
    normalized_price: Decimal | None  # exact, per normalization unit
    reference_amount: Decimal  # the reference quantity in the normalization unit
    not_modified: bool

    @property
    def item_cost(self) -> Decimal | None:
        """The cost of the reference quantity at this price."""
        if self.normalized_price is None:
            return None
        return self.normalized_price * self.reference_amount


def money(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(CENT, rounding=ROUND_HALF_UP)


def _normalized(row: sqlite3.Row, shelf: Decimal) -> Decimal | None:
    if row["size_amount"] is None:
        return None
    size = Quantity(Decimal(row["size_amount"]), _DIMENSIONS[row["size_unit"]], row["size_pieces"])
    try:
        return price_per(shelf, size, row["item_unit"])
    except IncompatibleUnitsError:
        return None


def _reference_amount(row: sqlite3.Row) -> Decimal:
    size = parse_size(f"{row['reference_quantity']} {row['reference_unit']}")
    return convert(size, row["item_unit"])


def readings(conn: sqlite3.Connection) -> list[Reading]:
    """Every observation of a product matched to an active basket item."""
    rows = conn.execute(
        """SELECT o.id, o.observed_at, o.shelf_price_cents, o.regular_price_cents, o.on_sale,
             o.multibuy_text, o.unit_price, o.unit_price_basis, o.size_text, o.size_amount,
             o.size_unit, o.size_pieces, o.not_modified,
             p.id AS product_id, p.name AS product, p.url,
             s.key AS source, s.banner, s.store_name,
             m.item_id, m.confidence,
             b.name_fr, b.category, b.normalization_unit AS item_unit,
             b.reference_quantity, b.reference_unit
           FROM observations o
           JOIN products p ON p.id = o.product_id
           JOIN sources s ON s.id = p.source_id
           JOIN item_matches m ON m.product_id = p.id
             AND (m.active_from IS NULL OR o.observed_at >= m.active_from)
             AND (m.removed_at IS NULL OR o.observed_at < m.removed_at)
           JOIN basket_items b ON b.item_id = m.item_id
           WHERE b.active = 1
           ORDER BY o.observed_at, s.key, m.item_id, p.id"""
    ).fetchall()
    found = []
    for row in rows:
        moment = db.parse_timestamp(row["observed_at"])
        shelf = from_cents(row["shelf_price_cents"])
        unit_price = None
        if row["unit_price"] is not None:
            unit_price = f"{row['unit_price']} $/{row['unit_price_basis']}"
        regular = row["regular_price_cents"]
        found.append(
            Reading(
                observation_id=row["id"],
                observed_at=row["observed_at"],
                week=iso_week(moment),
                date=local(moment).date().isoformat(),
                source=row["source"],
                banner=row["banner"],
                store_name=row["store_name"],
                item_id=row["item_id"],
                item_name=row["name_fr"],
                category=row["category"],
                confidence=row["confidence"],
                product_id=row["product_id"],
                product=row["product"],
                url=row["url"],
                shelf_price=shelf,
                regular_price=None if regular is None else from_cents(regular),
                on_sale=bool(row["on_sale"]),
                multibuy=row["multibuy_text"],
                unit_price=unit_price,
                size_text=row["size_text"],
                normalization_unit=row["item_unit"],
                normalized_price=_normalized(row, shelf),
                reference_amount=_reference_amount(row),
                not_modified=bool(row["not_modified"]),
            )
        )
    return found


def choose(candidates: Iterable[Reading]) -> Reading | None:
    """One price for one store and item in a period (rules 1 to 3 of the module)."""
    latest: dict[int, Reading] = {}
    for reading in candidates:
        known = latest.get(reading.product_id)
        if known is None or reading.observed_at > known.observed_at:
            latest[reading.product_id] = reading
    if not latest:
        return None
    exact = [r for r in latest.values() if r.confidence == "exact"]
    pool = exact or list(latest.values())
    with_unit = [r for r in pool if r.normalized_price is not None]
    if with_unit:
        return min(with_unit, key=lambda r: (r.normalized_price, r.product_id))
    return min(pool, key=lambda r: (r.shelf_price, r.product_id))


def _group(all_readings: Iterable[Reading]) -> dict[tuple[str, str, str], list[Reading]]:
    """Readings by ISO week, source and item."""
    groups: dict[tuple[str, str, str], list[Reading]] = defaultdict(list)
    for reading in all_readings:
        groups[(reading.week, reading.source, reading.item_id)].append(reading)
    return groups


LATEST_COLUMNS = (
    "source", "banner", "store", "item_id", "item", "category", "date", "product",
    "confidence", "shelf_price", "regular_price", "on_sale", "multibuy", "store_unit_price",
    "size", "normalized_price", "normalization_unit", "url",
)  # fmt: skip


def weekly_choices(all_readings: Iterable[Reading]) -> dict[tuple[str, str, str], Reading]:
    """The price of each (week, source, item) that has readings, by ``choose``."""
    chosen = {key: choose(group) for key, group in _group(all_readings).items()}
    return {key: reading for key, reading in sorted(chosen.items()) if reading is not None}


def latest_choices(all_readings: Iterable[Reading]) -> dict[tuple[str, str], Reading]:
    """The current price of each (source, item): ``choose`` in its latest week."""
    latest_week: dict[tuple[str, str], list[Reading]] = {}
    for (_week, source, item), group in sorted(_group(all_readings).items()):
        latest_week[(source, item)] = group  # sorted by week: the last one stays
    chosen = {key: choose(group) for key, group in sorted(latest_week.items())}
    return {key: reading for key, reading in chosen.items() if reading is not None}


def basket_index(all_readings: Iterable[Reading]) -> dict[str, list[tuple[str, Decimal]]]:
    """A chained basket cost index per store: 100 in its first week with costs.

    From one week of the store to its next week with costs, the index moves by the
    ratio of the cost of the items priced in both weeks. So an item that is missing
    one week does not move the index, and stores with different items still give
    comparable trends.
    """
    costs: dict[str, dict[str, dict[str, Decimal]]] = defaultdict(lambda: defaultdict(dict))
    for (week, source, item), reading in weekly_choices(all_readings).items():
        if reading.item_cost is not None:
            costs[source][week][item] = reading.item_cost
    index: dict[str, list[tuple[str, Decimal]]] = {}
    for source, weeks in sorted(costs.items()):
        points: list[tuple[str, Decimal]] = []
        previous: dict[str, Decimal] | None = None
        for week, items in sorted(weeks.items()):
            if previous is None:
                value = Decimal(100)
            else:
                common = set(items) & set(previous)
                before = sum((previous[i] for i in common), Decimal(0))
                if not common or before == 0:
                    continue  # nothing to compare: no point this week
                value = points[-1][1] * sum((items[i] for i in common), Decimal(0)) / before
            points.append((week, value))
            previous = items
        index[source] = points
    return index


def latest_prices(all_readings: Sequence[Reading]) -> Table:
    """The current price of each basket item at each store (one row per store and item)."""
    rows = []
    for r in latest_choices(all_readings).values():
        rows.append((
            r.source, r.banner, r.store_name, r.item_id, r.item_name, r.category, r.date,
            r.product, r.confidence, money(r.shelf_price), money(r.regular_price), r.on_sale,
            r.multibuy, r.unit_price, r.size_text, money(r.normalized_price),
            r.normalization_unit, r.url,
        ))  # fmt: skip
    return Table("latest_prices", LATEST_COLUMNS, rows)


HISTORY_COLUMNS = (
    "observed_at", "date", "week", "source", "store", "item_id", "item", "product",
    "confidence", "shelf_price", "regular_price", "on_sale", "multibuy", "store_unit_price",
    "size", "normalized_price", "normalization_unit", "not_modified",
)  # fmt: skip


def history(all_readings: Sequence[Reading]) -> Table:
    """Every reading, in long format: one row per observation and matched item."""
    rows = []
    for r in all_readings:
        rows.append((
            r.observed_at, r.date, r.week, r.source, r.store_name, r.item_id, r.item_name,
            r.product, r.confidence, money(r.shelf_price), money(r.regular_price), r.on_sale,
            r.multibuy, r.unit_price, r.size_text, money(r.normalized_price),
            r.normalization_unit, r.not_modified,
        ))  # fmt: skip
    return Table("observations", HISTORY_COLUMNS, rows)


BASKET_COLUMNS = (
    "week", "source", "store", "items_priced", "items_in_basket", "cost_of_priced_items",
    "stores_compared", "comparable_items", "comparable_cost",
)  # fmt: skip


def weekly_basket(all_readings: Sequence[Reading], basket_size: int) -> Table:
    """The basket cost of each store for each ISO week with readings."""
    costs: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(dict)
    stores: dict[str, str] = {}
    for (week, source, item), chosen in weekly_choices(all_readings).items():
        if chosen.item_cost is not None:
            costs[(week, source)][item] = chosen.item_cost
            stores[source] = chosen.store_name
    rows = []
    for week in sorted({week for week, _source in costs}):
        week_stores = sorted(source for w, source in costs if w == week)
        common = set.intersection(*(set(costs[(week, s)]) for s in week_stores))
        for source in week_stores:
            items = costs[(week, source)]
            rows.append((
                week, source, stores[source], len(items), basket_size,
                money(sum(items.values(), Decimal(0))), len(week_stores), len(common),
                money(sum((items[i] for i in common), Decimal(0))),
            ))  # fmt: skip
    return Table("basket_weekly", BASKET_COLUMNS, rows)


BENCHMARK_COLUMNS = (
    "item_id", "item", "statcan_product", "statcan_match", "geography", "month", "price",
    "statcan_size", "normalized_price", "normalization_unit", "item_cost",
)  # fmt: skip


def _statcan_sizes() -> dict[str, str]:
    path = packaged_file("statcan_18100245_products.csv")
    with path.open(encoding="utf-8", newline="") as file:
        return {
            row["product_name"].strip(): f"{row['size_quantity']} {row['size_unit']}"
            for row in csv.DictReader(file)
        }


def benchmark(conn: sqlite3.Connection) -> Table:
    """The StatCan monthly prices of the basket items, per normalization unit too."""
    sizes = _statcan_sizes()
    rows = []
    for row in conn.execute(
        """SELECT b.item_id, b.name_fr, b.statcan_product, b.statcan_match,
             b.normalization_unit AS item_unit, b.reference_quantity, b.reference_unit,
             bp.geography, bp.ref_month, bp.price_cents
           FROM basket_items b
           JOIN benchmark_prices bp ON bp.statcan_product = b.statcan_product
           WHERE b.active = 1
           ORDER BY b.item_id, bp.geography, bp.ref_month"""
    ):
        price = from_cents(row["price_cents"])
        size_text = sizes.get(row["statcan_product"])
        normalized = cost = None
        if size_text is not None:
            try:
                normalized = price_per(price, parse_size(size_text), row["item_unit"])
                cost = normalized * _reference_amount(row)
            except (UnitParseError, IncompatibleUnitsError):
                normalized = cost = None
        rows.append((
            row["item_id"], row["name_fr"], row["statcan_product"], row["statcan_match"],
            row["geography"], row["ref_month"], money(price), size_text, money(normalized),
            row["item_unit"], money(cost),
        ))  # fmt: skip
    return Table("benchmark", BENCHMARK_COLUMNS, rows)


def all_tables(conn: sqlite3.Connection) -> list[Table]:
    """The four tables of the exports, in their order, from one consistent state."""
    with db.snapshot(conn):
        found = readings(conn)
        basket_size = conn.execute("SELECT count(*) FROM basket_items WHERE active = 1").fetchone()[
            0
        ]
        bench = benchmark(conn)
    return [latest_prices(found), history(found), weekly_basket(found, basket_size), bench]


@dataclass(frozen=True, slots=True)
class Item:
    item_id: str
    name: str  # French name
    name_en: str
    category: str
    normalization_unit: str
    reference: str  # "4 L"


@dataclass(frozen=True, slots=True)
class Store:
    key: str
    banner: str
    name: str


@dataclass(frozen=True, slots=True)
class ReportData:
    """Everything the HTML reports show, read in one snapshot."""

    readings: list[Reading]
    items: list[Item]
    stores: list[Store]  # the sources with matched products, by key
    benchmark: Table
    runs: list[sqlite3.Row]  # the latest runs, newest first
    incidents: list[sqlite3.Row]  # the open incidents, newest first
    unmatched: dict[str, list[str]]  # store key -> active items without an active match


def report_data(conn: sqlite3.Connection, *, runs: int = 10, incidents: int = 50) -> ReportData:
    with db.snapshot(conn):
        found = readings(conn)
        items = [
            Item(row[0], row[1], row[2], row[3], row[4], f"{row[5]} {row[6]}")
            for row in conn.execute(
                """SELECT item_id, name_fr, name_en, category, normalization_unit,
                     reference_quantity, reference_unit
                   FROM basket_items WHERE active = 1 ORDER BY category, item_id"""
            )
        ]
        stores = [
            Store(row[0], row[1], row[2])
            for row in conn.execute(
                """SELECT DISTINCT s.key, s.banner, s.store_name FROM sources s
                   JOIN products p ON p.source_id = s.id
                   JOIN item_matches m ON m.product_id = p.id
                   ORDER BY s.key"""
            )
        ]
        matched: dict[str, set[str]] = defaultdict(set)
        for key, item_id in conn.execute(
            """SELECT s.key, m.item_id FROM item_matches m
               JOIN products p ON p.id = m.product_id JOIN sources s ON s.id = p.source_id
               WHERE m.removed_at IS NULL"""
        ):
            matched[key].add(item_id)
        unmatched = {
            store.key: [i.item_id for i in items if i.item_id not in matched[store.key]]
            for store in stores
        }
        bench = benchmark(conn)
        last_runs = conn.execute(
            """SELECT id, command, started_at, finished_at, status, observations_count,
                 errors_count, error_text FROM runs ORDER BY started_at DESC, id DESC
               LIMIT ?""",
            (runs,),
        ).fetchall()
        open_incidents = conn.execute(
            """SELECT at, source, host, url, kind, status, signature FROM incidents
               WHERE acknowledged = 0 ORDER BY at DESC, id DESC LIMIT ?""",
            (incidents,),
        ).fetchall()
    return ReportData(found, items, stores, bench, last_runs, open_incidents, unmatched)
