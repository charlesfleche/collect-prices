"""The HTML report: golden SVG files, the demo report and the committed copy of it.

Run ``UPDATE_GOLDEN=1 uv run pytest tests/test_report.py`` after an intended change
of the output, look at the diff, and commit the new files.
"""

import os
import re
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

import pytest

from collect_prices import dataset, db
from collect_prices.cli import EXIT_OK, main
from collect_prices.config import ReportConfig
from collect_prices.report import demo, svg, write_report
from collect_prices.report.text import Numbers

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
    assert "Comparable basket, week 2026-W49" in html
    assert re.search(r"\d+,\d\d\N{NO-BREAK SPACE}\$", html)  # fr-CA money
    # Store D prices about half of the basket: shown apart, not ranked (review m4-m5 S1).
    assert html.count('class="bar s') == 3
    assert "Stores with a partial basket, not ranked" in html
    partial = html.split("Stores with a partial basket", 1)[1]
    assert "Store D (demo)" in partial


def test_items_page_marks_the_lowest(demo_pages: dict[str, str]) -> None:
    html = demo_pages["items.html"]
    assert 'class="num best"' in html
    assert ">lowest</span>" in html
    assert "/kg" in html and "/L" in html


def test_evolution_and_quality(demo_pages: dict[str, str]) -> None:
    assert 'class="ref"' in demo_pages["evolution.html"]  # the StatCan step line
    assert "Basket cost index per store" in demo_pages["evolution.html"]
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
