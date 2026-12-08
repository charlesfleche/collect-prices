"""match search: the discovery searches (docs/politeness.md 10.4) with real answers."""

import random
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock, FakeWeb

from collect_prices import db, discovery, matching, operations
from collect_prices.basket import load_basket
from collect_prices.config import (
    DEFAULT_BASKET_CSV,
    Config,
    DiscoveryConfig,
    NetworkConfig,
    SourceConfig,
)
from collect_prices.sources import iga, metro, pcexpress

REAL = Path(__file__).parent / "fixtures" / "real"
IGA = SourceConfig(
    "iga_mullins", True, {"algolia_app_id": "A", "algolia_api_key": "k"},
    adapter="iga", banner="IGA", store_id="8639",
)  # fmt: skip


def test_real_search_answers() -> None:
    maxi = pcexpress.parse_search(
        (REAL / "maxi/pcx-search-lait-2-store8662.json").read_bytes(), "maxi"
    )
    assert len(maxi) == 24 and all(c.url.startswith("https://www.maxi.ca/fr/") for c in maxi)
    algolia = iga.parse_search((REAL / "iga/algolia-search-lait-2-store8639.json").read_bytes())
    assert len(algolia) == 20 and algolia[0].source_product_id == "213830"
    page = (REAL / "superc/search-lait-store572.html").read_bytes()
    tiles = metro.parse_search(page, "https://www.superc.ca")
    assert tiles and all("/p/" in c.url for c in tiles)
    assert len({c.source_product_id for c in tiles}) == len(tiles)


def _setup(tmp_path: Path) -> Config:
    config = Config(
        tmp_path / "state", tmp_path / "state" / "db.sqlite", DEFAULT_BASKET_CSV,
        NetworkConfig(requests_per_hour=20), sources={"iga_mullins": IGA},
        file=tmp_path / "config.toml",
    )  # fmt: skip
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    conn.close()
    return config


def test_the_discovery_budget_and_the_daily_cap(tmp_path: Path) -> None:
    config = _setup(tmp_path)
    clock = FakeClock()
    answer = (REAL / "iga/algolia-search-lait-2-store8639.json").read_bytes()
    web = FakeWeb(clock, {iga.QUERIES: httpx.Response(200, content=answer)})
    env = operations.Environment(clock, random.Random(1), web.transport)
    [(_key, first)] = operations.run_search(config, env, "iga_mullins")
    assert first.searched == 10 and first.stopped_by == "budget"  # 10 per run
    [(_key, second)] = operations.run_search(config, env, "iga_mullins")
    assert second.searched == 10  # 20 per day
    [(_key, third)] = operations.run_search(config, env, "iga_mullins")
    assert third.searched == 0
    assert len(web.requests) == 20
    clock.advance(86400)
    [(_key, fourth)] = operations.run_search(config, env, "iga_mullins")
    assert fourth.searched == 10  # a new day
    # Each item is searched once; a person can ask for one again.
    conn = db.open_database(config.database)
    done = conn.execute("SELECT count(*) FROM discovery_searches").fetchone()[0]
    assert done == 30
    terms = discovery.search_terms(IGA)
    for item, query in conn.execute("SELECT item_id, query FROM discovery_searches"):
        assert query == terms.get(item, query)  # the query of search_terms.csv (Q1)
    assert any(
        item in terms for item, _q in conn.execute("SELECT item_id, query FROM discovery_searches")
    )
    items = conn.execute("SELECT count(*) FROM basket_items WHERE active = 1").fetchone()[0]
    assert len(discovery.pending_items(conn, IGA)) == items - 30
    # The candidates are in the database, next to the item and its reference size.
    rows = matching.list_candidates(conn, config, "iga_mullins")
    assert len(rows) == 30 * 20
    first = rows[0]
    assert first["item"] and first["reference"] and first["product"] and first["url"]
    # Accept one: a match of the source; the others of the item stay open.
    done = matching.accept_candidate(conn, config, first["id"], clock.now(), by="charles")
    assert done.added and done.source == "iga_mullins"
    [match] = matching.list_matches(conn, "iga_mullins")
    assert (match["item_id"], match["accepted_by"]) == (first["item_id"], "charles")
    last = rows[-1]  # a candidate of another item
    assert matching.reject(conn, [last["id"]], clock.now()) == 1
    # Without --again, an item already searched is skipped (matching phase).
    [(_key, skipped)] = operations.run_search(config, env, "iga_mullins", {last["item_id"]})
    assert skipped.searched == 0
    # --again does not repeat a query of this ISO week (incident of 2026-12-08).
    [(_key, kept)] = operations.run_search(
        config, env, "iga_mullins", {last["item_id"]}, again=True
    )
    assert (kept.searched, kept.kept) == (0, [last["item_id"]])
    # In the next week, a new search of an item replaces its open candidates and
    # keeps the decisions.
    clock.advance(7 * 86400)
    [(_key, again)] = operations.run_search(
        config, env, "iga_mullins", {last["item_id"]}, again=True
    )
    assert again.searched == 1
    statuses = conn.execute(
        "SELECT status, count(*) FROM match_candidates WHERE item_id = ? GROUP BY status",
        (last["item_id"],),
    ).fetchall()
    assert dict(map(tuple, statuses)) == {"rejected": 1, "open": 19}
    # The item with an accepted match is not searched again.
    assert first["item_id"] not in dict(discovery.pending_items(conn, IGA))
    conn.close()


def test_the_price_run_comes_first(tmp_path: Path) -> None:
    """At 50 requests of the group today, discovery waits for the next day."""
    config = _setup(tmp_path)
    clock = FakeClock()
    conn = db.open_database(config.database)
    stamp = db.format_timestamp(clock.now())
    conn.executemany(
        """INSERT INTO http_requests (source, host, site_group, url, started_at, status)
           VALUES ('iga_wellington', 'l0apusih50-dsn.algolia.net', 'sobeys', 'x', ?, 200)""",
        [(stamp,)] * 50,
    )
    conn.close()
    web = FakeWeb(clock, {})
    env = operations.Environment(clock, random.Random(1), web.transport)
    [(_key, result)] = operations.run_search(config, env, "iga_mullins")
    assert result.searched == 0 and result.stopped_by == "budget"
    assert web.requests == []


def test_search_terms_of_the_banner_come_first(tmp_path: Path) -> None:
    """Review m8 Q1: one query per item, the banner's own row before a * row."""
    terms = discovery.search_terms(IGA)
    assert terms["milk_2pct"] == "lait 2 % partiellement écrémé 4 L"
    assert terms["green_beans_frozen"] == "haricots verts surgelés"
    metro = SourceConfig("metro_verdun", True, adapter="metro", banner="Metro")
    assert discovery.search_terms(metro)["milk_2pct"] != terms["milk_2pct"]
    assert discovery.search_terms(IGA, tmp_path / "none.csv") == {}


def test_collect_searches_only_when_discovery_is_enabled(tmp_path: Path, capsys) -> None:
    """Smoke test 1, B1: no search that nobody asked for."""
    config = _setup(tmp_path)
    clock = FakeClock()
    answer = (REAL / "iga/algolia-search-lait-2-store8639.json").read_bytes()
    web = FakeWeb(clock, {iga.QUERIES: httpx.Response(200, content=answer)})
    env = operations.Environment(clock, random.Random(1), web.transport)
    operations.collect(config, env, dry_run=True)
    assert "discovery: off" in capsys.readouterr().out
    operations.collect(config, env)
    assert web.requests == []
    config = replace(config, discovery=DiscoveryConfig(enabled=True, searches_per_run=3))
    operations.collect(config, env, dry_run=True)
    assert "discovery iga_mullins: up to 3 searches" in capsys.readouterr().out
    operations.collect(config, env)
    assert len(web.requests) == 3


def test_a_query_of_this_week_is_answered_from_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Politeness 10.4 after the incident of 2026-12-08: two items with the same query
    cost one search; the second gets the stored candidates."""
    config = _setup(tmp_path)
    clock = FakeClock()
    answer = (REAL / "iga/algolia-search-lait-2-store8639.json").read_bytes()
    web = FakeWeb(clock, {iga.QUERIES: httpx.Response(200, content=answer)})
    env = operations.Environment(clock, random.Random(1), web.transport)
    monkeypatch.setattr(discovery, "search_terms", lambda source: {})  # the French names
    conn = db.open_database(config.database)
    first, second = [
        item
        for (item,) in conn.execute(
            "SELECT item_id FROM basket_items WHERE active = 1 ORDER BY item_id LIMIT 2"
        )
    ]
    [(_key, done)] = operations.run_search(config, env, "iga_mullins", {first})
    assert done.searched == 1
    query = conn.execute("SELECT query FROM discovery_searches").fetchone()[0]
    conn.execute("UPDATE basket_items SET name_fr = ? WHERE item_id = ?", (query, second))
    conn.commit()
    [(_key, reused)] = operations.run_search(config, env, "iga_mullins", {second})
    assert (reused.searched, reused.reused) == (0, 1)
    assert len(web.requests) == 1
    count = "SELECT count(*) FROM match_candidates WHERE item_id = ?"
    assert conn.execute(count, (second,)).fetchone()[0] == 20
    assert conn.execute(count, (first,)).fetchone()[0] == 20
    conn.close()
