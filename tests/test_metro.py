"""Metro and Super C against real pages of 2026-12-07 (tests/fixtures/real/)."""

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
