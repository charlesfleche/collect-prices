"""The IGA adapter against real Algolia answers of 2026-12-07."""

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
from collect_prices.config import DEFAULT_BASKET_CSV, Config, NetworkConfig, SourceConfig
from collect_prices.http import site_group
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


def test_one_request_reads_a_batch(tmp_path: Path) -> None:
    """13.8: one POST for up to 20 products; the batch finishes their tasks."""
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
        NetworkConfig(), matches_dir=matches, timer_starts=(),
        sources={"iga_mullins": SourceConfig(
            "iga_mullins", True, OPTIONS, adapter="iga", store_id="8639")},
    )  # fmt: skip
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    conn.close()
    clock = FakeClock()
    web = FakeWeb(clock, {QUERIES: httpx.Response(200, json={"results": [{"hits": hits}]})})
    env = operations.Environment(clock, random.Random(1), web.transport, hostname="pi")
    operations.collect(replace(config), env)
    conn = db.open_database(config.database)
    purposes = conn.execute("SELECT purpose, count(*) FROM http_requests GROUP BY purpose")
    # One price request; then the discovery searches, 10 per run (politeness 10.4).
    assert dict(purposes.fetchall()) == {"price": 1, "search": 10}
    conn.close()
    candidates = tmp_path / "state" / "candidates" / "iga-iga-mullins.csv"
    assert "candidate" in candidates.read_text(encoding="utf-8")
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
