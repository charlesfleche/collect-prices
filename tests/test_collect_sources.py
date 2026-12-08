"""collect with the real Avril adapter, a matches file and synthetic pages."""

import random
import sqlite3
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock, FakeWeb, robots

from collect_prices import dataset, db, matching, operations
from collect_prices.basket import load_basket
from collect_prices.config import DEFAULT_BASKET_CSV, Config, NetworkConfig, SourceConfig

FIXTURES = Path(__file__).parent / "fixtures" / "avril"
MILK = "https://avril.ca/fr/lait-2-4-l-200111-1.html"
HEADER = "item_id,url,source_product_id,product_name,confidence,accepted_by,accepted_at,note\n"
NETWORK = NetworkConfig()


def page(name: str, **headers: str) -> httpx.Response:
    body = (FIXTURES / f"{name}.html").read_bytes()
    return httpx.Response(200, content=body, headers={"content-type": "text/html", **headers})


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def web(clock: FakeClock) -> FakeWeb:
    return FakeWeb(clock, {"https://avril.ca/robots.txt": robots(), MILK: page("jsonld")})


@pytest.fixture
def config(tmp_path: Path) -> Config:
    matches_dir = tmp_path / "matches"
    matches_dir.mkdir()
    (matches_dir / "avril.csv").write_text(
        HEADER + f"milk_2pct,{MILK},,,exact,charles,2026-12-06,\n", encoding="utf-8"
    )
    config = Config(
        tmp_path / "state",
        tmp_path / "state" / "db.sqlite",
        DEFAULT_BASKET_CSV,
        NETWORK,
        sources={"avril": SourceConfig("avril", True, banner="Avril")},
        matches_dir=matches_dir,
    )
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    conn.close()
    return config


@pytest.fixture
def env(clock: FakeClock, web: FakeWeb) -> operations.Environment:
    return operations.Environment(clock, random.Random(3), web.transport)


def connect(config: Config) -> sqlite3.Connection:
    return db.open_database(config.database)


def test_collect_records_an_observation(config: Config, env: operations.Environment) -> None:
    assert operations.collect(config, env) == 1
    conn = connect(config)
    obs = conn.execute("SELECT * FROM observations").fetchone()
    assert obs["shelf_price_cents"] == 649
    assert (obs["size_text"], obs["size_amount"], obs["size_unit"]) == ("4 l", "4000", "ml")
    assert (obs["normalized_price_cents"], obs["normalization_unit"]) == (162, "L")
    assert obs["in_stock"] == 1
    product = conn.execute("SELECT * FROM products").fetchone()
    assert (product["source_product_id"], product["name"]) == ("200111-1", "Lait 2 % 4 L")
    source = conn.execute("SELECT key, banner FROM sources").fetchone()
    assert tuple(source) == ("avril", "Avril")
    run = conn.execute("SELECT status, observations_count FROM runs").fetchone()
    assert tuple(run) == ("ok", 1)


def test_304_copies_the_last_reading(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    web.routes[MILK] = page("jsonld", etag='"v1"')
    operations.collect(config, env)
    web.routes[MILK] = httpx.Response(304)
    clock.advance(7 * 86400)
    operations.collect(config, env)
    assert web.requests[-1].headers["if-none-match"] == '"v1"'
    conn = connect(config)
    rows = conn.execute(
        "SELECT not_modified, shelf_price_cents FROM observations ORDER BY observed_at"
    ).fetchall()
    assert [tuple(row) for row in rows] == [(0, 649), (1, 649)]
    assert conn.execute("SELECT state FROM tasks ORDER BY id DESC").fetchone()[0] == (
        "not_modified"
    )


def test_a_page_that_did_not_parse_keeps_no_validators(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    """Review m3 S3: a 304 after an unparsable page must not copy an older reading."""
    web.routes[MILK] = page("jsonld", etag='"v1"')
    operations.collect(config, env)
    # Week 2: a new price and layout that the parser refuses.
    web.routes[MILK] = httpx.Response(200, content=b"<html>new</html>", headers={"etag": '"v2"'})
    clock.advance(7 * 86400)
    operations.collect(config, env)
    # Week 3: the request still carries the validators of week 1, so the site
    # answers in full (a real site sends 200, because v2 is not v1).
    web.routes[MILK] = page("jsonld", etag='"v2"')
    clock.advance(7 * 86400)
    operations.collect(config, env)
    assert web.requests[-1].headers["if-none-match"] == '"v1"'
    conn = connect(config)
    rows = conn.execute("SELECT not_modified FROM observations ORDER BY observed_at")
    assert [row[0] for row in rows] == [0, 0]
    etag = conn.execute("SELECT etag FROM url_validators").fetchone()[0]
    assert etag == '"v2"'


def test_gone_two_weeks_in_a_row_records_an_incident(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    web.routes[MILK] = httpx.Response(404)
    operations.collect(config, env)
    conn = connect(config)
    assert conn.execute("SELECT count(*) FROM incidents").fetchone()[0] == 0
    clock.advance(7 * 86400)
    operations.collect(config, env)
    incident = conn.execute("SELECT kind, status, url FROM incidents").fetchone()
    assert tuple(incident) == ("gone", 404, MILK)
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 0
    # A third week: the incident is still open, so no second one (N4).
    clock.advance(7 * 86400)
    operations.collect(config, env)
    assert conn.execute("SELECT count(*) FROM incidents").fetchone()[0] == 1


def redirect(to: str) -> httpx.Response:
    return httpx.Response(301, headers={"location": to})


def kinds(conn: sqlite3.Connection) -> list[tuple]:
    return [tuple(r) for r in conn.execute("SELECT kind, signature FROM incidents ORDER BY id")]


def test_a_redirect_to_a_category_page_is_a_moved_product(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    """Review m3 S5: a retired product is not a block and not an unparsable page."""
    category = "https://avril.ca/fr/produits-laitiers.html?cat=3"
    web.routes[MILK] = redirect(category)
    web.routes[category] = page("category")
    operations.collect(config, env)
    conn = connect(config)
    task = conn.execute("SELECT state, reason FROM tasks").fetchone()
    assert tuple(task) == ("gone", f"moved to {category}")
    assert kinds(conn) == [("moved", f"moved to {category}")]
    assert (
        conn.execute("SELECT count(*) FROM source_state WHERE unparsable_in_row > 0").fetchone()[0]
        == 0
    )
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 0


def test_a_redirect_to_another_product_records_nothing(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    other = "https://avril.ca/fr/lait-1-4-l-200222-1.html"
    web.routes[MILK] = redirect(other)
    web.routes[other] = page("jsonld")
    operations.collect(config, env)
    conn = connect(config)
    assert conn.execute("SELECT state FROM tasks").fetchone()[0] == "gone"
    assert kinds(conn) == [("moved", f"moved to {other}")]
    assert conn.execute("SELECT name FROM products").fetchone()[0] != "Lait 2 % 4 L"
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 0


def test_a_renamed_slug_of_the_same_product_is_read(
    config: Config, env: operations.Environment, web: FakeWeb, caplog: pytest.LogCaptureFixture,
    clock: FakeClock,
) -> None:  # fmt: skip
    renamed = "https://avril.ca/fr/lait-partiellement-ecreme-2-4-l-200111-1.html"
    web.routes[MILK] = redirect(renamed)
    web.routes[renamed] = page("jsonld")
    operations.collect(config, env)
    conn = connect(config)
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 1
    # Politeness 10.1: the match keeps the new URL, with no warning (smoke test 1, B2).
    assert conn.execute("SELECT url FROM products").fetchone()[0] == renamed
    assert not [r for r in caplog.records if r.levelname == "WARNING" and "renamed" in r.message]
    conn.close()
    clock.advance(7 * 86400)
    before = len(web.urls())
    operations.collect(config, env)
    assert web.urls()[before:].count(MILK) == 0  # next week asks the new URL directly


def test_a_page_of_another_product_at_the_same_url_records_nothing(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    body = (FIXTURES / "jsonld.html").read_bytes().replace(b"200111-1", b"200333-1")
    web.routes[MILK] = httpx.Response(200, content=body, headers={"content-type": "text/html"})
    operations.collect(config, env)
    conn = connect(config)
    assert conn.execute("SELECT state FROM tasks").fetchone()[0] == "gone"
    assert kinds(conn) == [("identity", "page of product 200333-1, match is 200111-1")]
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 0


def test_many_gone_pages_stop_the_source_for_the_run(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    """Politeness review m3 Q1: a site that changed its URLs costs 5 requests, not 61."""
    lines = [HEADER]
    items = ["milk_2pct", "tofu", "eggs_fresh", "carrots_fresh", "celery_fresh", "onions_fresh",
             "cabbage_fresh"]  # fmt: skip
    for n, item in enumerate(items):
        url = f"https://avril.ca/fr/p-{n}0000-1.html"
        web.routes[url] = httpx.Response(404)
        lines.append(f"{item},{url},,,exact,me,2026-12-06,\n")
    (config.matches_dir / "avril.csv").write_text("".join(lines), encoding="utf-8")
    config = replace(config, timer_starts=())  # the last run of the week: all tasks
    operations.collect(config, env)
    gone_requests = [u for u in web.urls() if "/p-" in u]
    assert len(gone_requests) == 5
    conn = connect(config)
    assert kinds(conn) == [("many_gone", "5 product pages gone in a row")]


def test_unparsable_page_fails_the_task_and_counts(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    web.routes[MILK] = page("category")
    operations.collect(config, env)
    conn = connect(config)
    assert conn.execute("SELECT unparsable_in_row FROM source_state").fetchone()[0] == 1
    task = conn.execute("SELECT state, reason FROM tasks").fetchone()
    # Not again this week: the same page would not parse (smoke test 1, B5).
    assert task["state"] == "failed"
    assert "unparsable" in task["reason"]
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM runs").fetchone()[0] == "partial"
    # One open incident for the quality page (smoke test 1, B4), not one per run.
    rows = conn.execute("SELECT kind, url, raw_path FROM incidents").fetchall()
    assert [(row["kind"], row["url"]) for row in rows] == [("unparsable", MILK)]
    assert rows[0]["raw_path"]
    conn.close()
    requests = len(web.urls())
    operations.collect(config, env)
    assert len(web.urls()) == requests  # the failed task waits for next week


def test_removed_match_leaves_the_list(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    (config.matches_dir / "avril.csv").write_text(HEADER, encoding="utf-8")
    operations.collect(config, env)
    assert web.urls() == []  # no match: no request, not even robots.txt
    conn = connect(config)
    assert conn.execute("SELECT count(*) FROM item_matches").fetchone()[0] == 0


def test_a_removed_match_keeps_its_history(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    """Review m3 S4: Avril replaces the milk; the old prices stay milk prices."""
    operations.collect(config, env)
    new_milk = "https://avril.ca/fr/lait-2-4-l-200999-1.html"
    body = (FIXTURES / "jsonld.html").read_bytes().replace(b"200111-1", b"200999-1")
    web.routes[new_milk] = httpx.Response(200, content=body, headers={"content-type": "text/html"})
    conn = connect(config)
    clock.advance(3600)  # a person changes the match after the run
    matching.accept_product(conn, config, "milk_2pct", "avril", new_milk, now=clock.now())
    assert matching.remove(conn, "avril", "milk_2pct", clock.now(), MILK) == 1
    clock.advance(7 * 86400)
    operations.collect(config, env)
    assert web.urls().count(MILK) == 1
    assert web.urls().count(new_milk) == 1
    rows = conn.execute("SELECT removed_at IS NULL FROM item_matches ORDER BY id")
    assert [row[0] for row in rows] == [0, 1]
    found = dataset.readings(conn)
    assert [(r.item_id, r.url) for r in found] == [("milk_2pct", MILK), ("milk_2pct", new_milk)]
    # Accepted again: active again, and read again.
    matching.accept_product(conn, config, "milk_2pct", "avril", MILK, now=clock.now())
    matching.remove(conn, "avril", "milk_2pct", clock.now(), new_milk)
    clock.advance(7 * 86400)
    operations.collect(config, env)
    assert web.urls().count(MILK) == 2
    rows = conn.execute("SELECT removed_at IS NULL FROM item_matches ORDER BY id")
    assert [row[0] for row in rows] == [1, 0]


def test_the_matches_file_is_a_seed_read_once(
    config: Config, env: operations.Environment, clock: FakeClock, tmp_path: Path
) -> None:
    """Review m8 S4: after the seed, the database holds the matches; a changed or
    broken file changes nothing, and export writes the file again."""
    operations.collect(config, env)
    (config.matches_dir / "avril.csv").write_text("broken", encoding="utf-8")
    clock.advance(7 * 86400)
    operations.collect(config, env)
    conn = connect(config)
    assert conn.execute("SELECT status FROM runs ORDER BY id DESC").fetchone()[0] == "ok"
    assert [row["item_id"] for row in matching.list_matches(conn, "avril")] == ["milk_2pct"]
    [path] = matching.export(conn, tmp_path / "export")
    assert path.name == "avril.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == HEADER.strip()
    assert lines[1].startswith(f"milk_2pct,{MILK},200111-1,Lait 2 % 4 L,exact,charles,2026-12-06")


def test_a_matches_file_of_a_manual_source_is_ignored(
    config: Config, env: operations.Environment, caplog: pytest.LogCaptureFixture
) -> None:
    (config.matches_dir / "adonis.csv").write_text(HEADER, encoding="utf-8")
    adonis = SourceConfig("adonis", True, adapter="manual", banner="Adonis")
    config = replace(config, sources={**config.sources, "adonis": adonis})
    operations.collect(config, env)
    assert "adonis.csv is ignored" in caplog.text


def test_broken_matches_file_stops_only_its_source(
    config: Config, env: operations.Environment, caplog: pytest.LogCaptureFixture
) -> None:
    (config.matches_dir / "avril.csv").write_text(
        HEADER + "milk_2pct,https://avril.ca/catalogsearch/result/?q=lait,,,exact,me,2026-12-06,\n",
        encoding="utf-8",
    )
    operations.collect(config, env)
    assert "not a product page" in caplog.text
    assert connect(config).execute("SELECT status FROM runs").fetchone()[0] == "partial"


def test_a_new_store_id_for_a_source_with_observations_is_refused(
    config: Config, env: operations.Environment, clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """Review m8 B1: one source key is one store, so a series never mixes two."""
    first = replace(config, sources={"avril": SourceConfig("avril", True, store_id="1")})
    operations.collect(first, env)
    clock.advance(7 * 86400)
    second = replace(config, sources={"avril": SourceConfig("avril", True, store_id="2")})
    operations.collect(second, env)
    assert "Give the new store a new source key" in caplog.text
    conn = connect(config)
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 1
    assert conn.execute("SELECT website_store_id FROM sources").fetchone()[0] == "1"
    assert conn.execute("SELECT status FROM runs ORDER BY id DESC").fetchone()[0] == "partial"


def test_dry_run_reads_the_matches_and_changes_nothing(
    config: Config,
    env: operations.Environment,
    web: FakeWeb,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operations.collect(config, env, dry_run=True)
    assert MILK in capsys.readouterr().out
    assert web.requests == []
    conn = connect(config)
    for table in ("products", "item_matches", "tasks", "runs", "sources"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, table


def test_week_later_reads_again(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    operations.collect(config, env)
    clock.advance(timedelta(days=7).total_seconds())
    operations.collect(config, env)
    assert web.urls().count(MILK) == 2


def test_two_stores_of_one_banner_share_the_run_budget(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    """Review m3 Q2: the first store must not take the whole budget of the host."""
    items = [row.split(",")[0] for row in
             DEFAULT_BASKET_CSV.read_text(encoding="utf-8").splitlines()[1:11]]  # fmt: skip
    for store in ("a", "b"):
        lines = [HEADER]
        for n, item in enumerate(items):
            url = f"https://avril.ca/fr/{store}-{n}0000{ord(store)}-1.html"
            sku = f"{n}0000{ord(store)}-1".encode()
            body = (FIXTURES / "jsonld.html").read_bytes().replace(b"200111-1", sku)
            web.routes[url] = httpx.Response(
                200, content=body, headers={"content-type": "text/html"}
            )
            lines.append(f"{item},{url},,,exact,me,2026-12-06,\n")
        (config.matches_dir / f"avril_{store}.csv").write_text("".join(lines), encoding="utf-8")
    stores = {
        f"avril_{store}": SourceConfig(f"avril_{store}", True, adapter="avril") for store in "ab"
    }
    config = replace(config, sources=stores, timer_starts=(),
                     network=replace(NETWORK, requests_per_hour=20))  # fmt: skip
    operations.collect(config, env)
    first = [u for u in web.urls() if "/fr/a-" in u]
    second = [u for u in web.urls() if "/fr/b-" in u]
    assert len(first) == 8  # half of the 15 requests of the run, rounded up
    assert len(second) == 7  # the rest (the weekly run never reads robots.txt)
