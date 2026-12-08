"""probe --check-store: one request, and the store that the answer names (review m8 B1)."""

import json
import random
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock

from collect_prices import db, operations
from collect_prices.config import DEFAULT_BASKET_CSV, Config, NetworkConfig, SourceConfig
from collect_prices.errors import UsageError

REAL = Path(__file__).parent / "fixtures" / "real"
MAXI_PAGE = "https://www.maxi.ca/fr/lait-2/p/20137611_EA"
SUPERC_PAGE = "https://www.superc.ca/allees/x/p/056800511666"


def _run(
    tmp_path: Path, source: SourceConfig, product: str, answer: httpx.Response,
    store: str | None = None,
) -> tuple[list[str], list[httpx.Request]]:  # fmt: skip
    config = Config(
        tmp_path / "state", tmp_path / "state" / "db.sqlite", DEFAULT_BASKET_CSV,
        NetworkConfig(), sources={source.key: source}, timer_starts=(),
    )  # fmt: skip
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer

    env = operations.Environment(
        FakeClock(), random.Random(1), httpx.MockTransport(handler), hostname="pi"
    )
    lines = operations.run_check_store(config, env, source.key, product, store)
    conn = db.open_database(config.database)
    assert conn.execute("SELECT command, status FROM runs").fetchone()[:] == ("check-store", "ok")
    conn.close()
    return lines, sent


def test_pcexpress_prints_the_store_fields_and_the_price(tmp_path: Path) -> None:
    source = SourceConfig(
        "maxi_verdun", False, {"site_banner": "maxi", "api_key": "k"},
        adapter="pcexpress", store_id="8662",
    )  # fmt: skip
    body = (REAL / "maxi" / "pcx-product-20137611_EA-store8662.json").read_bytes()
    lines, sent = _run(tmp_path, source, MAXI_PAGE, httpx.Response(200, content=body), "1")
    assert len(sent) == 1
    assert "storeId=1&" in str(sent[0].url)  # the store of --store
    text = "\n".join(lines)
    assert "store asked 1" in text
    assert "answer store fields: none" in text
    assert "'value': 4.6" in text
    assert "store_id=1" in text


def test_iga_prints_the_store_of_the_hit(tmp_path: Path) -> None:
    source = SourceConfig(
        "iga_mullins", False, {"algolia_app_id": "A", "algolia_api_key": "k"},
        adapter="iga", store_id="8639",
    )  # fmt: skip
    hits = json.loads((REAL / "iga" / "algolia-search-lait-2-store8639.json").read_bytes())
    hit = hits["results"][0]["hits"][0]
    answer = httpx.Response(200, json={"results": [{"hits": [hit]}]})
    lines, sent = _run(tmp_path, source, hit["articleNumber"], answer)
    assert len(sent) == 1
    assert f"storeId=8639 objectID={hit['objectID']}" in "\n".join(lines)
    assert "recorded as:" in lines[-1]


def test_metro_prints_the_store_without_setting_it(tmp_path: Path) -> None:
    source = SourceConfig("superc_atwater", False, adapter="metro", store_id="6171")
    body = (REAL / "superc" / "product-056800511666-store572.html").read_bytes()
    lines, sent = _run(tmp_path, source, SUPERC_PAGE, httpx.Response(200, content=body))
    assert [request.method for request in sent] == ["GET"]  # no store POST
    assert "answer store: userStoreId=572" in lines
    assert lines[-1] == "refused: the page shows store 572, not 6171"


def test_an_unknown_source_is_a_usage_error(tmp_path: Path) -> None:
    source = SourceConfig("adonis", False, adapter="manual")
    with pytest.raises(UsageError, match="reads no website"):
        _run(tmp_path, source, "x", httpx.Response(200))
