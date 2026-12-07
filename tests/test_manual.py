"""The manual source: import-manual and manual-template."""

import io
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from collect_prices import db, manual
from collect_prices.basket import load_basket
from collect_prices.cli import EXIT_ERROR, EXIT_OK, main
from collect_prices.config import DEFAULT_BASKET_CSV, DEFAULT_EXTRA_BASKET_CSV, Config, SourceConfig

NOW = datetime(2026, 12, 7, 20, 0, tzinfo=UTC)
HEADER = "source;date;item_id;product;price;size;regular_price;sale;multibuy;note\n"


@pytest.fixture
def config(tmp_path: Path) -> Config:
    config = Config(
        tmp_path / "state",
        tmp_path / "state" / "db.sqlite",
        DEFAULT_BASKET_CSV,
        sources={
            "adonis_verdun": SourceConfig("adonis_verdun", True, adapter="manual",
                                          banner="Adonis"),
            "avril": SourceConfig("avril", True),
        },
    )  # fmt: skip
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    conn.close()
    return config


def write(tmp_path: Path, text: str, encoding: str = "utf-8") -> Path:
    path = tmp_path / "visit.csv"
    path.write_text(text, encoding=encoding)
    return path


def connect(config: Config) -> sqlite3.Connection:
    return db.open_database(config.database)


def test_import_a_french_file(config: Config, tmp_path: Path) -> None:
    path = write(
        tmp_path,
        HEADER
        + "adonis_verdun;2026-12-05;milk_2pct;Lait 2 % Natrel 4 L;6,49 $;;;;;\n"
        + "adonis_verdun;2026-12-05 17:30;tofu;Tofu ferme;3,49 $;454 g;3,99 $;oui;2/6,00 $;"
        + '"bac, frigo"\n'
        + "adonis_verdun;2026-12-05;eggs_fresh;;;;;;;\n",  # not found: no price
        encoding="utf-8-sig",
    )
    result = manual.import_file(config, path, NOW)
    assert (result.imported, result.already_known, result.skipped_empty) == (2, 0, 1)
    conn = connect(config)
    rows = conn.execute(
        """SELECT o.*, p.source_product_id FROM observations o
           JOIN products p ON p.id = o.product_id ORDER BY o.observed_at"""
    ).fetchall()
    milk, tofu = rows
    assert milk["observed_at"] == "2026-12-05T17:00:00Z"  # noon in Montreal
    assert milk["shelf_price_cents"] == 649
    assert (milk["size_amount"], milk["normalized_price_cents"]) == ("4000", 162)
    assert milk["source_product_id"] == "milk_2pct:lait 2 % natrel 4l"
    assert tofu["observed_at"] == "2026-12-05T22:30:00Z"
    assert (tofu["regular_price_cents"], tofu["on_sale"]) == (399, 1)
    assert (tofu["multibuy_count"], tofu["multibuy_total_cents"]) == (2, 600)
    assert (tofu["size_text"], tofu["note"]) == ("454 g", "bac, frigo")
    assert tofu["normalized_price_cents"] == 769  # 3.49 $ / 0.454 kg
    match = conn.execute("SELECT accepted_by FROM item_matches LIMIT 1").fetchone()[0]
    assert match == "import-manual"
    run = conn.execute("SELECT command, status, observations_count FROM runs").fetchone()
    assert tuple(run) == ("import-manual", "ok", 2)
    # Again: nothing new.
    again = manual.import_file(config, path, NOW)
    assert (again.imported, again.already_known) == (0, 2)


def test_a_corrected_price_is_refused_without_replace(config: Config, tmp_path: Path) -> None:
    """Review m3 S6: a correction must not pass as "already known"."""
    row = "adonis_verdun;2026-12-05;milk_2pct;Lait 2 % Natrel 4 L;{};;;;;\n"
    manual.import_file(config, write(tmp_path, HEADER + row.format("6,49 $")), NOW)
    fixed = write(tmp_path, HEADER + row.format("6,99 $"))
    with pytest.raises(
        manual.ManualImportError, match=r"--replace(?s:.*)line 2: milk_2pct .* natrel 4l at 6.49 \$"
    ):
        manual.import_file(config, fixed, NOW)
    result = manual.import_file(config, fixed, NOW, replace=True)
    assert (result.imported, result.replaced) == (1, 1)
    conn = connect(config)
    prices = [r[0] for r in conn.execute("SELECT shelf_price_cents FROM observations")]
    assert prices == [699]


def test_another_spelling_of_the_product_is_one_product_or_a_conflict(
    config: Config, tmp_path: Path
) -> None:
    row = "adonis_verdun;2026-12-05;milk_2pct;{};6,49 $;;;;;\n"
    manual.import_file(config, write(tmp_path, HEADER + row.format("Lait 2 % Natrel 4 L")), NOW)
    again = manual.import_file(
        config, write(tmp_path, HEADER + row.format("lait 2 %  natrel 4L")), NOW
    )
    assert again.already_known == 1
    with pytest.raises(manual.ManualImportError, match="already recorded"):
        manual.import_file(config, write(tmp_path, HEADER + row.format("natrel 4L")), NOW)
    conn = connect(config)
    assert conn.execute("SELECT count(*) FROM products").fetchone()[0] == 1


def test_two_products_of_one_item_at_one_visit(config: Config, tmp_path: Path) -> None:
    path = write(
        tmp_path,
        HEADER
        + "adonis_verdun;2026-12-05;milk_2pct;Natrel 4 L;6,49 $;;;;;\n"
        + "adonis_verdun;2026-12-05;milk_2pct;Québon 2 L;3,49 $;;;;;\n",
    )
    assert manual.import_file(config, path, NOW).imported == 2
    assert manual.import_file(config, path, NOW).already_known == 2


def test_comma_separated_file(config: Config, tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'source,date,item_id,product,price\nadonis_verdun,2026-12-05,milk_2pct,Lait 4 L,"6,49 $"\n',
    )
    assert manual.import_file(config, path, NOW).imported == 1


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("avril;2026-12-05;milk_2pct;;6,49 $", "not a manual source"),
        ("metro;2026-12-05;milk_2pct;;6,49 $", "not a manual source"),
        ("adonis_verdun;2026-12-05;caviar;;6,49 $", "not an active basket item"),
        ("adonis_verdun;05/12/2026;milk_2pct;;6,49 $", "YYYY-MM-DD"),
        ("adonis_verdun;2026-02-30;milk_2pct;;6,49 $", "does not exist"),
        ("adonis_verdun;2026-12-25;milk_2pct;;6,49 $", "future"),
        ("adonis_verdun;2026-12-05;milk_2pct;;6,499 $", "price"),
        ("adonis_verdun;2026-12-05;milk_2pct;;0 $", "more than 0"),
        ("adonis_verdun;2026-12-05;milk_2pct;;6,49 $;4 litres de lait", "size"),
        ("adonis_verdun;2026-12-05;milk_2pct;;6,49 $;;5,99 $", "not more than"),
        ("adonis_verdun;2026-12-05;milk_2pct;;6,49 $;;;peut-être", "sale must be"),
        ("adonis_verdun;2026-12-05;milk_2pct;;6,49 $;;;;2/5", "multi-buy"),
        (";2026-12-05;milk_2pct;;6,49 $", "source is empty"),
    ],
)
def test_bad_rows_import_nothing(config: Config, tmp_path: Path, row: str, message: str) -> None:
    good = "adonis_verdun;2026-12-05;tofu;;3,49 $\n"
    path = write(tmp_path, HEADER + good + row + "\n")
    with pytest.raises(manual.ManualImportError, match=message) as error:
        manual.import_file(config, path, NOW)
    assert "line 3" in str(error.value)
    assert connect(config).execute("SELECT count(*) FROM observations").fetchone()[0] == 0


def test_unknown_column_is_refused(config: Config, tmp_path: Path) -> None:
    path = write(tmp_path, "source;date;item_id;price;prix\n")
    with pytest.raises(manual.ManualImportError, match="unknown columns: prix"):
        manual.import_file(config, path, NOW)


def test_comma_file_with_an_unquoted_french_price(config: Config, tmp_path: Path) -> None:
    """Review m3 N2 and N1: a clear message, and the line number of the file."""
    path = write(
        tmp_path,
        "source,date,item_id,product,price,size,note\n"
        'adonis_verdun,2026-12-05,tofu,Tofu,"3,49 $",454 g,"two\nlines"\n'
        "adonis_verdun,2026-12-05,milk_2pct,Lait,6,49 $,4 L,\n",
    )
    with pytest.raises(manual.ManualImportError, match=r"line 4: .*too many fields"):
        manual.import_file(config, path, NOW)
    path.write_text(path.read_text().rstrip(",\n") + ",note,more\n", encoding="utf-8")
    with pytest.raises(manual.ManualImportError, match=r"line 4: too many fields"):
        manual.import_file(config, path, NOW)


def test_template_round_trip(config: Config, tmp_path: Path) -> None:
    out = io.StringIO()
    conn = connect(config)
    count = manual.write_template(conn, "adonis_verdun", NOW, out)
    conn.close()
    text = out.getvalue()
    assert text.startswith("﻿source;date;item_id;item_name;product;price;")
    assert count == 61
    lines = text.splitlines()
    assert len(lines) == 62
    cucumber = next(line for line in lines if ";cucumber_fresh;" in line)
    assert ";;1 un.;" in cucumber  # sold by the piece
    milk = next(line for line in lines if ";milk_2pct;" in line)
    assert milk.startswith("adonis_verdun;2026-12-07;milk_2pct;Lait 2 % M.G. (référence 4 L)")
    # The person fills one price, in French; the other rows stay empty.
    filled = text.replace(milk, milk.replace(";;;;;;;", ";Lait 2 % 4 L;6,49 $;;;;;;", 1))
    path = write(tmp_path, filled, encoding="utf-8")
    result = manual.import_file(config, path, NOW)
    assert (result.imported, result.skipped_empty) == (1, 60)


def test_cli(config: Config, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        f'[paths]\nstate_dir = "{config.state_dir}"\ndatabase = "db.sqlite"\n'
        '[sources.adonis_verdun]\nenabled = true\nadapter = "manual"\n'
    )
    assert main(["--config", str(path), "manual-template", "--source", "adonis_verdun"]) == 0
    assert ";milk_2pct;" in capsys.readouterr().out
    assert main(["--config", str(path), "manual-template", "--source", "avril"]) == EXIT_ERROR
    visit = write(tmp_path, HEADER + "adonis_verdun;2026-12-01;milk_2pct;;6,49 $\n")
    assert main(["--config", str(path), "import-manual", str(visit)]) == EXIT_OK


def test_template_has_the_extra_items(config: Config) -> None:
    """Milestone 8: the template lists the items of both baskets."""
    conn = connect(config)
    load_basket(conn, DEFAULT_EXTRA_BASKET_CSV, basket="extra")
    out = io.StringIO()
    count = manual.write_template(conn, "adonis_verdun", NOW, out)
    conn.close()
    assert count == 83
    assert ";milk_2pct_2l;Lait 2 % M.G., carton de 2 L (référence 2 L)" in out.getvalue()
