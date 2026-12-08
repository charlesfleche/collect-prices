"""The IGA adapter against real Algolia answers of 2026-12-07."""

import copy
import json
import random
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock, FakeWeb

from collect_prices import db, operations
from collect_prices.basket import load_basket
from collect_prices.config import (
    DEFAULT_BASKET_CSV,
    Config,
    DiscoveryConfig,
    NetworkConfig,
    SourceConfig,
)
from collect_prices.http import site_group
from collect_prices.http.clock import MONTREAL
from collect_prices.sources.base import Unparsable
from collect_prices.sources.iga import QUERIES, IgaAdapter, parse_hit

REAL = Path(__file__).parent / "fixtures" / "real" / "iga"
SEARCH = json.loads((REAL / "algolia-search-lait-2-store8639.json").read_bytes())
ARTICLE = json.loads((REAL / "algolia-article-675697-store8253.json").read_bytes())
HEADER = "item_id,url,source_product_id,product_name,confidence,accepted_by,accepted_at,note\n"
OPTIONS = {"algolia_app_id": "L0APUSIH50", "algolia_api_key": "k"}


def test_group_and_headers() -> None:
    adapter = IgaAdapter()
    assert {site_group(host) for host in adapter.hosts} == {"sobeys"}
    spec = adapter.spec_for(SourceConfig("iga", True, OPTIONS, store_id="8639"))
    assert dict(spec.headers)["x-algolia-api-key"] == "k"
    assert adapter.is_product_url("https://www.iga.ca/fr/produits/natrel-lait-2")


def test_real_hit_regular_price() -> None:
    hit = ARTICLE["results"][0]["hits"][0]
    info, reading = parse_hit(hit, datetime(2026, 12, 7, tzinfo=UTC))
    assert info.source_product_id == "675697"
    assert info.size_text == "150 g" and info.size is not None
    assert info.url is not None and info.url.startswith("https://www.iga.ca/fr/produits/")
    assert reading.shelf_price == Decimal("9.99") or reading.on_sale


def test_real_hit_with_a_sale() -> None:
    hit = next(h for h in SEARCH["results"][0]["hits"] if h["articleNumber"] == "213830")
    promotion = hit["promotions"][0]
    during = datetime.fromtimestamp(promotion["startDate"] + 86400, UTC)
    _info, reading = parse_hit(hit, during)
    assert reading.on_sale and reading.shelf_price == Decimal("11.49")
    assert reading.regular_price == Decimal("13.29")
    after = datetime.fromtimestamp(promotion["endDate"] + 86400, UTC)
    _info, reading = parse_hit(hit, after)
    assert not reading.on_sale and reading.shelf_price == Decimal("13.29")


def test_a_hit_of_another_store_is_refused() -> None:
    """Review m8 B1: the hit names its store; only the configured one is accepted."""
    hit = dict(SEARCH["results"][0]["hits"][0])
    now = datetime(2026, 12, 7, tzinfo=UTC)
    _info, reading = parse_hit(hit, now, "8639")
    assert reading.store_id == "8639"
    with pytest.raises(Unparsable, match="not of store 8639"):
        parse_hit(hit | {"storeId": "9999"}, now, "8639")
    with pytest.raises(Unparsable, match="not of store 8639"):
        parse_hit(hit | {"objectID": "577689_EA_9999"}, now, "8639")


def _hit(number: str) -> dict:
    """A copy of a real hit of the Mullins search, which a test can change."""
    return copy.deepcopy(
        next(h for h in SEARCH["results"][0]["hits"] if h["articleNumber"] == number)
    )


def test_an_employee_discount_is_ignored() -> None:
    """Review m8 S1: hit 576896 (Québon 2 % 4 L) has two employee discounts of 100.00."""
    hit = _hit("576896")
    now = datetime(2026, 12, 6, 15, tzinfo=UTC)
    _info, reading = parse_hit(hit, now)
    assert reading.shelf_price == Decimal("8.16") and not reading.on_sale
    assert reading.note is None and reading.member_price is None
    # Even without the card flag, a discount (type 18) is never a price.
    for promotion in hit["promotions"]:
        promotion["promotionReward"][0]["membershipLevelText"] = "N" * 16
    _info, reading = parse_hit(hit, now)
    assert reading.shelf_price == Decimal("8.16") and not reading.on_sale


def test_a_customer_price_is_a_sale_on_its_days_in_montreal() -> None:
    """Hit 515715: a Customer Price of 6.97 from 2026-11-26 to 2026-12-02 (UTC days)."""
    hit = _hit("515715")
    last_evening = datetime(2026, 12, 2, 23, 30, tzinfo=MONTREAL)  # 04:30 UTC, Dec 3
    _info, reading = parse_hit(hit, last_evening)
    assert reading.on_sale and reading.shelf_price == Decimal("6.97")
    assert reading.regular_price == Decimal("8.99")
    assert reading.note == "sale until 2026-12-02"
    day_before = datetime(2026, 11, 25, 20, tzinfo=MONTREAL)  # 01:00 UTC, Nov 26
    _info, reading = parse_hit(hit, day_before)
    assert not reading.on_sale


def test_card_prices_and_wrong_sales_are_never_the_shelf_price() -> None:
    hit = _hit("515715")
    during = datetime(2026, 11, 28, 12, tzinfo=MONTREAL)
    hit["promotions"][0]["loadToCardFlag"] = "Y"
    _info, reading = parse_hit(hit, during)
    assert reading.shelf_price == Decimal("8.99") and not reading.on_sale
    assert reading.member_price == Decimal("6.97")
    assert reading.note is not None and "card price 6.97" in reading.note
    hit["promotions"][0]["loadToCardFlag"] = "N"
    hit["promotions"][0]["promotionReward"][0]["value1Value20"][0]["value_1"] = "100.00"
    _info, reading = parse_hit(hit, during)
    assert reading.shelf_price == Decimal("8.99") and not reading.on_sale
    assert reading.note is not None and "not lower" in reading.note


@pytest.mark.parametrize(
    ("change", "error"),
    [({"uom": "LB"}, "unknown sale unit"), ({"priceQuantity": "2"}, "for 2 units")],
)
def test_unknown_units_are_refused(change: dict, error: str) -> None:
    """Review m8 S3: never a package price for a unit that the adapter does not know."""
    with pytest.raises(Unparsable, match=error):
        parse_hit(_hit("515715") | change, datetime(2026, 12, 6, tzinfo=UTC))


def test_a_size_not_understood_gives_a_reason() -> None:
    hit = _hit("515715") | {"itemAmountUnit": "PAQ"}
    info, reading = parse_hit(hit, datetime(2026, 12, 6, tzinfo=UTC))
    assert info.size is None
    assert reading.note is not None and "not understood" in reading.note


def test_one_request_reads_a_batch(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """13.8: one POST for up to 20 products; the batch finishes their tasks."""
    caplog.set_level("INFO")
    hits = SEARCH["results"][0]["hits"][:3]
    items = [row.split(",")[0] for row in
             DEFAULT_BASKET_CSV.read_text(encoding="utf-8").splitlines()[1:4]]  # fmt: skip
    matches = tmp_path / "matches"
    matches.mkdir()
    rows = [
        f"{item},https://www.iga.ca/fr/produits/{hit['pageSlug']},{hit['articleNumber']},,"
        "exact,me,2026-12-07,\n"
        for item, hit in zip(items, hits, strict=True)
    ]
    (matches / "iga_mullins.csv").write_text(HEADER + "".join(rows), encoding="utf-8")
    config = Config(
        tmp_path / "state", tmp_path / "state" / "db.sqlite", DEFAULT_BASKET_CSV,
        NetworkConfig(requests_per_hour=20), matches_dir=matches, timer_starts=(),
        sources={"iga_mullins": SourceConfig(
            "iga_mullins", True, OPTIONS, adapter="iga", store_id="8639")},
    )  # fmt: skip
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    conn.close()
    clock = FakeClock()
    web = FakeWeb(clock, {QUERIES: httpx.Response(200, json={"results": [{"hits": hits}]})})
    env = operations.Environment(clock, random.Random(1), web.transport, hostname="pi")
    operations.collect(replace(config, discovery=DiscoveryConfig(enabled=True)), env)
    conn = db.open_database(config.database)
    purposes = conn.execute("SELECT purpose, count(*) FROM http_requests GROUP BY purpose")
    # One price request; then, when enabled, the searches, 10 per run (politeness 10.4).
    assert dict(purposes.fetchall()) == {"price": 1, "search": 10}
    # Smoke test 1, B6: the Algolia queries are POST requests, in the table and the log.
    methods = conn.execute("SELECT DISTINCT method FROM http_requests").fetchall()
    assert [row[0] for row in methods] == ["POST"]
    assert "request method=POST host=" in caplog.text
    conn.close()
    conn = db.open_database(config.database)
    assert conn.execute("SELECT count(*) FROM match_candidates").fetchone()[0] > 0
    conn.close()
    body = json.loads(web.requests[0].content)["requests"][0]
    assert body["filters"].startswith("storeId:8639 AND (articleNumber:")
    assert body["hitsPerPage"] == 3
    conn = db.open_database(config.database)
    states = conn.execute("SELECT state, count(*) FROM tasks GROUP BY state").fetchall()
    assert [tuple(row) for row in states] == [("done", 3)]
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 3
    stores = conn.execute("SELECT DISTINCT store_id FROM observations").fetchall()
    assert [row[0] for row in stores] == ["8639"]


def test_missing_options() -> None:
    with pytest.raises(Exception, match="algolia"):
        IgaAdapter().spec_for(SourceConfig("iga", True, {}, store_id="8639"))
