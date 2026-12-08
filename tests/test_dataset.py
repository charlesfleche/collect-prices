"""The shared tables of the exports and reports, from manual visits (no network)."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from collect_prices import dataset, db, manual, statcan
from collect_prices.basket import load_basket
from collect_prices.config import DEFAULT_BASKET_CSV, Config, SourceConfig
from collect_prices.http.clock import iso_week

NOW = datetime(2026, 12, 13, 20, tzinfo=UTC)
HEADER = "source;date;item_id;product;price;size;regular_price;sale;multibuy;note\n"
STATCAN_CSV = Path(__file__).parent / "fixtures" / "statcan" / "18100245.csv"

# Week 49: Adonis has two milks and tofu, Fruiterie has one milk.
# Week 50: Adonis has only the 4 L milk.
VISITS = (
    HEADER
    + """\
adonis;2026-12-05;milk_2pct;Lait 2 % Natrel 4 L;6,49 $;4 L;;;;
adonis;2026-12-05;milk_2pct;Lait 2 % Québon 2 L;3,00 $;2 L;3,50 $;oui;2/5,00 $;
adonis;2026-12-05;tofu;Tofu ferme;3,49 $;454 g;;;;
adonis;2026-12-05;eggs_fresh;Œufs vrac;0,50 $;;;;;
fruiterie;2026-12-04;milk_2pct;Lait 2 % sans nom;5,99 $;4 L;;;;
adonis;2026-12-12;milk_2pct;Lait 2 % Natrel 4 L;6,79 $;4 L;;;;
"""
)


@pytest.fixture
def conn(tmp_path: Path):
    config = Config(
        tmp_path / "state",
        tmp_path / "state" / "db.sqlite",
        DEFAULT_BASKET_CSV,
        sources={
            "adonis": SourceConfig("adonis", True, adapter="manual", banner="Adonis"),
            "fruiterie": SourceConfig("fruiterie", True, adapter="manual", banner="Fruiterie"),
        },
    )
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    visits = tmp_path / "visits.csv"
    visits.write_text(VISITS, encoding="utf-8")
    manual.import_file(config, visits, NOW)
    return conn


def as_dicts(table: dataset.Table) -> list[dict]:
    return [dict(zip(table.columns, row, strict=True)) for row in table.rows]


def test_latest_prices_use_the_latest_week(conn) -> None:
    rows = {(r["source"], r["item_id"]): r for r in as_dicts(dataset.latest_prices(
        dataset.readings(conn)))}  # fmt: skip
    # Week 50 has only the 4 L milk: the cheaper 2 L of week 49 is not current.
    milk = rows[("adonis", "milk_2pct")]
    assert (milk["date"], milk["shelf_price"], milk["normalized_price"]) == (
        "2026-12-12",
        Decimal("6.79"),
        Decimal("1.70"),
    )
    tofu = rows[("adonis", "tofu")]
    assert (tofu["normalized_price"], tofu["normalization_unit"]) == (Decimal("7.69"), "kg")
    eggs = rows[("adonis", "eggs_fresh")]  # no size: shown, without a unit price
    assert (eggs["shelf_price"], eggs["normalized_price"]) == (Decimal("0.50"), None)
    assert rows[("fruiterie", "milk_2pct")]["shelf_price"] == Decimal("5.99")
    assert len(rows) == 4


def test_the_cheapest_per_unit_wins_and_sales_count(conn) -> None:
    week49 = [r for r in dataset.readings(conn) if r.week == "2026-W49"]
    chosen = dataset.choose(r for r in week49 if r.source == "adonis"
                            and r.item_id == "milk_2pct")  # fmt: skip
    assert chosen is not None
    assert (chosen.product, chosen.on_sale, chosen.multibuy) == (
        "Lait 2 % Québon 2 L",
        True,
        "2/5,00 $",
    )
    assert chosen.normalized_price == Decimal("1.5")
    assert chosen.item_cost == Decimal("6.0")


def test_an_approx_match_only_without_an_exact_one(conn) -> None:
    readings = dataset.readings(conn)
    milk = [r for r in readings if r.source == "fruiterie"]
    cheap = replace(milk[0], product_id=999, confidence="approx",
                                        normalized_price=Decimal("0.10"))  # fmt: skip
    assert dataset.choose([*milk, cheap]) == milk[0]
    assert dataset.choose([cheap]) == cheap


def test_history_has_every_reading(conn) -> None:
    table = dataset.history(dataset.readings(conn))
    assert len(table.rows) == 6
    first = as_dicts(table)[0]
    assert (first["source"], first["week"], first["date"]) == (
        "fruiterie",
        "2026-W49",
        "2026-12-04",
    )


def test_weekly_basket_compares_the_common_items(conn) -> None:
    table = dataset.weekly_basket(dataset.readings(conn), basket_size=61, min_coverage=Decimal(0))
    rows = {(r["week"], r["source"]): r for r in as_dicts(table)}
    adonis = rows[("2026-W49", "adonis")]
    # milk 1.50 $/L x 4 + tofu 3.49 $ / 0.454 kg x 0.350 kg; the eggs have no size.
    assert (adonis["items_priced"], adonis["cost_of_priced_items"]) == (2, Decimal("8.69"))
    assert (adonis["stores_compared"], adonis["comparable_items"]) == (2, 1)
    assert adonis["comparable_cost"] == Decimal("6.00")
    assert adonis["coverage"] == Decimal("0.03")
    fruiterie = rows[("2026-W49", "fruiterie")]
    assert (fruiterie["comparable_items"], fruiterie["comparable_cost"]) == (1, Decimal("5.99"))
    alone = rows[("2026-W50", "adonis")]
    assert (alone["stores_compared"], alone["comparable_cost"]) == (1, Decimal("6.79"))
    assert alone["items_in_basket"] == 61


def reading(source: str, item: str, price: str | None, week: int = 49, **other) -> dataset.Reading:
    """A reading made by hand, for the rules of choose and of the tables."""
    values: dict[str, Any] = {
        "observation_id": 0, "observed_at": f"2026-12-0{week - 47}T17:00:00Z",
        "week": f"2026-W{week}", "date": "2026-12-02", "source": source, "banner": source,
        "store_name": source, "item_id": item, "item_name": item, "category": "c",
        "confidence": "exact", "product_id": hash((source, item)) % 1000, "product": item,
        "url": None, "shelf_price": Decimal(price or "1"), "regular_price": None,
        "on_sale": False, "multibuy": None, "unit_price": None, "size_text": "1 kg",
        "normalization_unit": "kg", "normalized_price": None if price is None else Decimal(price),
        "reference_amount": Decimal(1), "not_modified": False,
    }  # fmt: skip
    values.update(other)
    return dataset.Reading(**values)


def test_a_sparse_store_does_not_shrink_the_comparison() -> None:
    """Review m4-m5 S1: one price at a manual store."""
    found = [reading("a", f"i{n}", "2.00") for n in range(5)]
    found += [reading("b", f"i{n}", "3.00") for n in range(4)]
    found += [reading("manual", "i0", "1.00")]
    rows = {r["source"]: r for r in as_dicts(dataset.weekly_basket(found, basket_size=5))}
    assert (rows["a"]["compared"], rows["a"]["comparable_items"]) == (True, 4)
    assert (rows["a"]["comparable_cost"], rows["b"]["comparable_cost"]) == (
        Decimal("8.00"),
        Decimal("12.00"),
    )
    manual = rows["manual"]
    assert (manual["compared"], manual["comparable_cost"], manual["items_priced"]) == (
        False,
        None,
        1,
    )
    assert manual["cost_of_priced_items"] == Decimal("1.00")


def test_a_reading_with_a_unit_price_wins_over_one_without() -> None:
    """Review m4-m5 Q2: exact without size does not hide approx with a size."""
    exact = reading("a", "i", None, size_text=None, product_id=1)
    approx = reading("a", "i", "2.50", confidence="approx", product_id=2)
    assert dataset.choose([exact, approx]) == approx
    better = reading("a", "i", "3.00", product_id=3)
    assert dataset.choose([exact, approx, better]) == better  # exact first among priced
    assert exact.no_unit_price_reason == "no size"


def test_bulk_against_packaged() -> None:
    bulk = reading("a", "carrots", "2.20", product_id=1, size_text="au kg")
    bag = reading("a", "carrots", "2.65", product_id=2, size_text="1,36 kg")
    assert dataset.choose([bag, bulk]) == bulk


def basket(source: str, week: int, prices: dict[str, str]) -> list[dataset.Reading]:
    return [reading(source, item, price, week) for item, price in prices.items()]


def test_index_compares_with_a_fixed_base() -> None:
    """Review m6 S1: an item missing for one week does not bias the index."""
    found = [*basket("a", 47, {"x": "1", "y": "1"}), *basket("a", 48, {"x": "2"}),
             *basket("a", 49, {"x": "2", "y": "1"})]  # fmt: skip
    series = dataset.price_index(found, basket_size=2, min_items=1)["a"]
    values = {week: round(value, 2) for week, value, _items in series.points}
    assert values == {"2026-W47": 100, "2026-W48": 200, "2026-W49": Decimal("141.42")}
    assert series.bases == ["2026-W47"]


def test_index_needs_coverage_and_enough_items() -> None:
    """Review m6 S2: the base needs coverage; a nearly empty week has no point."""
    full = {f"i{n}": "2.00" for n in range(12)}
    found = [*basket("a", 46, {"i0": "1.00"}),  # 1 of 12 items: not a base
             *basket("a", 47, full),
             *basket("a", 48, {"i0": "4.00", "i1": "4.00"}),  # 2 items: no point
             *basket("a", 49, full | {"i0": "2.20"})]  # fmt: skip
    series = dataset.price_index(found, basket_size=12)["a"]
    weeks = [week for week, _value, _items in series.points]
    assert weeks == ["2026-W47", "2026-W49"]
    assert series.points[1][2] == 12
    assert round(series.points[1][1], 2) == Decimal("100.80")  # 1.1 ** (1 / 12)


def test_index_moves_its_base_when_items_change() -> None:
    old = {f"o{n}": "1.00" for n in range(10)}
    new = {f"n{n}": "3.00" for n in range(10)}
    kept = {f"o{n}": "1.21" for n in range(4)}  # 4 of the 10 base items remain
    found = [*basket("a", 47, old), *basket("a", 48, kept | new),
             *basket("a", 49, dict.fromkeys(new, "3.30"))]  # fmt: skip
    series = dataset.price_index(found, basket_size=14, min_coverage=Decimal(0), min_items=2)["a"]
    assert series.bases == ["2026-W47", "2026-W48"]
    values = [round(value, 1) for _week, value, _items in series.points]
    assert values == [100, Decimal("121.0"), Decimal("133.1")]


def test_product_changes() -> None:
    first = reading("a", "milk", "2.00", 48, product_id=1)
    other = reading("a", "milk", "1.90", 49, product_id=2, product="Lait bio")
    assert dataset.product_changes([first, other]) == [("2026-W49", "a", first, other)]


def test_week_boundary_in_montreal() -> None:
    """Sunday 23:30 and Monday 00:30 in Montreal are two ISO weeks."""
    sunday = datetime(2026, 12, 7, 4, 30, tzinfo=UTC)  # Sunday 23:30 EST
    assert iso_week(sunday) == "2026-W49"
    assert iso_week(sunday + timedelta(hours=1)) == "2026-W50"
    assert dataset.iso_month("2026-W49") == "2026-12"  # its Thursday is December 3


def test_one_product_for_two_items_and_a_removed_match(conn) -> None:
    milk = conn.execute("SELECT id FROM products WHERE name = 'Lait 2 % Natrel 4 L'").fetchone()[0]
    with db.transaction(conn):
        for item in ("soy_beverage_fortified", "hummus"):
            conn.execute(
                """INSERT INTO item_matches (item_id, product_id, confidence, accepted_by,
                     accepted_at) VALUES (?, ?, 'approx', 'me', '2026-12-01T00:00:00Z')""",
                (item, milk),
            )
    found = {(r.item_id, r.week): r for r in dataset.readings(conn)}
    assert found[("soy_beverage_fortified", "2026-W49")].normalized_price == Decimal("1.6225")
    hummus = found[("hummus", "2026-W49")]
    assert (hummus.normalized_price, hummus.no_unit_price_reason) == (None, "size not in kg")
    # The milk match ends before week 50: the reading of week 50 is not milk any more.
    with db.transaction(conn):
        conn.execute(
            "UPDATE item_matches SET removed_at = '2026-12-10T00:00:00Z'"
            " WHERE item_id = 'milk_2pct' AND product_id = ?",
            (milk,),
        )
    weeks = {r.week for r in dataset.readings(conn) if r.item_id == "milk_2pct"}
    assert weeks == {"2026-W49"}


def test_benchmark_comparison(conn) -> None:
    statcan.import_table(conn, STATCAN_CSV, NOW)
    found = dataset.readings(conn)
    table = dataset.benchmark_comparison(found, dataset.benchmark(conn))
    rows = {(r["source"], r["item_id"], r["month"]): r for r in as_dicts(table)}
    # Week 49 (Thursday December 3) and week 50 are December: StatCan has no December yet.
    milk = rows[("adonis", "milk_2pct", "2026-12")]
    assert (milk["weeks"], milk["statcan_quebec"], milk["ratio"]) == (2, None, None)
    assert milk["store_average"] == Decimal("1.60")  # (1.50 + 1.6975) / 2


def test_benchmark_per_normalization_unit(conn) -> None:
    statcan.import_table(conn, STATCAN_CSV, NOW)
    rows = {(r["item_id"], r["geography"], r["month"]): r
            for r in as_dicts(dataset.benchmark(conn))}  # fmt: skip
    milk = rows[("milk_2pct", "Quebec", "2026-10")]
    assert (milk["price"], milk["statcan_size"], milk["normalized_price"]) == (
        Decimal("8.53"),
        "4 L",
        Decimal("2.13"),
    )
    assert milk["item_cost"] == Decimal("8.53")
    assert rows[("eggs_fresh", "Canada", "2026-09")]["item_cost"] == Decimal("4.71")
    assert len(rows) == 5


def test_all_tables(conn) -> None:
    names = [table.name for table in dataset.all_tables(conn)]
    assert names == [
        "latest_prices",
        "observations",
        "basket_weekly",
        "basket_weekly_extended",
        "benchmark",
        "benchmark_comparison",
    ]


def test_a_piece_without_a_size(conn, tmp_path: Path) -> None:
    """Review m6: a lettuce has no size on the page; it is 1 unit if sold by the piece."""
    config = Config(
        tmp_path / "state", tmp_path / "state" / "db.sqlite", DEFAULT_BASKET_CSV,
        sources={"adonis": SourceConfig("adonis", True, adapter="manual", banner="Adonis")},
    )  # fmt: skip
    visit = tmp_path / "lettuce.csv"
    visit.write_text(
        HEADER + "adonis;2026-12-05;romaine_lettuce_fresh;Laitue romaine;1,99 $;;;;;\n",
        encoding="utf-8",
    )
    manual.import_file(config, visit, NOW)
    plain = [r for r in dataset.readings(conn) if r.item_id == "romaine_lettuce_fresh"]
    assert plain[0].no_unit_price_reason == "no size"
    found = dataset.readings(conn, frozenset({"romaine_lettuce_fresh"}))
    lettuce = next(r for r in found if r.item_id == "romaine_lettuce_fresh")
    assert (lettuce.normalized_price, lettuce.size_text) == (Decimal("1.99"), dataset.PIECE_SIZE)


def test_an_out_of_stock_price_is_never_in_a_cost() -> None:
    """Review testdrive S3: the McIntosh apples of IGA Mullins were out of stock."""
    cheap = reading("a", "i0", "1.00", in_stock=False, product_id=1)
    dear = reading("a", "i0", "2.00", in_stock=True, product_id=2)
    assert dataset.choose([cheap, dear]) == dear
    assert dataset.choose([cheap]) == cheap  # shown, with its mark
    found = [cheap] + [reading("a", f"i{n}", "2.00") for n in range(1, 3)]
    found += [reading("b", f"i{n}", "3.00") for n in range(3)]
    rows = {r["source"]: r for r in as_dicts(dataset.weekly_basket(found, basket_size=3))}
    assert rows["a"]["items_priced"] == 2 and rows["b"]["items_priced"] == 3


def test_common_items_leave_out_the_store_with_the_fewest() -> None:
    """Review testdrive A4: the items that all compared stores priced."""
    today = date(2026, 12, 8)
    fresh: dict[str, Any] = {"date": "2026-12-07", "week": 50}
    found = [reading("a", f"i{n}", "2.00", **fresh) for n in range(6)]
    found += [reading("b", f"i{n}", "3.00", **fresh) for n in range(6)]
    found += [reading("c", f"i{n}", "1.00", **fresh) for n in range(2)]  # too few
    found += [reading("b", "i6", "1.00", confidence="approx", **fresh)]  # S4: not used
    found += [reading("a", "i6", "1.00", in_stock=False, **fresh)]  # S3: not used
    found += [reading("old", f"i{n}", "1.00") for n in range(6)]  # 2026-12-02: 6 days
    common = dataset.common_items(found, ["a", "b", "c", "old", "none"], today, 5)
    assert common.stores == ["a", "b"] and common.items == [f"i{n}" for n in range(6)]
    assert common.costs == {"a": Decimal("12.00"), "b": Decimal("18.00")}
    assert common.dropped == {"c": 2} and common.without == ["none", "old"]
    assert common.pairs[("b", "a")] == (Decimal("1.500"), 6)
    assert ("c", "a") not in common.pairs  # 2 items: too few for a cell
    fewer = dataset.common_items(found, ["a", "b"], today, 5, min_items=7)
    assert (fewer.stores, fewer.items, fewer.dropped) == ([], [], {"a": 6, "b": 6})


def test_approx_matches_are_not_in_the_ranking_by_default() -> None:
    """Review testdrive S4: organic eggs at Avril are not the ordinary eggs."""
    found = [reading("a", f"i{n}", "2.00") for n in range(2)]
    found += [reading("b", "i0", "2.00"), reading("b", "i1", "9.00", confidence="approx")]
    rows = {r["source"]: r for r in as_dicts(dataset.weekly_basket(found, basket_size=2))}
    assert rows["b"]["items_priced"] == 1 and not rows["b"]["compared"]
    rows = {
        r["source"]: r for r in as_dicts(dataset.weekly_basket(found, basket_size=2, approx=True))
    }
    assert rows["b"]["items_priced"] == 2 and rows["b"]["compared"]


def test_the_people_exports_keep_a_short_benchmark() -> None:
    """Review testdrive N2: Quebec only, from 12 months before the first reading."""
    columns = dataset.BENCHMARK_COLUMNS

    def row(geo: str, month: str) -> tuple:
        values = dict.fromkeys(columns)
        values.update(geography=geo, month=month)
        return tuple(values[c] for c in columns)

    bench = dataset.Table("benchmark", columns, [
        row("Quebec", "2025-11"), row("Quebec", "2025-12"), row("Canada", "2026-01"),
        row("Quebec", "2026-11"),
    ])  # fmt: skip
    found = dataset.history([reading("a", "i0", "1.00")])  # 2026-12-02
    trimmed = dataset.for_people([found, bench])
    assert [r[columns.index("month")] for r in trimmed[1].rows] == ["2025-12", "2026-11"]
    assert trimmed[0] is found and len(bench.rows) == 4
