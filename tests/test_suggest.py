"""match suggest: the sitemap of robots.txt, one request per 30 days, never search."""

import contextlib
import gzip
import random
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock, FakeWeb, robots

from collect_prices import db, operations, suggest
from collect_prices.basket import load_basket
from collect_prices.config import DEFAULT_BASKET_CSV, Config, NetworkConfig, SourceConfig
from collect_prices.http import RequestFailed

SITEMAP = "https://avril.ca/sitemaps/sitemap_ca_fr.xml"
ROBOTS = (
    "User-agent: *\nDisallow: /catalogsearch/\n"
    f"Sitemap: https://avril.ca/sitemaps/sitemap_ca_en.xml\nSitemap: {SITEMAP}\n"
)
PAGES = [
    "https://avril.ca/fr/lait-2-natrel-4-l-200111-1.html",
    "https://avril.ca/fr/tofu-ferme-biologique-454-g-300111-1.html",
    "https://avril.ca/fr/hummus-original-227-g-400111-1.html",
    "https://avril.ca/fr/epicerie.html",  # a category: same URL form, kept, never suggested
    "https://avril.ca/en/milk-2-200111-1.html",  # English: not a French product page
]


def sitemap(urls: list[str], index: bool = False) -> bytes:
    tag, item = ("sitemapindex", "sitemap") if index else ("urlset", "url")
    body = "".join(f"<{item}><loc>{url}</loc></{item}>" for url in urls)
    ns = "http://www.sitemaps.org/schemas/sitemap/0.9"
    return f'<?xml version="1.0"?><{tag} xmlns="{ns}">{body}</{tag}>'.encode()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def web(clock: FakeClock) -> FakeWeb:
    return FakeWeb(
        clock,
        {
            "https://avril.ca/robots.txt": robots(ROBOTS),
            SITEMAP: httpx.Response(200, content=sitemap(PAGES)),
        },
    )


@pytest.fixture
def config(tmp_path: Path) -> Config:
    config = Config(
        tmp_path / "state",
        tmp_path / "state" / "db.sqlite",
        DEFAULT_BASKET_CSV,
        NetworkConfig(),
        sources={"avril": SourceConfig("avril", True)},
        file=tmp_path / "config.toml",
    )
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    conn.close()
    return config


@pytest.fixture
def env(clock: FakeClock, web: FakeWeb) -> operations.Environment:
    return operations.Environment(clock, random.Random(1), web.transport)


def test_suggest_reads_the_french_sitemap_once(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    found = suggest.match_suggest(config, "avril", env, limit=2)
    assert web.urls() == ["https://avril.ca/robots.txt", SITEMAP]
    by_item = {(s.item_id, s.url) for s in found}
    assert ("milk_2pct", PAGES[0]) in by_item
    assert ("tofu", PAGES[1]) in by_item
    assert ("hummus", PAGES[2]) in by_item
    assert all("/en/" not in s.url for s in found)
    assert all("catalogsearch" not in url for url in web.urls())
    conn = db.open_database(config.database)
    assert conn.execute("SELECT count(*) FROM sitemap_urls").fetchone()[0] == 4
    assert conn.execute("SELECT count(*) FROM http_requests").fetchone()[0] == 2  # budgets
    conn.close()
    # Within 30 days: the cached URLs, no request.
    clock.advance(29 * 86400)
    suggest.match_suggest(config, "avril", env, limit=2)
    assert len(web.requests) == 2
    clock.advance(2 * 86400)
    suggest.match_suggest(config, "avril", env, limit=2)
    assert web.urls().count(SITEMAP) == 2


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (  # too large: over the 20 MiB of a sitemap request
            httpx.Response(
                200,
                content=gzip.compress(b"x" * 21 * 1024 * 1024),
                headers={"Content-Encoding": "gzip"},
            ),
            "RequestFailed",
        ),
        (httpx.Response(200, content=b"<urlset><url>"), "not valid XML"),
        (httpx.Response(500), "status 500"),
    ],
)
def test_a_failed_attempt_counts_for_the_30_day_rule(
    config: Config, env: operations.Environment, web: FakeWeb, answer: httpx.Response, error: str
) -> None:
    """Politeness review m3 S1: no new download on the next command (7 days)."""
    web.routes[SITEMAP] = answer
    with pytest.raises(Exception):  # noqa: B017 - each failure has its own type
        suggest.match_suggest(config, "avril", env, limit=2)
    first = web.urls().count(SITEMAP)
    with contextlib.suppress(Exception):
        suggest.match_suggest(config, "avril", env, limit=2)
    assert web.urls().count(SITEMAP) == first
    conn = db.open_database(config.database)
    stored = conn.execute("SELECT url_count, error FROM sitemap_fetches").fetchall()
    assert len(stored) == 1
    assert stored[0][0] == 0
    assert error in stored[0][1]


def test_the_next_fetch_waits_30_days_after_a_success_and_7_after_a_failure(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    """Politeness 10.1 as amended after smoke test 1, B7."""
    suggest.match_suggest(config, "avril", env, limit=2)
    clock.advance(29 * 86400)
    suggest.match_suggest(config, "avril", env, limit=2)
    assert web.urls().count(SITEMAP) == 1
    clock.advance(86400)
    web.routes[SITEMAP] = httpx.Response(500)
    with pytest.raises(RequestFailed):
        suggest.match_suggest(config, "avril", env, limit=2)
    assert web.urls().count(SITEMAP) == 2
    clock.advance(6 * 86400)
    suggest.match_suggest(config, "avril", env, limit=2)  # the old list, no request
    assert web.urls().count(SITEMAP) == 2
    clock.advance(86400)
    web.routes[SITEMAP] = httpx.Response(200, content=sitemap(PAGES))
    suggest.match_suggest(config, "avril", env, limit=2)
    assert web.urls().count(SITEMAP) == 3


def test_matched_items_get_no_suggestion(
    config: Config, env: operations.Environment, tmp_path: Path
) -> None:
    conn = db.open_database(config.database)
    conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('avril', 'A', 'A')")
    conn.execute(
        "INSERT INTO products (source_id, source_product_id, name, first_seen_at, last_seen_at)"
        " VALUES (1, 'x', 'Lait', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO item_matches (item_id, product_id, confidence, accepted_by, accepted_at)"
        " VALUES ('milk_2pct', 1, 'exact', 'me', '2026-12-01T00:00:00Z')"
    )
    conn.close()
    found = suggest.match_suggest(config, "avril", env, limit=2)
    assert "milk_2pct" not in {s.item_id for s in found}


def test_gzip_sitemap(config: Config, env: operations.Environment, web: FakeWeb) -> None:
    web.routes[SITEMAP] = httpx.Response(200, content=gzip.compress(sitemap(PAGES)))
    assert suggest.match_suggest(config, "avril", env, limit=1)


def test_a_sitemap_may_be_larger_than_a_page(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    """Matching phase B14: a small gzip answer is more than 5 MiB of XML. The limit of
    a sitemap request is 20 MiB (politeness 10.1), not the 5 MiB of a page."""
    padding = "<!-- " + "x" * (6 * 1024 * 1024) + " -->"
    body = sitemap(PAGES).replace(b"<urlset", padding.encode() + b"<urlset")
    web.routes[SITEMAP] = httpx.Response(
        200, content=gzip.compress(body), headers={"Content-Encoding": "gzip"}
    )
    assert suggest.match_suggest(config, "avril", env, limit=1)
    web.routes[SITEMAP] = httpx.Response(
        200, content=gzip.compress(b" " * (21 * 1024 * 1024) + body),
        headers={"Content-Encoding": "gzip"},
    )  # fmt: skip
    conn = db.open_database(config.database)
    conn.execute("DELETE FROM sitemap_fetches")
    conn.commit()
    conn.close()
    with pytest.raises(RequestFailed):
        suggest.match_suggest(config, "avril", env, limit=1)


def test_one_level_of_sitemap_index_is_followed(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    """Smoke test 1, B7: Avril's sitemap is an index of 2 sitemaps."""
    children = [f"https://avril.ca/sitemaps/sitemap_ca_fr-2-{n}.xml" for n in (1, 2)]
    web.routes[SITEMAP] = httpx.Response(200, content=sitemap(children, index=True))
    web.routes[children[0]] = httpx.Response(200, content=sitemap(PAGES[:2]))
    web.routes[children[1]] = httpx.Response(200, content=sitemap(PAGES[2:]))
    found = suggest.match_suggest(config, "avril", env, limit=3)
    assert found
    assert [url for url in web.urls() if "sitemap" in url] == [SITEMAP, *children]
    conn = db.open_database(config.database)
    assert conn.execute("SELECT url_count, error FROM sitemap_fetches").fetchone()[:] == (4, None)
    assert conn.execute("SELECT count(*) FROM sitemap_urls").fetchone()[0] == 4


@pytest.mark.parametrize("nested", [False, True])
def test_a_deep_or_large_index_is_refused(
    config: Config, env: operations.Environment, web: FakeWeb, nested: bool
) -> None:
    if nested:
        children = ["https://avril.ca/sitemaps/a.xml"]
        web.routes[children[0]] = httpx.Response(
            200, content=sitemap(["https://avril.ca/sitemaps/b.xml"], index=True)
        )
    else:
        children = [f"https://avril.ca/sitemaps/{n}.xml" for n in range(11)]
    web.routes[SITEMAP] = httpx.Response(200, content=sitemap(children, index=True))
    with pytest.raises(suggest.SitemapError, match="index too" if nested else "more than 10"):
        suggest.match_suggest(config, "avril", env, limit=1)
    assert "https://avril.ca/sitemaps/b.xml" not in web.urls()
    conn = db.open_database(config.database)
    assert conn.execute("SELECT error FROM sitemap_fetches").fetchone()[0]
    assert conn.execute("SELECT status FROM runs").fetchone()[0] == "failed"


def test_no_sitemap_in_robots(config: Config, env: operations.Environment, web: FakeWeb) -> None:
    web.routes["https://avril.ca/robots.txt"] = robots("User-agent: *\nDisallow:\n")
    with pytest.raises(suggest.SitemapError, match="by hand"):
        suggest.match_suggest(config, "avril", env, limit=1)
    assert web.urls() == ["https://avril.ca/robots.txt"]


def test_needs_a_config_file_and_a_web_source(config: Config, env: operations.Environment) -> None:
    from dataclasses import replace

    from collect_prices.errors import CollectPricesError

    with pytest.raises(CollectPricesError, match="configuration file"):
        suggest.match_suggest(replace(config, file=None), "avril", env, limit=1)
    manual = replace(config, sources={"adonis": SourceConfig("adonis", True, adapter="manual")})
    with pytest.raises(CollectPricesError, match="by hand"):
        suggest.match_suggest(manual, "adonis", env, limit=1)
