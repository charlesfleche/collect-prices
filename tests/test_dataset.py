"""The shared tables of the exports and reports, from manual visits (no network)."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from collect_prices import dataset, db, manual, statcan
from collect_prices.basket import load_basket
from collect_prices.config import DEFAULT_BASKET_CSV, Config, SourceConfig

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
    table = dataset.weekly_basket(dataset.readings(conn), basket_size=61)
    rows = {(r["week"], r["source"]): r for r in as_dicts(table)}
    adonis = rows[("2026-W49", "adonis")]
    # milk 1.50 $/L x 4 + tofu 3.49 $ / 0.454 kg x 0.350 kg; the eggs have no size.
    assert (adonis["items_priced"], adonis["cost_of_priced_items"]) == (2, Decimal("8.69"))
    assert (adonis["stores_compared"], adonis["comparable_items"]) == (2, 1)
    assert adonis["comparable_cost"] == Decimal("6.00")
    fruiterie = rows[("2026-W49", "fruiterie")]
    assert (fruiterie["comparable_items"], fruiterie["comparable_cost"]) == (1, Decimal("5.99"))
    alone = rows[("2026-W50", "adonis")]
    assert (alone["stores_compared"], alone["comparable_cost"]) == (1, Decimal("6.79"))
    assert alone["items_in_basket"] == 61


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
    assert names == ["latest_prices", "observations", "basket_weekly", "benchmark"]
