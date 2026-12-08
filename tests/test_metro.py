"""Metro and Super C against real pages of 2026-12-07 (tests/fixtures/real/)."""

import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import FakeClock

from collect_prices import db
from collect_prices.config import SourceConfig
from collect_prices.http import BudgetExhausted, HostStopped, Response, SourceSpec, site_group
from collect_prices.sources.base import Unparsable
from collect_prices.sources.metro import MetroAdapter, store_of

REAL = Path(__file__).parent / "fixtures" / "real"
SUPERC = (REAL / "superc" / "product-056800511666-store572.html").read_bytes()
METRO = (REAL / "metro" / "product-056800511666-store100.html").read_bytes()
URL = (
    "https://www.superc.ca/allees/produits-laitiers-et-oeufs/laits-cremes-et-beurres/"
    "laits-sans-lactose-et-laits-vegetaux/boisson-de-soya-reguliere-50-moins-de-sucre/p/"
    "056800511666"
)


def test_group_and_urls() -> None:
    adapter = MetroAdapter()
    assert {site_group(host) for host in adapter.hosts} == {"metro"}
    assert adapter.is_product_url(URL)
    assert adapter.product_id_from_url(URL) == "056800511666"


@pytest.mark.parametrize(
    ("body", "store", "regular"), [(SUPERC, "572", "7.49"), (METRO, "100", "8.49")]
)
def test_real_product_page(body: bytes, store: str, regular: str) -> None:
    info, reading = MetroAdapter().parse(URL, body)
    assert store_of(body) == store
    assert info.source_product_id == "056800511666"
    assert info.name == "Boisson de soya régulière 50% moins de sucre"
    assert info.brand == "Silk"
    assert info.size_text == "1,42 L" and info.size is not None
    assert reading.shelf_price == Decimal("6.99")
    assert reading.on_sale and reading.regular_price == Decimal(regular)
    assert reading.note is not None and "9 décembre 2026" in reading.note
    assert reading.store_id == store  # review m8 B1


def test_a_page_of_another_store_is_refused() -> None:
    source = SourceConfig("superc_atwater", True, adapter="metro", store_id="572")
    MetroAdapter().parse_page(source, URL, SUPERC)
    with pytest.raises(Unparsable, match="store 100, not 572"):
        MetroAdapter().parse_page(source, URL, METRO)


MEMBER_BLOCK = b"""<div class="pricing__sale-price member-price">
            <img src="/images/shared/small/icons/logo-moi-ellipsis-purple.svg" alt=""/>
            <span>4,99 $</span>
            <span>&nbsp;<abbr title="Chacun">ch.</abbr></span>
        </div>
        <div class="pricing__secondary-price member-price">
            <span>0,25 $ /100<abbr title="Milliliter">ml</abbr></span>
        </div>
    <div data-main-price="6.99">"""


def _no_sale(page: bytes) -> bytes:
    """The real page without its regular price and its end date: no sale."""
    page = re.sub(rb'<div class="pricing__before-price">.*?</div>', b"", page, count=1, flags=re.S)
    return re.sub(rb'<div class="pricing__until-date">.*?</div>\s*</div>', b"", page, count=1,
                  flags=re.S)  # fmt: skip


def test_the_unit_price_that_the_store_shows_is_recorded() -> None:
    _info, reading = MetroAdapter().parse(URL, SUPERC)
    assert reading.unit_price_text == "0,49 $ /100ml"
    assert reading.unit_price is not None and reading.unit_price.price == Decimal("0.49")
    assert reading.note is not None and "computed" not in reading.note
    wrong = SUPERC.replace(b'<div class="pi--weight">1,42 L', b'<div class="pi--weight">2 L')
    _info, reading = MetroAdapter().parse(URL, wrong)
    assert reading.note is not None and "check the size" in reading.note


def test_a_page_without_a_sale() -> None:
    _info, reading = MetroAdapter().parse(URL, _no_sale(SUPERC))
    assert reading.shelf_price == Decimal("6.99")
    assert not reading.on_sale and reading.regular_price is None and reading.note is None


def test_a_member_price_is_kept_apart_and_is_not_a_sale() -> None:
    """Review m8 S2: the member block of the real search page, on the product page."""
    page = _no_sale(SUPERC).replace(b'<div data-main-price="6.99">', MEMBER_BLOCK)
    _info, reading = MetroAdapter().parse(URL, page)
    assert reading.shelf_price == Decimal("6.99")  # the price for everyone
    assert reading.member_price == Decimal("4.99")
    assert not reading.on_sale and reading.regular_price is None
    assert reading.note == "member price 4.99 $"
    assert reading.unit_price_text == "0,49 $ /100ml"  # not the member one


def test_the_deposit_is_split_from_the_size() -> None:
    page = SUPERC.replace(b">1,42 L</div>", b">2 L, Cons. 0,10&nbsp;$/emb.</div>")
    info, reading = MetroAdapter().parse(URL, page)
    assert info.size_text == "2 L" and info.size is not None
    assert reading.deposit == Decimal("0.10")
    assert reading.shelf_price == Decimal("6.99")
    assert reading.note is not None and "deposit 0.10 $ not included" in reading.note


def test_a_product_sold_by_weight_is_read_per_kilogram() -> None:
    """Smoke test 1, B3: the real page of an apple at Metro 51."""
    body = (REAL / "metro" / "product-4139-weighted-apple-store51.html").read_bytes()
    info, reading = MetroAdapter().parse("https://www.metro.ca/a/p/4139", body)
    assert info.source_product_id == "4139"
    assert (info.size_text, reading.shelf_price) == ("1 kg", Decimal("6.59"))
    assert reading.unit_price is not None and reading.unit_price.price == Decimal("6.59")
    assert reading.note == "sold by weight: about 1.22 $ a piece of about 185 g"
    assert reading.store_id == "51" and not reading.on_sale
    no_kg = body.replace(b'title="Kilogramme">kg', b'title="Livre">lb').replace(
        b"6,59 $ /", b"9,99 $ /"
    )
    with pytest.raises(Unparsable, match="per kilogram"):
        MetroAdapter().parse("https://www.metro.ca/a/p/4139", no_kg)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ((b'data-is-weighted="false"', b'data-is-weighted="true"'), "sold by weight"),
        ((b'<abbr title="Chacun">', b'<abbr title="Kilogramme">'), "unknown sale unit"),
    ],
)
def test_unknown_sale_units_are_refused(change: tuple[bytes, bytes], error: str) -> None:
    with pytest.raises(Unparsable, match=error):
        MetroAdapter().parse(URL, SUPERC.replace(*change))


def test_the_page_says_whether_the_product_is_sold_online() -> None:
    """Review testdrive S3: the page script has "const isAvailable = 1;"."""
    _info, reading = MetroAdapter().parse(URL, SUPERC)
    assert reading.in_stock is True
    page = SUPERC.replace(b"const isAvailable = 1;", b"const isAvailable = 0;")
    _info, reading = MetroAdapter().parse(URL, page)
    assert reading.in_stock is False


@pytest.mark.parametrize("title", ["chaque", "Chaque", "unit&#233;"])
def test_other_words_for_one_item_are_known(title: str) -> None:
    """Matching phase B13: a Metro cheddar priced "chaque"."""
    page = SUPERC.replace(b'<abbr title="Chacun">', f'<abbr title="{title}">'.encode())
    _info, reading = MetroAdapter().parse(URL, page)
    assert reading.shelf_price > 0


def test_unparsable() -> None:
    with pytest.raises(Unparsable):
        MetroAdapter().parse(URL, b"<html><title>Vous y etes presque</title></html>")


class FakeClient:
    def __init__(self, pages: list[bytes]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.clock = FakeClock()
        self.left = 10

    def budget_left(self, host: str) -> int:
        return self.left - len(self.calls)

    def get(self, spec: SourceSpec, url: str, **kwargs: Any) -> Response:
        self.calls.append(("GET", url, kwargs))
        return Response(url, 200, {}, self.pages.pop(0))  # ty: ignore[invalid-argument-type]

    def post(self, spec: SourceSpec, url: str, content: bytes, **kwargs: Any) -> Response:
        self.calls.append(("POST", url, kwargs))
        return Response(url, 200, {}, b"")  # ty: ignore[invalid-argument-type]


def _context(client: FakeClient) -> Any:
    conn = db.open_database(":memory:")
    source = SourceConfig("superc_atwater", True, adapter="metro", store_id="572")
    return SimpleNamespace(conn=conn, client=client, source=source, run_id=None)


def test_the_store_is_set_once_when_the_page_shows_another() -> None:
    other = SUPERC.replace(b"userStoreId = 572", b"userStoreId = 6171")
    client = FakeClient([other, SUPERC])
    adapter = MetroAdapter()
    context = _context(client)
    spec = adapter.spec_for(context.source)
    response = adapter.fetch(context, spec, URL)
    assert store_of(response.body) == "572"
    assert [call[0] for call in client.calls] == ["GET", "POST", "GET"]
    # Never conditional: a 304 would skip the store check (review m8 Q2).
    assert [call[2].get("conditional") for call in client.calls if call[0] == "GET"] == [
        False,
        False,
    ]
    post = client.calls[1]
    assert post[1] == "https://www.superc.ca/stores/my-store/572"
    assert post[2]["headers"]["X-Requested-With"] == "XMLHttpRequest"
    assert post[2]["headers"]["Referer"] == URL


def test_no_store_post_without_budget_for_the_page_after_it() -> None:
    """Politeness review m8 Q1: the POST and the second GET go together."""
    other = SUPERC.replace(b"userStoreId = 572", b"userStoreId = 6171")
    client = FakeClient([other])
    client.left = 2  # one used by the first GET, one left
    adapter = MetroAdapter()
    context = _context(client)
    with pytest.raises(BudgetExhausted):
        adapter.fetch(context, adapter.spec_for(context.source), URL)
    assert [call[0] for call in client.calls] == ["GET"]


def test_a_store_still_wrong_stops_the_source() -> None:
    other = SUPERC.replace(b"userStoreId = 572", b"userStoreId = 6171")
    client = FakeClient([other, other])
    adapter = MetroAdapter()
    context = _context(client)
    with pytest.raises(HostStopped, match="store 6171, not 572"):
        adapter.fetch(context, adapter.spec_for(context.source), URL)
    kinds = context.conn.execute("SELECT kind FROM incidents").fetchall()
    assert [row[0] for row in kinds] == ["wrong_store"]


def test_the_csrf_header_of_a_metro_page_is_sent() -> None:
    page = (REAL / "metro" / "search-lait-store51.html").read_bytes()
    client = FakeClient([page, page.replace(b"userStoreId = 51", b"userStoreId = 572")])
    adapter = MetroAdapter()
    context = _context(client)
    adapter.fetch(context, adapter.spec_for(context.source), URL)
    assert client.calls[1][2]["headers"]["X-CSRF-TOKEN"] == "00000000-0000-0000-0000-000000000000"
