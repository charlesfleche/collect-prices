"""The HTML report: golden SVG files, the demo report and the committed copy of it.

Run ``UPDATE_GOLDEN=1 uv run pytest tests/test_report.py`` after an intended change
of the output, look at the diff, and commit the new files.
"""

import os
import re
from datetime import date, timedelta
from decimal import Decimal
from html import escape
from html.parser import HTMLParser
from pathlib import Path

import pytest

from collect_prices import dataset, db
from collect_prices.cli import EXIT_OK, main
from collect_prices.config import ReportConfig
from collect_prices.report import demo, pages, svg, write_report
from collect_prices.report.pages import Context
from collect_prices.report.text import Numbers, labels

GOLDEN = Path(__file__).parent / "golden"
DEMO_COPY = Path(__file__).parent.parent / "docs" / "demo-report"
UPDATE = os.environ.get("UPDATE_GOLDEN") == "1"


def check_golden(path: Path, text: str) -> None:
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text, f"{path} changed: see the module docstring"


def test_bar_chart_golden() -> None:
    bars = [
        svg.Bar("Store A", 106.0, "106,00 $", 0),
        svg.Bar("Store <B> & co", 117.42, "117,42 $", 1),
    ]
    check_golden(GOLDEN / "bar_chart.svg", svg.bar_chart(bars, title="Basket") + "\n")


def test_line_chart_golden() -> None:
    day = date(2026, 11, 2).toordinal()
    series = [
        svg.Series("A", 0, 0, [svg.Point(day + 7 * i, 1.5 + 0.1 * i, f"A {i}") for i in range(4)]),
        svg.Series("B", 1, 1, [svg.Point(day + 7 * i, 1.7 - 0.05 * i, f"B {i}") for i in range(4)]),
        svg.Series("C", 2, 2, []),
    ]
    chart = svg.LineChart(
        "Milk", series, (day, day + 21), lambda x: date.fromordinal(round(x)).isoformat(),
        lambda y: f"{y:.2f}", reference=[svg.Step(day - 10, day + 20, 1.6, "StatCan")],
        reference_label="StatCan", end_labels=True,
    )  # fmt: skip
    check_golden(GOLDEN / "line_chart.svg", svg.line_chart(chart) + "\n")


@pytest.mark.parametrize("shape", range(len(svg.SHAPES)))
def test_markers_differ(shape: int) -> None:
    others = {svg.marker(s, 10, 10) for s in range(len(svg.SHAPES)) if s != shape}
    assert svg.marker(shape, 10, 10) not in others


def test_text_is_escaped() -> None:
    out = svg.bar_chart([svg.Bar("<script>", 1, "1", 0)], title="t")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


class _Checker(HTMLParser):
    """Collects the tags, to check that the pages are standalone."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))


@pytest.fixture(scope="module")
def demo_pages(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    conn = demo.demo_database()
    data = dataset.report_data(conn)
    out = tmp_path_factory.mktemp("demo")
    paths = write_report(data, out, demo.DEMO_NOW, ReportConfig(), demo=True)
    return {path.name: path.read_text(encoding="utf-8") for path in paths}


def test_pages_are_standalone(demo_pages: dict[str, str]) -> None:
    assert sorted(demo_pages) == ["evolution.html", "index.html", "items.html", "quality.html"]
    for name, html in demo_pages.items():
        checker = _Checker()
        checker.feed(html)
        tags = {tag for tag, _ in checker.tags}
        assert "script" not in tags, name
        assert "link" not in tags, name  # no external style sheet
        assert not [a for tag, a in checker.tags if tag == "img"], name
        for _tag, attrs in checker.tags:
            href = attrs.get("href") or ""
            assert not href.startswith(("http:", "https:", "//")), (name, href)
        assert "Demo: synthetic prices" in html
        assert "prefers-color-scheme:dark" in html


def test_index_page(demo_pages: dict[str, str]) -> None:
    html = demo_pages["index.html"]
    # Sunday of week 49: the page shows week 48, the last complete one (review m6 S3).
    assert "Comparable basket, week 2026-W48" in html
    assert "Week 2026-W49 is in progress" in html
    assert re.search(r"\d+,\d\d\N{NO-BREAK SPACE}\$", html)  # fr-CA money
    # Store D prices about half of the basket: shown apart, not ranked (review m4-m5 S1).
    assert html.count('class="bar s') == 3
    assert "Stores with a partial basket, not ranked" in html
    partial = html.split("Stores with a partial basket", 1)[1]
    assert "Store D (demo)" in partial


def test_items_page_marks_the_lowest(demo_pages: dict[str, str]) -> None:
    html = demo_pages["items.html"]
    assert 'class="num best"' in html
    assert re.search(r">lowest of [3-5]</span>", html)  # review testdrive S2
    assert "/kg" in html and "/L" in html
    # Store E was visited 9 weeks ago: grey, with its date, never the lowest (m6 S4).
    assert html.count('<span class="old">') > 5
    assert "too old to compare" in html
    assert '<span lang="fr">Lait 2 % M.G.</span>' in html  # review m6 N1


def test_evolution_and_quality(demo_pages: dict[str, str]) -> None:
    assert 'class="ref"' in demo_pages["evolution.html"]  # the StatCan step line
    evolution = demo_pages["evolution.html"]
    assert "Price index per store" in evolution
    assert '<details class="data"><summary>The values of the chart' in evolution
    assert ">2026-W49<" not in evolution  # the current week is not drawn
    quality = demo_pages["quality.html"]
    assert "gone two weeks in a row" in quality
    assert "Basket items without a product" in quality


def test_committed_demo_report_is_current(demo_pages: dict[str, str]) -> None:
    """docs/demo-report/ is the output of `collect-prices demo-report`."""
    for name, html in demo_pages.items():
        check_golden(DEMO_COPY / name, html)


def test_english_numbers() -> None:
    assert Numbers("en-CA").per_unit(Decimal("1.625"), "L") == "$1.63/L"


def test_cli_report(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[paths]\nstate_dir = "state"\n\n[report]\nnumber_format = "en-CA"\n')
    db.open_database(tmp_path / "state" / "collect-prices.sqlite").close()
    assert main(["--config", str(config), "report", str(tmp_path / "out")]) == EXIT_OK
    assert "No prices yet." in (tmp_path / "out" / "index.html").read_text(encoding="utf-8")
    assert main(["--config", str(config), "demo-report", str(tmp_path / "demo")]) == EXIT_OK
    assert "$" in (tmp_path / "demo" / "index.html").read_text(encoding="utf-8")


def test_html_in_names_is_escaped(tmp_path: Path) -> None:
    """Review m6 N4: the full report, with HTML in a product and a store name."""
    conn = demo.demo_database()
    evil = '<img src=x onerror="alert(1)">'
    with db.transaction(conn):
        conn.execute("UPDATE products SET name = ? WHERE id = 1", (f"Lait {evil}",))
        conn.execute("UPDATE sources SET store_name = ? WHERE key = 'demo_a'", (evil,))
    data = dataset.report_data(conn)
    paths = write_report(data, tmp_path, demo.DEMO_NOW, ReportConfig(), demo=True)
    for path in paths:
        html = path.read_text(encoding="utf-8")
        assert "<img" not in html, path.name
        assert 'onerror="' not in html, path.name


def test_a_partial_current_week_is_not_shown(tmp_path: Path) -> None:
    """Review m6 S3: on Tuesday, the new week has few readings and stays in progress."""
    conn = demo.demo_database()
    data = dataset.report_data(conn)
    tuesday = demo.DEMO_NOW + timedelta(days=2)
    paths = write_report(data, tmp_path, tuesday, ReportConfig(), demo=True)
    index = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Comparable basket, week 2026-W49<" in index
    assert "Week 2026-W50 is in progress" in index
    assert len(paths) == 4


def test_lowest_needs_enough_banners(tmp_path: Path) -> None:
    """Review testdrive S2: "lowest" among 2 of 7 stores misled the reader, and
    the stores of one banner (IGA) count once."""
    conn = demo.demo_database()
    with db.transaction(conn):
        conn.execute("UPDATE sources SET banner = 'Same' WHERE key IN ('demo_a', 'demo_b')")
    data = dataset.report_data(conn)
    write_report(data, tmp_path, demo.DEMO_NOW, ReportConfig(min_lowest_stores=3), demo=True)
    html = (tmp_path / "items.html").read_text(encoding="utf-8")
    assert ">lowest of 3</span>" in html  # A and B (one banner), C, D: at most 3
    assert ">lowest of 4</span>" not in html  # 4 without the shared banner
    write_report(data, tmp_path, demo.DEMO_NOW, ReportConfig(min_lowest_stores=4), demo=True)
    assert ">lowest" not in (tmp_path / "items.html").read_text(encoding="utf-8")


def test_common_items_and_stopped_stores(tmp_path: Path) -> None:
    """Review testdrive A4 and S6: the common-items table, and the reason a store is
    left out: its breaker, or the breaker of its site group."""
    conn = demo.demo_database()
    with db.transaction(conn):
        conn.execute(
            """INSERT INTO source_state (source, breaker, reason, opened_at, opened_week)
               VALUES ('demo_e', 'open', 'challenge', '2026-12-05T17:00:00Z', '2026-W49')"""
        )
        conn.execute(
            """UPDATE products SET url = 'https://store-d.invalid/p/1' WHERE id =
               (SELECT min(p.id) FROM products p JOIN sources s ON s.id = p.source_id
                WHERE s.key = 'demo_d')"""
        )
        conn.execute(
            "INSERT INTO group_state (site_group, blocked_by) VALUES ('store-d.invalid', 'demo_e')"
        )
    data = dataset.report_data(conn)
    assert data.statuses["demo_d"].blocked_by == "demo_e"
    write_report(data, tmp_path, demo.DEMO_NOW, ReportConfig(), demo=True)
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Common items: the same items at each store" in html
    assert "This is not the basket." in html
    assert "Store against store" in html
    assert "stopped by the breaker since 2026-12-05, until Monday 2026-12-07" in html


def test_stopped_stores_and_shared_prices_are_explained(tmp_path: Path) -> None:
    """Review testdrive S6: the state of each source, and the IGA stores that show
    the same online prices."""
    conn = demo.demo_database()
    with db.transaction(conn):
        conn.execute(
            """INSERT INTO source_state (source, breaker, reason, opened_at, opened_week)
               VALUES ('demo_c', 'disabled', 'two weeks', '2026-11-30T17:00:00Z', '2026-W49')"""
        )
        conn.execute("UPDATE sources SET banner = 'IGA' WHERE key IN ('demo_a', 'demo_b')")
    data = dataset.report_data(conn)
    write_report(data, tmp_path, demo.DEMO_NOW, ReportConfig(), demo=True)
    for page in ("index.html", "quality.html"):
        html = (tmp_path / page).read_text(encoding="utf-8")
        assert "stopped by the breaker since 2026-11-30, until a person resets it" in html
        assert ">running<" in html
    ctx = Context(data, demo.DEMO_NOW, labels("en"), Numbers("fr-CA"))
    notes = pages._same_prices(ctx, {"demo_a": Decimal(5), "demo_b": Decimal(5)})
    assert notes == [
        "<p>The 2 IGA stores have the same prices: IGA shows one online price for its"
        " stores. This is not an error.</p>"
    ]
    assert pages._same_prices(ctx, {"demo_a": Decimal(5), "demo_b": Decimal(6)}) == []


def test_approx_matches_are_listed_apart(demo_pages: dict[str, str]) -> None:
    """Review testdrive S4."""
    html = demo_pages["index.html"]
    assert "Approximate matches, not compared" in html
    assert html.index("Approximate matches") > html.index("Common items")


def test_items_with_readings_are_not_listed_as_without(tmp_path: Path) -> None:
    """Review testdrive N1: in the first week, every item was listed as "without
    readings", also the items read that week."""
    conn = demo.demo_database()
    first = demo.DEMO_NOW - timedelta(days=demo.DEMO_NOW.weekday())
    with db.transaction(conn):
        conn.execute(
            "DELETE FROM observations WHERE observed_at < ?", (db.format_timestamp(first),)
        )
        read = conn.execute(
            """SELECT b.name_fr FROM observations o JOIN item_matches m USING (product_id)
               JOIN basket_items b USING (item_id) LIMIT 1"""
        ).fetchone()[0]
    write_report(dataset.report_data(conn), tmp_path, demo.DEMO_NOW, ReportConfig(), demo=True)
    html = (tmp_path / "evolution.html").read_text(encoding="utf-8")
    assert "No complete week yet" in html
    without = html.split("Items without any reading", 1)[-1]
    assert f'<span lang="fr">{escape(read)}</span>' not in without
