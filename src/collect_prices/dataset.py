"""The tables that the exports (milestone 5) and the reports (milestone 6) show.

Every table is a ``Table``: a name, column names and rows of plain values (``str``,
``int``, ``bool``, ``Decimal`` dollars, or ``None``). The exporters only format them.

One price per store and basket item (``choose``), decided in milestone 5 and written
in docs/architecture.md, "From observations to prices":

1. Within one ISO week (for the latest prices, the latest week in which the store
   has a reading for the item), take the latest reading of each product matched to
   the item at the store. A product seen weeks ago but not since does not count.
2. Only readings with a price per normalization unit (per kg, L, unit or dozen)
   compete. Among them, the ``exact`` matches come first; an ``approx`` match (a
   close substitute) counts only when no exact match has such a reading.
3. Among those, the lowest price per normalization unit wins. If no reading has a
   size, the item gets the lowest shelf price (exact first), without a cost.
4. The price is the shelf price, a sale included. A multi-buy offer is shown beside
   it but never replaces it.

The basket cost of an item is its price per normalization unit times its reference
quantity (``milk_2pct``: the price per L times 4). A week's comparable basket holds
the stores that price at least ``min_coverage`` of the active basket that week, and
the items priced at all of them. The other stores are shown apart, with their
partial cost and item count, never ranked against the others.

The evolution over time is a fixed-base price index per store (``price_index``, a
Jevons index): 100 in the base week, the first week in which the store prices at
least ``min_coverage`` of the basket; each week, the geometric mean of the price
relatives (price per unit this week / in the base week) of the items priced in
both weeks. A week with fewer than ``min_index_items`` such items has no point.
When fewer than half of the base items remain, the base moves to the current week,
linked at the value of that week. A StatCan month M compares with the mean of our
weekly prices of the weeks whose Thursday falls in M (the ISO rule, ``iso_month``).
"""

import csv
import math
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from urllib.parse import urlsplit

from collect_prices import db
from collect_prices.config import DEFAULT_MIN_COVERAGE, ReportConfig, packaged_file
from collect_prices.http.clock import iso_week, local
from collect_prices.http.groups import site_group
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
    basket: str = "nnfb"  # "nnfb" or "extra" (basket.BASKETS)
    in_stock: bool | None = None  # None: the source does not say

    @property
    def available(self) -> bool:
        """False if the source said that the product is out of stock. Such a price is
        shown, but never the lowest and never in a cost (review testdrive S3)."""
        return self.in_stock is not False

    @property
    def no_unit_price_reason(self) -> str | None:
        """Why the reading has no price per normalization unit, if it has none."""
        if self.normalized_price is not None:
            return None
        if self.size_text is None:
            return "no size"
        return f"size not in {self.normalization_unit}"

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


PIECE_SIZE = "1 un. (sold by the piece)"


def readings(
    conn: sqlite3.Connection, sold_by_the_piece: frozenset[str] = frozenset()
) -> list[Reading]:
    """Every observation of a product matched to an active basket item.

    An item priced per unit, read without a size, is 1 unit if it is in
    ``sold_by_the_piece`` or if the store shows its unit price per unit: a lettuce
    has no size on the page (review m6, the "Laitue romaine" gap).
    """
    rows = conn.execute(
        """SELECT o.id, o.observed_at, o.shelf_price_cents, o.regular_price_cents, o.on_sale,
             o.multibuy_text, o.unit_price, o.unit_price_basis, o.size_text, o.size_amount,
             o.size_unit, o.size_pieces, o.not_modified, o.in_stock,
             p.id AS product_id, p.name AS product, p.url,
             s.key AS source, s.banner, s.store_name,
             m.item_id, m.confidence,
             b.name_fr, b.category, b.normalization_unit AS item_unit,
             b.reference_quantity, b.reference_unit, b.basket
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
        normalized = _normalized(row, shelf)
        size_text = row["size_text"]
        if (
            normalized is None
            and row["size_amount"] is None
            and row["item_unit"] == "unit"
            and (row["item_id"] in sold_by_the_piece or row["unit_price_basis"] == "1 unit")
        ):
            normalized, size_text = shelf, PIECE_SIZE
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
                size_text=size_text,
                normalization_unit=row["item_unit"],
                normalized_price=normalized,
                reference_amount=_reference_amount(row),
                not_modified=bool(row["not_modified"]),
                basket=row["basket"],
                in_stock=None if row["in_stock"] is None else bool(row["in_stock"]),
            )
        )
    return found


def choose(candidates: Iterable[Reading]) -> Reading | None:
    """One price for one store and item in a period (rules 1 to 3 of the module).
    A product out of stock is chosen only if no other product of the item is in
    stock (review testdrive S3)."""
    latest: dict[int, Reading] = {}
    for reading in candidates:
        known = latest.get(reading.product_id)
        if known is None or reading.observed_at > known.observed_at:
            latest[reading.product_id] = reading
    if not latest:
        return None
    if any(r.available for r in latest.values()):
        latest = {key: r for key, r in latest.items() if r.available}
    with_unit = [r for r in latest.values() if r.normalized_price is not None]
    if with_unit:
        exact = [r for r in with_unit if r.confidence == "exact"]
        return min(exact or with_unit, key=lambda r: (r.normalized_price, r.product_id))
    exact = [r for r in latest.values() if r.confidence == "exact"]
    return min(exact or list(latest.values()), key=lambda r: (r.shelf_price, r.product_id))


def _group(all_readings: Iterable[Reading]) -> dict[tuple[str, str, str], list[Reading]]:
    """Readings by ISO week, source and item."""
    groups: dict[tuple[str, str, str], list[Reading]] = defaultdict(list)
    for reading in all_readings:
        groups[(reading.week, reading.source, reading.item_id)].append(reading)
    return groups


LATEST_COLUMNS = (
    "source", "banner", "store", "item_id", "item", "category", "date", "product",
    "confidence", "shelf_price", "regular_price", "on_sale", "multibuy", "store_unit_price",
    "size", "normalized_price", "normalization_unit", "no_unit_price_reason", "url",
    "basket",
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


@dataclass(frozen=True, slots=True)
class IndexSeries:
    """The price index of one store: (week, value, items compared) and its bases."""

    points: list[tuple[str, Decimal, int]]
    bases: list[str]  # the base weeks: the first one, then each rebase


DEFAULT_MIN_INDEX_ITEMS = 10


def price_index(
    all_readings: Iterable[Reading],
    basket_size: int,
    min_coverage: Decimal = DEFAULT_MIN_COVERAGE,
    min_items: int = DEFAULT_MIN_INDEX_ITEMS,
) -> dict[str, IndexSeries]:
    """A fixed-base Jevons price index per store (review m6 S1 and S2).

    The base week is the first week in which the store prices ``min_coverage`` of
    the basket; its value is 100. Each later week, the index is the base value times
    the geometric mean of (price per unit this week / in the base week) over the
    items priced in both weeks. An item missing for some weeks is compared again with
    the base when it comes back, so a gap does not bias the index. A week with fewer
    than ``min_items`` such items has no point. When fewer than half of the base
    items remain in a week that has a point and enough coverage, that week becomes
    the new base, at its own value.

    The items have the same weight: the reference quantities of some items are our
    guesses, so the index answers "how did the prices change on average", not "how
    did the cost of the basket change".
    """
    prices: dict[str, dict[str, dict[str, Decimal]]] = defaultdict(lambda: defaultdict(dict))
    for (week, source, item), reading in weekly_choices(all_readings).items():
        if reading.normalized_price is not None and reading.normalized_price > 0:
            prices[source][week][item] = reading.normalized_price
    enough = min_coverage * basket_size
    index: dict[str, IndexSeries] = {}
    for source, weeks in sorted(prices.items()):
        series = IndexSeries([], [])
        base: dict[str, Decimal] | None = None
        level = Decimal(100)
        for week, items in sorted(weeks.items()):
            if base is None:
                if len(items) >= enough and len(items) >= min_items:
                    base, level = items, Decimal(100)
                    series.bases.append(week)
                    series.points.append((week, level, len(items)))
                continue
            common = sorted(set(items) & set(base))
            if len(common) < min_items:
                continue  # too few items in common: no point this week
            logs = sum(((items[i] / base[i]).ln() for i in common), Decimal(0))
            value = level * (logs / len(common)).exp()
            series.points.append((week, value, len(common)))
            if 2 * len(common) < len(base) and len(items) >= enough:
                base, level = items, value
                series.bases.append(week)
        index[source] = series
    return index


def product_changes(all_readings: Iterable[Reading]) -> list[tuple[str, str, Reading, Reading]]:
    """(week, source, previous, current): the weeks in which ``choose`` gave another
    product for an item at a store than in the previous week of that item there."""
    previous: dict[tuple[str, str], Reading] = {}
    changes = []
    for (week, source, item), reading in sorted(weekly_choices(all_readings).items()):
        before = previous.get((source, item))
        if before is not None and before.product_id != reading.product_id:
            changes.append((week, source, before, reading))
        previous[(source, item)] = reading
    return changes


def iso_month(week: str) -> str:
    """The month of an ISO week: the month of its Thursday.

    >>> iso_month("2026-W49")  # November 30 to December 6
    '2026-12'
    """
    year, number = week.split("-W")
    thursday = date.fromisocalendar(int(year), int(number), 4)
    return f"{thursday.year:04d}-{thursday.month:02d}"


def latest_prices(all_readings: Sequence[Reading]) -> Table:
    """The current price of each basket item at each store (one row per store and item)."""
    rows = []
    for r in latest_choices(all_readings).values():
        rows.append((
            r.source, r.banner, r.store_name, r.item_id, r.item_name, r.category, r.date,
            r.product, r.confidence, money(r.shelf_price), money(r.regular_price), r.on_sale,
            r.multibuy, r.unit_price, r.size_text, money(r.normalized_price),
            r.normalization_unit, r.no_unit_price_reason, r.url, r.basket,
        ))  # fmt: skip
    return Table("latest_prices", LATEST_COLUMNS, rows)


HISTORY_COLUMNS = (
    "observed_at", "date", "week", "source", "store", "item_id", "item", "product",
    "confidence", "shelf_price", "regular_price", "on_sale", "multibuy", "store_unit_price",
    "size", "normalized_price", "normalization_unit", "not_modified", "basket",
)  # fmt: skip


def history(all_readings: Sequence[Reading]) -> Table:
    """Every reading, in long format: one row per observation and matched item."""
    rows = []
    for r in all_readings:
        rows.append((
            r.observed_at, r.date, r.week, r.source, r.store_name, r.item_id, r.item_name,
            r.product, r.confidence, money(r.shelf_price), money(r.regular_price), r.on_sale,
            r.multibuy, r.unit_price, r.size_text, money(r.normalized_price),
            r.normalization_unit, r.not_modified, r.basket,
        ))  # fmt: skip
    return Table("observations", HISTORY_COLUMNS, rows)


BASKET_COLUMNS = (
    "week", "source", "store", "items_priced", "items_in_basket", "coverage",
    "cost_of_priced_items", "compared", "stores_compared", "comparable_items",
    "comparable_cost",
)  # fmt: skip


def weekly_basket(
    all_readings: Sequence[Reading],
    basket_size: int,
    min_coverage: Decimal = DEFAULT_MIN_COVERAGE,
    name: str = "basket_weekly",
    *,
    approx: bool = False,
) -> Table:
    """The basket cost of each store for each ISO week with readings.

    Only the stores that price at least ``min_coverage`` of the basket that week are
    compared (``compared`` is true). The comparable items are those priced at all of
    them. A store below the threshold has its partial cost and no comparable cost.
    """
    costs: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(dict)
    stores: dict[str, str] = {}
    if not approx:  # review testdrive S4: an organic product is not the ordinary one
        all_readings = [r for r in all_readings if r.confidence == "exact"]
    for (week, source, item), chosen in weekly_choices(all_readings).items():
        if chosen.item_cost is not None and chosen.available:  # S3: not out of stock
            costs[(week, source)][item] = chosen.item_cost
            stores[source] = chosen.store_name
    rows = []
    for week in sorted({week for week, _source in costs}):
        week_stores = sorted(source for w, source in costs if w == week)
        covered = [s for s in week_stores if len(costs[(week, s)]) >= min_coverage * basket_size]
        common = set.intersection(*(set(costs[(week, s)]) for s in covered)) if covered else set()
        for source in week_stores:
            items = costs[(week, source)]
            compared = source in covered
            coverage = (Decimal(len(items)) / basket_size).quantize(CENT) if basket_size else None
            comparable = money(sum((items[i] for i in common), Decimal(0))) if compared else None
            rows.append((
                week, source, stores[source], len(items), basket_size, coverage,
                money(sum(items.values(), Decimal(0))), compared, len(covered),
                len(common) if compared else None, comparable,
            ))  # fmt: skip
    return Table(name, BASKET_COLUMNS, rows)


MIN_COMMON_ITEMS = 5  # a common-items comparison needs at least this many items
MIN_PAIR_ITEMS = 3  # a cell of the pairwise matrix needs at least this many items


@dataclass(frozen=True, slots=True)
class CommonItems:
    """The items priced at every compared store (review testdrive A4): not the
    basket, but a comparison that works with about 12 items per store."""

    stores: list[str]  # the compared stores, cheapest first
    items: list[str]  # item ids priced at all of them
    costs: dict[str, Decimal]  # store -> cost of ``items`` at their reference quantity
    dropped: dict[str, int]  # store left out -> the number of items it priced
    without: list[str]  # stores with no usable current price
    prices: dict[str, dict[str, Reading]]  # store -> item -> the price used
    # (store, other) -> (geometric mean of the price ratios store/other, items)
    pairs: dict[tuple[str, str], tuple[Decimal, int]]


def current_prices(
    all_readings: Iterable[Reading], today: date, max_age_days: int, *, approx: bool = False
) -> dict[str, dict[str, Reading]]:
    """Store -> item -> the latest price that a comparison may use: not older than
    ``max_age_days``, in stock (S3), with a price per unit, and an exact match unless
    ``approx`` (S4: an organic product is not the ordinary one)."""
    oldest = (today - timedelta(days=max_age_days)).isoformat()
    found: dict[str, dict[str, Reading]] = defaultdict(dict)
    for (source, item), chosen in latest_choices(all_readings).items():
        if (
            chosen.date >= oldest
            and chosen.available
            and chosen.item_cost is not None
            and (approx or chosen.confidence == "exact")
        ):
            found[source][item] = chosen
    return dict(found)


def common_items(
    all_readings: Iterable[Reading], stores: Iterable[str], today: date, max_age_days: int,
    *, approx: bool = False, min_items: int = MIN_COMMON_ITEMS,
) -> CommonItems:  # fmt: skip
    """The items that all the compared stores priced. While fewer than ``min_items``
    items are common, the store with the fewest items is left out (A4, rule 2)."""
    wanted = set(stores)
    prices = {
        key: found
        for key, found in current_prices(all_readings, today, max_age_days, approx=approx).items()
        if key in wanted
    }
    without = sorted(key for key in wanted if not prices.get(key))
    kept = sorted(key for key in prices if prices[key])
    dropped: dict[str, int] = {}

    def common() -> set[str]:
        return set.intersection(*(set(prices[key]) for key in kept)) if kept else set()

    while len(kept) > 2 and len(common()) < min_items:
        fewest = min(kept, key=lambda key: (len(prices[key]), key))
        kept.remove(fewest)
        dropped[fewest] = len(prices[fewest])
    items = sorted(common()) if len(kept) >= 2 else []
    if len(items) < min_items:
        dropped.update({key: len(prices[key]) for key in kept})
        kept, items = [], []
    costs = {
        key: money(sum((prices[key][i].item_cost or Decimal(0) for i in items), Decimal(0)))
        or Decimal(0)
        for key in kept
    }
    kept.sort(key=lambda key: (costs[key], key))
    return CommonItems(kept, items, costs, dropped, without, prices, _pairs(prices))


def _pairs(prices: dict[str, dict[str, Reading]]) -> dict[tuple[str, str], tuple[Decimal, int]]:
    """For each pair of stores, the geometric mean of the price ratios on the items
    that both priced (A4, rule 5). It uses more of the data than one common set."""
    pairs = {}
    for store in sorted(prices):
        for other in sorted(prices):
            shared = sorted(set(prices[store]) & set(prices[other]))
            if store == other or len(shared) < MIN_PAIR_ITEMS:
                continue
            logs = [
                math.log(prices[store][i].normalized_price / prices[other][i].normalized_price)  # ty: ignore[unsupported-operator]
                for i in shared
            ]
            ratio = Decimal(math.exp(sum(logs) / len(logs))).quantize(Decimal("0.001"))
            pairs[(store, other)] = (ratio, len(shared))
    return pairs


BENCHMARK_COLUMNS = (
    "item_id", "item", "statcan_product", "statcan_match", "geography", "month", "price",
    "statcan_size", "normalized_price", "normalization_unit", "item_cost", "status",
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
             bp.geography, bp.ref_month, bp.price_cents, bp.status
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
            row["item_unit"], money(cost), row["status"],
        ))  # fmt: skip
    return Table("benchmark", BENCHMARK_COLUMNS, rows)


BENCHMARK_MONTHS_BEFORE = 12  # months of StatCan history before the first observation


def for_people(tables: Sequence[Table]) -> list[Table]:
    """The tables of the xlsx file and the Google Sheet: the ``benchmark`` table has
    only Quebec, from 12 months before the first observation (review testdrive N2:
    18,408 rows made an 867 KB file). The CSV export keeps the full table."""
    history_table = next((t for t in tables if t.name == "observations"), None)
    dates = [] if history_table is None else [row[1] for row in history_table.rows]
    first = min(dates, default=None)
    start = None
    if first is not None:
        year, month = int(first[:4]), int(first[5:7]) - BENCHMARK_MONTHS_BEFORE
        while month < 1:
            year, month = year - 1, month + 12
        start = f"{year:04d}-{month:02d}"
    kept = []
    for table in tables:
        if table.name == "benchmark":
            geography, month = table.columns.index("geography"), table.columns.index("month")
            rows = [
                row for row in table.rows
                if row[geography] == "Quebec" and (start is None or row[month] >= start)
            ]  # fmt: skip
            kept.append(Table(table.name, table.columns, rows))
        else:
            kept.append(table)
    return kept


COMPARISON_COLUMNS = (
    "item_id", "item", "statcan_match", "month", "normalization_unit", "statcan_quebec",
    "statcan_status", "source", "store", "weeks", "store_average", "ratio",
)  # fmt: skip


def benchmark_comparison(all_readings: Sequence[Reading], bench: Table) -> Table:
    """Our monthly average price per unit beside the StatCan Quebec price of the month.

    Our price of month M is the mean of the weekly prices (``choose``) of the weeks
    whose Thursday falls in M. StatCan publishes about two months late: a recent
    month has no StatCan price yet, and the row says so with an empty cell.
    """
    statcan: dict[tuple[str, str], tuple[Decimal, str | None, str]] = {}
    for row in bench.rows:
        values = dict(zip(bench.columns, row, strict=True))
        if values["geography"] == "Quebec" and values["normalized_price"] is not None:
            statcan[(values["item_id"], values["month"])] = (
                values["normalized_price"],
                values["status"],
                values["statcan_match"],
            )
    matches = {item: match for (item, _month), (_p, _s, match) in statcan.items()}
    monthly: dict[tuple[str, str, str], list[Reading]] = defaultdict(list)
    for (week, source, item), reading in weekly_choices(all_readings).items():
        if reading.normalized_price is not None and item in matches:
            monthly[(item, iso_month(week), source)].append(reading)
    rows = []
    for (item, month, source), chosen in sorted(monthly.items()):
        average = sum((r.normalized_price or Decimal(0) for r in chosen), Decimal(0)) / len(chosen)
        price, status, _match = statcan.get((item, month), (None, None, None))
        ratio = None if price is None else (average / price).quantize(Decimal("0.001"))
        first = chosen[0]
        rows.append((
            item, first.item_name, matches[item], month, first.normalization_unit, price,
            status, source, first.store_name, len(chosen), money(average), ratio,
        ))  # fmt: skip
    return Table("benchmark_comparison", COMPARISON_COLUMNS, rows)


def all_tables(conn: sqlite3.Connection, settings: ReportConfig | None = None) -> list[Table]:
    """The tables of the exports, in their order, from one consistent state."""
    settings = settings or ReportConfig()
    with db.snapshot(conn):
        found = readings(conn, settings.sold_by_the_piece)
        sizes = dict(
            conn.execute(
                "SELECT basket, count(*) FROM basket_items WHERE active = 1 GROUP BY basket"
            ).fetchall()
        )
        bench = benchmark(conn)
    nnfb = [r for r in found if r.basket == "nnfb"]
    return [
        latest_prices(found),
        history(found),
        # The NNFB is the main comparison; the extended basket adds the extra items.
        weekly_basket(
            nnfb, sizes.get("nnfb", 0), settings.min_coverage, approx=settings.compare_approx
        ),
        weekly_basket(
            found,
            sum(sizes.values()),
            settings.min_coverage,
            name="basket_weekly_extended",
            approx=settings.compare_approx,
        ),
        bench,
        benchmark_comparison(found, bench),
    ]


@dataclass(frozen=True, slots=True)
class Item:
    item_id: str
    name: str  # French name
    name_en: str
    category: str
    normalization_unit: str
    reference: str  # "4 L"
    basket: str = "nnfb"


@dataclass(frozen=True, slots=True)
class Store:
    key: str
    banner: str
    name: str


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """The breaker of a source, or of the source whose trip blocks its site group
    (``blocked_by``), for the pages (review testdrive S6)."""

    breaker: str  # "open" or "disabled"
    opened_at: str | None
    opened_week: str | None
    reason: str | None
    blocked_by: str | None = None  # another source of the same site group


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
    # store key -> its breaker, if open or disabled (the page decides if it is current)
    statuses: dict[str, SourceStatus] = field(default_factory=dict)


def report_data(
    conn: sqlite3.Connection,
    *,
    runs: int = 10,
    incidents: int = 50,
    sold_by_the_piece: frozenset[str] = frozenset(),
) -> ReportData:
    with db.snapshot(conn):
        found = readings(conn, sold_by_the_piece)
        items = [
            Item(row[0], row[1], row[2], row[3], row[4], f"{row[5]} {row[6]}", row[7])
            for row in conn.execute(
                """SELECT item_id, name_fr, name_en, category, normalization_unit,
                     reference_quantity, reference_unit, basket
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
        statuses = _statuses(conn, [store.key for store in stores])
    return ReportData(found, items, stores, bench, last_runs, open_incidents, unmatched, statuses)


def _statuses(conn: sqlite3.Connection, keys: list[str]) -> dict[str, SourceStatus]:
    """The breaker of each store, or the breaker that blocks its site group."""
    own = {
        row["source"]: SourceStatus(
            row["breaker"], row["opened_at"], row["opened_week"], row["reason"]
        )
        for row in conn.execute(
            "SELECT source, breaker, opened_at, opened_week, reason FROM source_state"
            " WHERE breaker IN ('open', 'disabled')"
        )
    }
    groups: dict[str, str] = {}
    for key, url in conn.execute(
        """SELECT s.key, min(p.url) FROM sources s JOIN products p ON p.source_id = s.id
           WHERE p.url IS NOT NULL GROUP BY s.key"""
    ):
        host = urlsplit(url).hostname
        if host:
            groups[key] = site_group(host)
    blocked = dict(
        conn.execute("SELECT site_group, blocked_by FROM group_state WHERE blocked_by IS NOT NULL")
    )
    found = {}
    for key in keys:
        if key in own:
            found[key] = own[key]
        elif (blocker := blocked.get(groups.get(key, ""))) in own and blocker != key:
            found[key] = replace(own[blocker], blocked_by=blocker)
    return found
