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


@pytest.mark.parametrize(
    ("value", "expected"),
    [("12.990000", "12.99"), ("11.995", "12.00"), ("11.994", "11.99"), ("7", "7.00")],
)
def test_a_machine_decimal_is_rounded_to_cents(
    value: str, expected: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Review m3 Q3: structured data may carry "12.990000"; a third decimal warns."""
    body = (FIXTURES / "microdata.html").read_bytes().replace(b"11.99 ", value.encode())
    _info, reading = AvrilAdapter().parse(URL, body)
    assert reading.shelf_price == Decimal(expected)
    assert ("rounded to" in caplog.text) == (value in {"11.995", "11.994"})


@pytest.mark.parametrize("value", ["0", "0.00", "0,00 $", "-1", "1e3", "NaN"])
def test_a_price_of_zero_or_strange_is_refused(value: str) -> None:
    """Review m3 S2: a shop shows 0 for a product that cannot be bought."""
    body = (FIXTURES / "microdata.html").read_bytes().replace(b"11.99 ", value.encode())
    with pytest.raises(Unparsable, match="price"):
        AvrilAdapter().parse(URL, body)


RELATED = b"""<div class="block related">
  <div class="price-box" data-product-id="%s">
    <span data-price-amount="%s" data-price-type="finalPrice"></span>
    <span data-price-amount="%s" data-price-type="oldPrice"></span>
  </div>
</div>
</body>"""


def test_a_related_product_on_sale_is_not_the_sale_of_the_product() -> None:
    """Review m3 S1: only the price box whose final price is the shelf price counts."""
    body = (FIXTURES / "microdata.html").read_bytes()
    body = body.replace(b"</body>", RELATED % (b"77", b"3.49", b"7.99"))
    _info, reading = AvrilAdapter().parse(URL, body)
    assert (reading.regular_price, reading.on_sale) == (None, False)
    # Two related products on sale: still not refused.
    body = body.replace(b"</body>", RELATED % (b"78", b"2.49", b"5.99"))
    _info, reading = AvrilAdapter().parse(URL, body)
    assert reading.on_sale is False


def test_the_sale_of_the_product_with_a_related_block() -> None:
    body = (FIXTURES / "sale.html").read_bytes()
    body = body.replace(b"</body>", RELATED % (b"77", b"3.49", b"7.99"))
    _info, reading = AvrilAdapter().parse(URL, body)
    assert (reading.shelf_price, reading.regular_price, reading.on_sale) == (
        Decimal("1.79"),
        Decimal("2.49"),
        True,
    )


def test_boxes_at_the_same_price_that_disagree_give_no_sale() -> None:
    body = (FIXTURES / "sale.html").read_bytes()
    body = body.replace(b"</body>", RELATED % (b"77", b"1.79", b"1.99"))
    _info, reading = AvrilAdapter().parse(URL, body)
    assert reading.on_sale is False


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


def test_compact_type_name() -> None:
    """Review m3 N4: "schema:Product" is a Product."""
    body = (FIXTURES / "jsonld.html").read_bytes()
    body = body.replace(b'"@type": "Product"', b'"@type": "schema:Product"')
    info, _reading = AvrilAdapter().parse(URL, body)
    assert info.name == "Lait 2 % 4 L"


def test_real_page_of_2026_12_07() -> None:
    """A real product page saved by the server probe (tests/fixtures/real/avril/)."""
    body = (Path(__file__).parent / "fixtures/real/avril/product-115022-1.html").read_bytes()
    info, reading = AvrilAdapter().parse("https://avril.ca/fr/biscuits-115022-1.html", body)
    assert info.source_product_id == "115022-1"
    assert info.name == "Biscuits pacanes et érable surgelés"
    assert info.brand == "SUSIE SANS GLUTEN"
    assert info.size_text == "164 g"
    assert info.size is not None
    assert reading.shelf_price == Decimal("11.99")
    assert not reading.on_sale and reading.in_stock
