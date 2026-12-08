"""probe --check-store: one request, and the store that the answer names (review m8 B1)."""

import json
import random
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock, FakeWeb, robots

from collect_prices import db, matching, operations, storecheck
from collect_prices.basket import load_basket
from collect_prices.config import DEFAULT_BASKET_CSV, Config, NetworkConfig, SourceConfig
from collect_prices.errors import UsageError
from collect_prices.sources.iga import QUERIES
from collect_prices.sources.metro import MetroAdapter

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


APPLE_SHORT = "https://www.metro.ca/epicerie-en-ligne/allees/fruits-et-legumes/pomme/p/4139"
APPLE = "https://www.metro.ca/epicerie-en-ligne/allees/fruits-et-legumes/pommegrannysmith/p/4139"


def _accept(
    tmp_path: Path, source: SourceConfig, routes: dict, product: tuple[str, str, str], *,
    product_id: str | None = None, answer: bool = True,
) -> tuple[matching.Accepted | None, FakeWeb, Config]:  # fmt: skip
    config = Config(
        tmp_path / "state", tmp_path / "state" / "db.sqlite", DEFAULT_BASKET_CSV,
        NetworkConfig(), sources={source.key: source}, timer_starts=(),
    )  # fmt: skip
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    conn.close()
    clock = FakeClock()
    web = FakeWeb(clock, routes)
    env = operations.Environment(clock, random.Random(1), web.transport, hostname="pi")
    shown: list[storecheck.Checked] = []

    def confirm(checked: storecheck.Checked) -> bool:
        shown.append(checked)
        return answer

    done = operations.run_accept(
        config, env, confirm=confirm, product=product, product_id=product_id, by="me"
    )
    return done, web, config


def test_accept_keeps_the_url_at_the_end_of_a_redirect(tmp_path: Path) -> None:
    """Smoke test 1, B2, B3: a Metro tile link redirects to the product's own slug."""
    source = SourceConfig("metro_verdun", False, adapter="metro", store_id="51")
    body = (REAL / "metro" / "product-4139-weighted-apple-store51.html").read_bytes()
    routes = {
        "https://www.metro.ca/robots.txt": robots(),
        APPLE_SHORT: httpx.Response(301, headers={"location": APPLE}),
        APPLE: httpx.Response(200, headers={"content-type": "text/html"}, content=body),
    }
    done, web, config = _accept(tmp_path, source, routes, ("apples_fresh", source.key, APPLE_SHORT))
    assert done is not None and done.added
    conn = db.open_database(config.database)
    [match] = matching.list_matches(conn, source.key)
    assert match["url"] == APPLE
    assert match["product"] == "Pomme"
    conn.close()
    # A person who says no accepts nothing; the request was still made.
    requests = len(web.requests)
    done, web, _config = _accept(
        tmp_path / "no", source, routes, ("apples_fresh", source.key, APPLE_SHORT), answer=False
    )
    assert done is None and len(web.requests) == requests


def test_accept_refuses_a_redirect_to_another_product(tmp_path: Path) -> None:
    source = SourceConfig("metro_verdun", False, adapter="metro", store_id="51")
    other = APPLE.replace("/p/4139", "/p/9999")
    routes = {
        "https://www.metro.ca/robots.txt": robots(),
        APPLE_SHORT: httpx.Response(301, headers={"location": other}),
        other: httpx.Response(
            200, content=(REAL / "metro" / "product-4139-weighted-apple-store51.html").read_bytes()
        ),
    }
    with pytest.raises(UsageError, match="moves to another page"):
        _accept(tmp_path, source, routes, ("apples_fresh", source.key, APPLE_SHORT))


def test_accept_refuses_a_product_that_the_store_does_not_sell(tmp_path: Path) -> None:
    """Smoke test 1, B8: a wrong IGA article number is refused, not accepted."""
    source = SourceConfig(
        "iga_mullins", False, {"algolia_app_id": "A", "algolia_api_key": "k"},
        adapter="iga", store_id="8639",
    )  # fmt: skip
    routes = {QUERIES: httpx.Response(200, json={"results": [{"hits": []}]})}
    url = "https://www.iga.ca/fr/produits/x"
    with pytest.raises(UsageError, match="not sold at store 8639"):
        _accept(tmp_path, source, routes, ("milk_2pct", source.key, url), product_id="1449028")


def test_a_recent_candidate_is_accepted_without_a_request(tmp_path: Path) -> None:
    """Politeness 10.4 after the incident of 2026-12-08: a candidate from a search
    of less than 7 days is accepted from the stored result. An older one is read."""
    source = SourceConfig(
        "iga_mullins", False, {"algolia_app_id": "A", "algolia_api_key": "k"},
        adapter="iga", banner="IGA", store_id="8639",
    )  # fmt: skip
    config = Config(
        tmp_path / "state", tmp_path / "state" / "db.sqlite", DEFAULT_BASKET_CSV,
        NetworkConfig(), sources={source.key: source}, timer_starts=(),
    )  # fmt: skip
    clock = FakeClock()
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    ids = [
        conn.execute(
            """INSERT INTO match_candidates (source, banner, item_id, query,
                 source_product_id, name, url, price_text, found_at)
               VALUES (?, 'iga-iga', ?, 'lait', ?, 'Lait 2 %', ?, '4,99 $', ?) RETURNING id""",
            (source.key, item, f"14{n}", f"https://www.iga.ca/fr/produits/lait-14{n}",
             db.format_timestamp(clock.now())),
        ).fetchone()[0]
        for n, item in enumerate(("milk_2pct", "broccoli_frozen"))
    ]  # fmt: skip
    conn.commit()
    web = FakeWeb(clock, {QUERIES: httpx.Response(200, json={"results": [{"hits": []}]})})
    env = operations.Environment(clock, random.Random(1), web.transport, hostname="pi")
    shown: list[storecheck.Checked] = []

    def confirm(checked: storecheck.Checked) -> bool:
        shown.append(checked)
        return True

    clock.advance(6 * 86400)
    done = operations.run_accept(config, env, confirm=confirm, candidate=ids[0], by="me")
    assert done is not None and done.added
    assert web.requests == [] and shown[0].reading is None
    assert shown[0].price_text == "4,99 $"
    clock.advance(2 * 86400)  # the second candidate is now 8 days old: read at the store
    with pytest.raises(UsageError, match="not sold at store 8639"):
        operations.run_accept(config, env, confirm=confirm, candidate=ids[1], by="me")
    assert len(web.requests) == 1
    conn.close()


def test_accept_keeps_the_price_it_read(tmp_path: Path) -> None:
    """Review testdrive S1: the read of match accept is an observation, and the task
    of the week is done, so the collect does not read the product again."""
    source = SourceConfig("metro_verdun", False, adapter="metro", store_id="51")
    body = (REAL / "metro" / "product-4139-weighted-apple-store51.html").read_bytes()
    routes = {
        "https://www.metro.ca/robots.txt": robots(),
        APPLE: httpx.Response(200, headers={"content-type": "text/html"}, content=body),
    }
    done, _web, config = _accept(tmp_path, source, routes, ("apples_fresh", source.key, APPLE))
    assert done is not None
    conn = db.open_database(config.database)
    [obs] = conn.execute(
        """SELECT o.shelf_price_cents, o.store_id, r.command FROM observations o
           JOIN runs r ON r.id = o.run_id"""
    ).fetchall()
    assert obs["store_id"] == "51" and obs["command"] == "match-accept"
    assert obs["shelf_price_cents"] > 0
    [task] = conn.execute("SELECT state, url, iso_week FROM tasks").fetchall()
    assert (task["state"], task["url"], task["iso_week"]) == ("done", APPLE, "2026-W50")
    conn.close()


def test_accept_keeps_no_price_of_another_store(tmp_path: Path) -> None:
    body = (REAL / "metro" / "product-4139-weighted-apple-store51.html").read_bytes()
    info, reading = MetroAdapter().parse(APPLE, body)
    assert reading.store_id == "51"
    checked = storecheck.Checked(APPLE, info, reading, run_id=1, read_at=FakeClock().now())
    source = SourceConfig("metro_verdun", False, adapter="metro", store_id="99")
    conn = db.open_database(tmp_path / "db.sqlite")
    assert not operations._keep_reading(conn, source, checked)
    conn.close()
