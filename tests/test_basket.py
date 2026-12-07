import csv
import sqlite3
from pathlib import Path

import pytest

from collect_prices import db
from collect_prices.basket import (
    CSV_COLUMNS,
    BasketError,
    LoadResult,
    load_basket,
    load_baskets,
    read_basket,
)
from collect_prices.config import DEFAULT_BASKET_CSV, DEFAULT_EXTRA_BASKET_CSV

BASKET_CSV = DEFAULT_BASKET_CSV

ROW = {
    "item_id": "milk_2pct",
    "official_name": "Milk, 2% M.F.",
    "name_en": "Milk, 2% M.F.",
    "name_fr": "Lait 2 % M.G.",
    "category": "protein_foods",
    "reference_quantity": "4",
    "reference_unit": "L",
    "normalization_unit": "L",
    "size_basis": "statcan",
    "statcan_product": "Milk, 4 litres",
    "statcan_match": "approx",
    "statcan_vector_quebec": "v1159447149",
    "statcan_vector_canada": "v1353834285",
    "notes": "",
}


def write_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


@pytest.fixture
def conn() -> sqlite3.Connection:
    return db.open_database(":memory:")


def test_reference_basket_is_valid() -> None:
    items = read_basket(BASKET_CSV)
    assert len(items) == 61


def test_load_reference_basket_twice(conn: sqlite3.Connection) -> None:
    assert load_basket(conn, BASKET_CSV) == LoadResult(inserted=61)
    assert load_basket(conn, BASKET_CSV) == LoadResult(unchanged=61)
    row = conn.execute("SELECT * FROM basket_items WHERE item_id = 'eggs_fresh'").fetchone()
    assert row["official_name"] == "Eggs, fresh"
    assert row["name_fr"] == "Œufs gros calibre"
    assert row["normalization_unit"] == "dozen"
    assert row["active"] == 1
    no_statcan = conn.execute(
        "SELECT statcan_product, statcan_vector_quebec FROM basket_items"
        " WHERE item_id = 'ground_turkey'"
    ).fetchone()
    assert tuple(no_statcan) == (None, None)


def test_update_and_deactivate(conn: sqlite3.Connection, tmp_path: Path) -> None:
    other = ROW | {"item_id": "eggs", "reference_quantity": "1", "reference_unit": "dozen",
                   "normalization_unit": "dozen"}  # fmt: skip
    load_basket(conn, write_csv(tmp_path / "a.csv", [ROW, other]))
    created = conn.execute("SELECT created_at FROM basket_items WHERE item_id = 'eggs'").fetchone()

    changed = ROW | {"notes": "Bags or jug."}
    result = load_basket(conn, write_csv(tmp_path / "b.csv", [changed]), force=True)
    assert result == LoadResult(updated=1, deactivated=1)
    rows = {r["item_id"]: r for r in conn.execute("SELECT * FROM basket_items")}
    assert rows["milk_2pct"]["notes"] == "Bags or jug."
    assert rows["eggs"]["active"] == 0

    # An item that comes back is active again, and keeps its creation time.
    result = load_basket(conn, write_csv(tmp_path / "c.csv", [changed, other]))
    assert result == LoadResult(updated=1, unchanged=1)
    row = conn.execute("SELECT active, created_at FROM basket_items WHERE item_id = 'eggs'")
    assert tuple(row.fetchone()) == (1, created[0])


def test_failed_load_changes_nothing(conn: sqlite3.Connection, tmp_path: Path) -> None:
    load_basket(conn, write_csv(tmp_path / "a.csv", [ROW]))
    bad = ROW | {"item_id": "x", "normalization_unit": "lb"}
    with pytest.raises(BasketError):
        load_basket(conn, write_csv(tmp_path / "b.csv", [ROW | {"notes": "new"}, bad]))
    assert conn.execute("SELECT notes FROM basket_items").fetchone()[0] == ""


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"item_id": "Milk 2%"}, "lower_snake_case"),
        ({"name_fr": " "}, "name_fr is empty"),
        ({"normalization_unit": "lb"}, "normalization_unit must be one of"),
        ({"reference_quantity": "four"}, "positive number"),
        ({"reference_quantity": "0"}, "positive number"),
        ({"reference_unit": "kg"}, "reference size '4 kg'"),  # mass for a per-L item
        ({"reference_unit": "gallon"}, "unknown unit"),
        ({"size_basis": "guess"}, "size_basis"),
        ({"statcan_match": "close"}, "statcan_match"),
        ({"statcan_match": "none"}, "statcan_product must be empty"),
        ({"statcan_product": ""}, "statcan_product must be empty"),
        ({"statcan_vector_quebec": "1159447149"}, "statcan_vector_quebec must look like"),
    ],
)
def test_invalid_rows(change: dict[str, str], message: str, tmp_path: Path) -> None:
    with pytest.raises(BasketError, match=message):
        read_basket(write_csv(tmp_path / "b.csv", [ROW | change]))


def test_duplicate_item(tmp_path: Path) -> None:
    with pytest.raises(BasketError, match="duplicate item_id"):
        read_basket(write_csv(tmp_path / "b.csv", [ROW, ROW]))


def test_wrong_header(tmp_path: Path) -> None:
    path = tmp_path / "b.csv"
    path.write_text("item_id,name\nmilk,Milk\n", encoding="utf-8")
    with pytest.raises(BasketError, match="header must be"):
        read_basket(path)


def test_too_many_fields(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "b.csv", [ROW])
    with path.open("a", encoding="utf-8") as file:
        file.write("eggs" + ",x" * len(CSV_COLUMNS) + "\n")
    with pytest.raises(BasketError, match=r"b\.csv:3: too many fields"):
        read_basket(path)


def test_empty_file(tmp_path: Path) -> None:
    with pytest.raises(BasketError, match="no items"):
        read_basket(write_csv(tmp_path / "b.csv", []))


def test_wrong_file_is_refused(conn: sqlite3.Connection, tmp_path: Path) -> None:
    load_basket(conn, BASKET_CSV)
    with pytest.raises(BasketError, match="would deactivate 60 of 61"):
        load_basket(conn, write_csv(tmp_path / "small.csv", [ROW]))
    assert conn.execute("SELECT count(*) FROM basket_items WHERE active = 1").fetchone()[0] == 61
    result = load_basket(conn, write_csv(tmp_path / "small.csv", [ROW]), force=True)
    assert result.deactivated == 60


def test_deactivation_is_logged(
    conn: sqlite3.Connection, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rows = [ROW | {"item_id": f"item_{n}"} for n in range(8)]
    load_basket(conn, write_csv(tmp_path / "a.csv", rows))
    result = load_basket(conn, write_csv(tmp_path / "b.csv", rows[:6]))
    assert result.deactivated == 2
    assert "deactivating 2 item(s) missing from the file: item_6, item_7" in caplog.text


BOTH = {"nnfb": BASKET_CSV, "extra": DEFAULT_EXTRA_BASKET_CSV}


def test_both_baskets(conn: sqlite3.Connection) -> None:
    """Milestone 8: the extra items have their own file and basket."""
    assert load_baskets(conn, BOTH) == LoadResult(inserted=83)
    assert load_baskets(conn, BOTH) == LoadResult(unchanged=83)
    baskets = dict(conn.execute("SELECT item_id, basket FROM basket_items").fetchall())
    assert (baskets["milk_2pct"], baskets["milk_2pct_2l"]) == ("nnfb", "extra")


def test_one_file_leaves_the_other_basket(conn: sqlite3.Connection) -> None:
    load_baskets(conn, BOTH)
    # The NNFB file alone deactivates nothing of the extra basket.
    assert load_basket(conn, BASKET_CSV) == LoadResult(unchanged=61)
    active = conn.execute("SELECT count(*) FROM basket_items WHERE active = 1").fetchone()[0]
    assert active == 83


def test_an_item_in_two_files_is_refused(conn: sqlite3.Connection, tmp_path: Path) -> None:
    extra = write_csv(tmp_path / "extra.csv", [ROW])
    nnfb = write_csv(tmp_path / "nnfb.csv", [ROW | {"item_id": "other"}, ROW])
    with pytest.raises(BasketError, match="also in"):
        load_baskets(conn, {"nnfb": nnfb, "extra": extra})


def test_moving_an_item_needs_both_files(conn: sqlite3.Connection, tmp_path: Path) -> None:
    other = ROW | {"item_id": "other"}
    load_baskets(conn, {"nnfb": write_csv(tmp_path / "a.csv", [ROW, other])})
    moved = write_csv(tmp_path / "extra.csv", [ROW])
    with pytest.raises(BasketError, match="belongs to the nnfb basket"):
        load_basket(conn, moved, basket="extra")
    nnfb = write_csv(tmp_path / "b.csv", [other])
    result = load_baskets(conn, {"nnfb": nnfb, "extra": moved})
    assert (result.updated, result.deactivated) == (1, 0)


def test_unknown_basket(conn: sqlite3.Connection) -> None:
    with pytest.raises(BasketError, match="unknown basket"):
        load_baskets(conn, {"other": BASKET_CSV})
