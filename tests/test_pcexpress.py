"""The PC Express adapter (Maxi and Provigo) against real API answers of 2026-12-06."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from collect_prices.config import ConfigError, SourceConfig
from collect_prices.http import site_group
from collect_prices.sources import ADAPTERS
from collect_prices.sources.base import Unparsable
from collect_prices.sources.pcexpress import PcExpressAdapter, store_evidence

REAL = Path(__file__).parent / "fixtures" / "real"
ADAPTER = PcExpressAdapter()
MAXI = SourceConfig(
    "maxi_verdun", True, {"site_banner": "maxi", "api_key": "k3y"},
    adapter="pcexpress", store_id="8662",
)  # fmt: skip
PAGE = "https://www.maxi.ca/fr/lait-2/p/20137611_EA"


def test_registered_and_in_the_loblaw_group() -> None:
    assert ADAPTERS["pcexpress"] is not None
    assert {site_group(host) for host in ADAPTER.hosts} == {"loblaw"}


def test_page_url_and_headers() -> None:
    url = ADAPTER.page_url(MAXI, PAGE, datetime(2026, 12, 6, 15, tzinfo=UTC))
    assert url == (
        "https://api.pcexpress.ca/pcx-bff/api/v1/products/20137611_EA?lang=fr&date=06122026"
        "&pickupType=STORE&storeId=8662&banner=maxi"
    )
    headers = dict(ADAPTER.spec_for(MAXI).headers)
    assert headers["x-apikey"] == "k3y" and headers["Site-Banner"] == "maxi"
    assert headers["Origin"] == "https://www.maxi.ca"
    assert "User-Agent" not in headers  # the neutral one of the client (3.2)
    assert ADAPTER.is_product_url(PAGE)
    assert ADAPTER.product_id_from_url(PAGE) == "20137611_EA"


@pytest.mark.parametrize("banner", ["maxi", "provigo"])
def test_real_product_answer(banner: str) -> None:
    store = "8662" if banner == "maxi" else "8807"
    path = REAL / banner / f"pcx-product-20137611_EA-store{store}.json"
    source = SourceConfig("s", True, {"site_banner": banner, "api_key": "k"}, store_id=store)
    info, reading = ADAPTER.parse_page(source, "https://api.pcexpress.ca/x", path.read_bytes())
    assert info.source_product_id == "20137611_EA"
    assert info.name == "Lait 2 %" and info.brand == "QUÉBON"
    assert info.size_text == "2 l" and info.size is not None
    assert info.url == f"https://www.{banner}.ca/fr/p/20137611_EA"
    assert reading.shelf_price == Decimal("4.6")
    assert not reading.on_sale and reading.regular_price is None
    assert reading.in_stock
    assert reading.store_id == store  # the store of the request (review m8 B1)


def test_an_answer_that_names_another_store_is_refused() -> None:
    data = json.loads((REAL / "maxi" / "pcx-product-20137611_EA-store8662.json").read_bytes())
    assert store_evidence(data) == {}  # the real answers name no store
    data["offers"][0]["storeId"] = "1234"
    assert store_evidence(data) == {".offers[0].storeId": "1234"}
    with pytest.raises(Unparsable, match="another store than 8662"):
        ADAPTER.parse_page(MAXI, PAGE, json.dumps(data).encode())
    data["offers"][0]["storeId"] = "8662"
    _info, reading = ADAPTER.parse_page(MAXI, PAGE, json.dumps(data).encode())
    assert reading.store_id == "8662"


def test_sale_and_sold_by_weight() -> None:
    data = json.loads((REAL / "maxi" / "pcx-product-20137611_EA-store8662.json").read_bytes())
    offer = data["offers"][0]
    offer["price"] = {"value": 9.0, "unit": "ch", "type": "SPECIAL"}
    offer["wasPrice"] = {"value": 9.55, "type": "WAS"}
    _info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert reading.on_sale and reading.regular_price == Decimal("9.55")
    offer["price"] = {"value": 2.18, "unit": "kg", "type": "REGULAR"}
    info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert info.size_text == "1 kg" and reading.note is not None


def _real() -> dict:
    return json.loads((REAL / "maxi" / "pcx-product-20137611_EA-store8662.json").read_bytes())


def test_the_unit_price_that_the_website_shows_is_recorded() -> None:
    _info, reading = ADAPTER.parse(PAGE, json.dumps(_real()).encode())
    assert reading.unit_price_text == "0.23 $ /100 ml"  # 4.60 $ for 2 L
    assert reading.unit_price is not None and reading.unit_price.price == Decimal("0.23")
    assert reading.note is None
    data = _real()
    data["packageSize"] = "4 l"
    _info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert reading.note is not None and "check the size" in reading.note


@pytest.mark.parametrize(
    ("change", "error"),
    [({"unit": "lb"}, "unknown unit"), ({"quantity": 2}, "for 2 ch")],
)
def test_unknown_price_units_are_refused(change: dict, error: str) -> None:
    """Review m8 S3: a price per pound is never read as the price of the package."""
    data = _real()
    data["offers"][0]["price"] |= change
    with pytest.raises(Unparsable, match=error):
        ADAPTER.parse(PAGE, json.dumps(data).encode())


def test_member_price_and_deposit_are_kept_apart() -> None:
    data = _real()
    data["offers"][0]["memberOnlyPrice"] = {"value": 3.99, "type": "MEMBER"}
    data["offers"][0]["deposit"] = {"value": 0.10}
    _info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert reading.shelf_price == Decimal("4.6") and not reading.on_sale
    assert reading.member_price == Decimal("3.99")
    assert reading.deposit == Decimal("0.10")
    assert reading.note == "member price 3.99 $; deposit 0.1 $ not included"


@pytest.mark.parametrize("body", [b"{}", b"not json", b'{"offers": []}'])
def test_unparsable(body: bytes) -> None:
    with pytest.raises(Unparsable):
        ADAPTER.parse(PAGE, body)


def test_options_are_checked() -> None:
    with pytest.raises(ConfigError, match="api_key"):
        ADAPTER.spec_for(SourceConfig("m", True, {"site_banner": "maxi"}, store_id="1"))
    with pytest.raises(ConfigError, match="site_banner"):
        ADAPTER.spec_for(SourceConfig("m", True, {"api_key": "k"}, store_id="1"))
