"""The Avril parser against synthetic pages (see tests/fixtures/README.md)."""

from decimal import Decimal
from pathlib import Path

import pytest

from collect_prices.sources.avril import AvrilAdapter
from collect_prices.sources.base import Unparsable
from collect_prices.units import parse_size

FIXTURES = Path(__file__).parent / "fixtures" / "avril"
URL = "https://avril.ca/fr/biscuits-pacanes-et-erable-115022-1.html"


def parse(name: str, url: str = URL):
    return AvrilAdapter().parse(url, (FIXTURES / f"{name}.html").read_bytes())


def test_microdata_page() -> None:
    info, reading = parse("microdata")
    assert info.name == "Biscuits pacanes et érable surgelés"
    assert info.brand == "SUSIE SANS GLUTEN"
    assert info.source_product_id == "115022-1"
    assert info.size is None  # no size in the name: no guess
    assert reading.shelf_price == Decimal("11.99")
    assert reading.shelf_price_text == "11.99"
    assert reading.in_stock is True
    assert not reading.on_sale
    assert reading.regular_price is None


def test_json_ld_page() -> None:
    info, reading = parse("jsonld", "https://avril.ca/fr/lait-2-4-l-200111-1.html")
    assert (info.name, info.brand, info.source_product_id) == ("Lait 2 % 4 L", "Natrel", "200111-1")
    assert info.size == parse_size("4 L")
    assert reading.shelf_price == Decimal("6.49")


def test_sale_page() -> None:
    info, reading = parse("sale")
    assert info.size == parse_size("796 ml")
    assert reading.shelf_price == Decimal("1.79")
    assert reading.regular_price == Decimal("2.49")
    assert reading.on_sale


def test_size_property_and_out_of_stock() -> None:
    info, reading = parse("size-property")
    assert (info.size_text, info.size) == ("1 kg", parse_size("1 kg"))
    assert reading.in_stock is False


def test_open_graph_fallback() -> None:
    url = "https://avril.ca/fr/riz-brun-500111.html"
    info, reading = parse("open-graph", url)
    assert info.name == "Riz brun à grain long 900 g"
    assert info.source_product_id == "500111"  # from the URL
    assert info.size == parse_size("900 g")
    assert reading.shelf_price == Decimal("3.99")


@pytest.mark.parametrize(
    ("fixture", "reason"),
    [
        ("no-price", "price missing"),
        ("two-products", "2 JSON-LD products"),
        ("disagree", "different prices"),
        ("usd", "not CAD"),
        ("broken-jsonld", "no schema.org Product"),
        ("category", "no schema.org Product"),
    ],
)
def test_unparsable_pages(fixture: str, reason: str) -> None:
    with pytest.raises(Unparsable, match=reason):
        parse(fixture)


def test_price_with_three_decimals_is_refused() -> None:
    body = (FIXTURES / "microdata.html").read_bytes().replace(b"11.99 ", b"11.999")
    with pytest.raises(Unparsable, match="not a price"):
        AvrilAdapter().parse(URL, body)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (URL, True),
        ("https://avril.ca/fr/lait-2-4-l-200111-1.html", True),
        ("https://avril.ca/en/milk-200111-1.html", False),  # French pages only
        ("https://avril.ca/catalogsearch/result/?q=lait", False),
        ("https://avril.ca/fr/catalog/product/view/id/1", False),
        ("http://avril.ca/fr/lait-200111-1.html", False),
    ],
)
def test_product_urls(url: str, expected: bool) -> None:
    assert AvrilAdapter().is_product_url(url) is expected
