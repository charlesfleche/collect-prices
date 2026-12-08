"""The PC Express adapter (Maxi and Provigo) against real API answers of 2026-12-06."""

import json
import random
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock

from collect_prices import db, operations
from collect_prices.basket import load_basket
from collect_prices.config import (
    DEFAULT_BASKET_CSV,
    Config,
    ConfigError,
    NetworkConfig,
    SourceConfig,
)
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


def test_a_piece_priced_by_weight_is_read_per_kilogram() -> None:
    """Matching phase B12: Maxi bananas 20175355001_KG. The answer is built from the
    milk fixture with the fields of a weighted product; replace it with the real
    answer when one is saved."""
    data = _real()
    data["code"] = "20175355001_KG"
    data["packageSize"] = None
    data["averageWeight"] = "0.18 kg"
    data["pricingUnits"] = {"type": "SOLD_BY_EACH_PRICED_BY_WEIGHT", "unit": "kg",
                            "weighted": True}  # fmt: skip
    offer = data["offers"][0]
    offer["price"] = {"value": 0.31, "unit": "ch", "quantity": 1, "type": "REGULAR"}
    offer["comparisonPrices"] = [
        {"value": 0.79, "unit": "lb", "quantity": 1, "type": "REGULAR"},
        {"value": 1.74, "unit": "kg", "quantity": 1, "type": "REGULAR"},
    ]
    info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert (info.size_text, reading.shelf_price) == ("1 kg", Decimal("1.74"))
    assert reading.note == "sold by weight: about 0.31 $ a piece of about 0.18 kg"
    offer["comparisonPrices"] = [{"value": 0.79, "unit": "lb", "quantity": 1}]
    _info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert reading.shelf_price == Decimal("1.74")  # 0.79 $ / 453.59 g
    offer["comparisonPrices"] = []
    with pytest.raises(Unparsable, match="price per mass"):
        ADAPTER.parse(PAGE, json.dumps(data).encode())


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


def test_a_multi_buy_offer_is_recorded() -> None:
    """Review testdrive S5: the Provigo cheddar, 6.79 $ or "6,00 $ MIN 2". Built from
    the milk answer with the fields that the review read in the raw answer."""
    data = _real()
    offer = data["offers"][0]
    offer["price"] = {"value": 6.79, "unit": "ch", "quantity": 1, "type": "REGULAR",
                      "expiryDate": "9999-12-31T00:00"}  # fmt: skip
    offer["dealPrice"] = 6.0
    offer["badges"]["dealBadge"] = {"type": "MULTI", "text": "6,00 $ MIN 2",
                                    "name": "ACHAT MULTIPLE"}  # fmt: skip
    offer["promotions"] = [{"type": "DEAL"}]
    _info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert reading.shelf_price == Decimal("6.79") and not reading.on_sale
    assert reading.multibuy is not None
    assert (reading.multibuy.count, reading.multibuy.total) == (2, Decimal("12.00"))
    assert reading.multibuy_text == "2 for 12.00 $ (6,00 $ MIN 2)"
    offer["badges"]["dealBadge"] = {"text": "PRIX SPÉCIAL"}
    _info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert reading.multibuy is None and reading.note is not None
    assert "deal price 6.0 $ (PRIX SPÉCIAL)" in reading.note


def test_the_end_of_a_sale_is_noted() -> None:
    """Review testdrive S5: the Maxi oats on sale until 2026-12-09."""
    data = _real()
    data["offers"][0]["price"] = {"value": 2.98, "unit": "ch", "quantity": 1,
                                  "type": "SPECIAL", "expiryDate": "2026-12-09T00:00"}  # fmt: skip
    _info, reading = ADAPTER.parse(PAGE, json.dumps(data).encode())
    assert reading.on_sale and reading.note is not None
    assert "sale until 2026-12-09" in reading.note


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


HEADER = "item_id,url,source_product_id,product_name,confidence,accepted_by,accepted_at,note\n"


def _collect_with(tmp_path: Path, answer: httpx.Response | None) -> tuple[sqlite3.Connection, list]:
    """Three Maxi matches; the API answers 404 for the first product, ``answer`` for
    the others (smoke test 1, B10)."""
    items = [row.split(",")[0] for row in
             DEFAULT_BASKET_CSV.read_text(encoding="utf-8").splitlines()[1:4]]  # fmt: skip
    matches = tmp_path / "matches"
    matches.mkdir()
    codes = ["20000001_EA", "20000002_EA", "20000003_EA"]
    rows = [f"{item},https://www.maxi.ca/fr/x/p/{code},{code},,exact,me,2026-12-07,\n"
            for item, code in zip(items, codes, strict=True)]  # fmt: skip
    (matches / "maxi_verdun.csv").write_text(HEADER + "".join(rows), encoding="utf-8")
    config = Config(
        tmp_path / "state", tmp_path / "state" / "db.sqlite", DEFAULT_BASKET_CSV,
        NetworkConfig(), matches_dir=matches, timer_starts=(), sources={MAXI.key: MAXI},
    )  # fmt: skip
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    conn.close()
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        if request.url.path.endswith(codes[0]) or answer is None:
            return httpx.Response(404, json={"errors": [{"message": "not found"}]})
        return answer

    env = operations.Environment(
        FakeClock(), random.Random(1), httpx.MockTransport(handler), hostname="pi"
    )
    operations.collect(config, env)
    return db.open_database(config.database), sent


def test_every_product_gone_is_a_wrong_store(tmp_path: Path) -> None:
    conn, sent = _collect_with(tmp_path, None)
    assert len(sent) == 2  # the first product, then one other: not 3 or 83
    kinds = [row[0] for row in conn.execute("SELECT kind FROM incidents")]
    assert kinds == ["wrong_store"]
    states = dict(conn.execute("SELECT state, count(*) FROM tasks GROUP BY state").fetchall())
    assert states == {"pending": 3}  # nothing marked gone
    conn.close()


def test_one_gone_product_at_a_good_store_stays_gone(tmp_path: Path) -> None:
    body = (REAL / "maxi" / "pcx-product-20021564_EA-store8662.json").read_bytes()
    conn, sent = _collect_with(tmp_path, httpx.Response(200, content=body))
    # The fake answer is another product ("identity"), but no wrong store.
    assert "wrong_store" not in [row[0] for row in conn.execute("SELECT kind FROM incidents")]
    assert len(sent) == 4  # one more request, once per run, at the first 404
    states = dict(conn.execute("SELECT state, count(*) FROM tasks GROUP BY state").fetchall())
    assert states == {"gone": 3}  # one 404, two "identity" (the fake answer)
    conn.close()
