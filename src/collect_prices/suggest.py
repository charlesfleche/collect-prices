"""``match suggest``: propose product URLs for the basket items from a site's sitemap.

Discovery rules (docs/politeness.md sections 10.1 and 13.1): product URLs come from a
sitemap that robots.txt lists, never from site search. The sitemap is one request,
through the polite client and its budgets, at most once per 30 days per source; the
URLs are kept in ``sitemap_urls`` for the next suggestions. Without a sitemap, a
person finds the URLs by hand.

The suggestions are only hints: a person checks each page and writes the accepted
ones in ``data/matches/<source>.csv``.
"""

import logging
import re
import sqlite3
import zlib
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from xml.etree import ElementTree

from collect_prices import db, runs
from collect_prices.config import Config, require_file
from collect_prices.errors import CollectPricesError, UsageError
from collect_prices.http import PoliteClient, SourceSpec
from collect_prices.operations import Environment
from collect_prices.sources import ADAPTERS
from collect_prices.sources.web import WebAdapter
from collect_prices.textnorm import normalize_text

log = logging.getLogger(__name__)

SITEMAP_INTERVAL = timedelta(days=30)  # after a successful parse (politeness 10.1)
FAILED_SITEMAP_INTERVAL = timedelta(days=7)  # after a failed attempt
MAX_CHILD_SITEMAPS = 10
SITEMAP_ACCEPT = "application/xml,text/xml;q=0.9,*/*;q=0.5"
MAX_SITEMAP_BYTES = 50 * 1024 * 1024  # the sitemaps.org limit, uncompressed
# The body limit of a sitemap request (politeness 10.1). The client counts the bytes
# after the HTTP decompression: a 394 KB gzip answer was about 6 MB of XML, over the
# 5 MiB default of a page (matching phase, B14).
SITEMAP_BODY_BYTES = 20 * 1024 * 1024
_STOP_WORDS = frozenset(
    {"les", "des", "aux", "avec", "sans", "pour", "par", "une", "the", "and", "with", "frozen",
     "fresh", "canned"}
)  # fmt: skip


class SitemapError(CollectPricesError):
    """The sitemap cannot be used."""


@dataclass(frozen=True, slots=True)
class Suggestion:
    item_id: str
    item_name: str
    url: str
    score: float


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", normalize_text(text))
    return {
        word.rstrip("sx") if len(word) > 4 else word
        for word in words
        if len(word) >= 3 and word not in _STOP_WORDS and not word.isdigit()
    }


def _slug_tokens(url: str) -> set[str]:
    slug = urlsplit(url).path.rsplit("/", 1)[-1].removesuffix(".html")
    return _tokens(slug.replace("-", " "))


def parse_sitemap(body: bytes) -> tuple[list[str], list[str]]:
    """Return (page URLs, child sitemap URLs) of a sitemap or a sitemap index."""
    if body[:2] == b"\x1f\x8b":
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        body = decompressor.decompress(body, MAX_SITEMAP_BYTES)
        if decompressor.unconsumed_tail:
            raise SitemapError("the sitemap is larger than 50 MiB uncompressed")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as error:
        raise SitemapError(f"the sitemap is not valid XML: {error}") from error
    locs = [
        (element.text or "").strip()
        for element in root.iter()
        if element.tag.rsplit("}", 1)[-1] == "loc"
    ]
    if root.tag.rsplit("}", 1)[-1] == "sitemapindex":
        return [], locs
    return locs, []


def _next_fetch(conn: sqlite3.Connection, source: str) -> datetime | None:
    """When the next sitemap fetch may happen: 30 days after a successful parse, 7
    days after a failed attempt (politeness 10.1). None: never fetched."""
    row = conn.execute(
        """SELECT fetched_at, error FROM sitemap_fetches WHERE source = ?
           ORDER BY fetched_at DESC, id DESC LIMIT 1""",
        (source,),
    ).fetchone()
    if row is None:
        return None
    wait = SITEMAP_INTERVAL if row["error"] is None else FAILED_SITEMAP_INTERVAL
    return db.parse_timestamp(row["fetched_at"]) + wait


def _attempt_error(conn: sqlite3.Connection, attempt: int, error: str) -> None:
    conn.execute("UPDATE sitemap_fetches SET error = ? WHERE id = ?", (error[:500], attempt))


def _choose_sitemap(adapter: WebAdapter, listed: list[str]) -> str | None:
    own = [url for url in listed if urlsplit(url).hostname in adapter.hosts]
    if adapter.sitemap_hint:
        hinted = [url for url in own if adapter.sitemap_hint in url]
        if hinted:
            return hinted[0]
    return own[0] if own else None


def fetch_sitemap(
    conn: sqlite3.Connection, client: PoliteClient, adapter: WebAdapter, source: str
) -> int:
    """robots.txt (cached for 24 h), then the sitemap, and the children of a sitemap
    index, one level only (politeness 10.1). Return the URL count."""
    spec = replace(adapter.spec(source), max_body_bytes=SITEMAP_BODY_BYTES)
    host = sorted(adapter.hosts)[0]
    listed = client.robots_policy(spec, host).sitemaps
    url = _choose_sitemap(adapter, listed)
    now = client.clock.now()
    if url is None:
        raise SitemapError(
            f"robots.txt of {host} lists no sitemap on the hosts of {source}:"
            f" find the product URLs by hand and write them in the matches file"
        )
    # The attempt is recorded before the first request, as a failure, so a crash or
    # an error (block, body too large, invalid XML) waits 7 days (politeness 10.1).
    stamp = db.format_timestamp(now)
    attempt = conn.execute(
        "INSERT INTO sitemap_fetches (source, url, fetched_at, url_count, error)"
        " VALUES (?, ?, ?, 0, 'no answer') RETURNING id",
        (source, url, stamp),
    ).fetchone()[0]
    try:
        pages, children = _read_sitemap(client, spec, url)
        if len(children) > MAX_CHILD_SITEMAPS:
            raise SitemapError(
                f"{url} is a sitemap index of {len(children)} sitemaps, more than"
                f" {MAX_CHILD_SITEMAPS}: check it by hand first"
            )
        for child in children:
            if urlsplit(child).hostname not in adapter.hosts:
                raise SitemapError(f"child sitemap {child} is not on a host of {source}")
            more, grandchildren = _read_sitemap(client, spec, child)
            if grandchildren:
                raise SitemapError(f"{child} is a sitemap index too: not followed")
            pages.extend(more)
    except Exception as error:
        _attempt_error(conn, attempt, f"{type(error).__name__}: {error}")
        raise
    products = sorted({page for page in pages if adapter.is_product_url(page)})
    with db.transaction(conn):
        conn.execute(
            "UPDATE sitemap_fetches SET url_count = ?, error = NULL WHERE id = ?",
            (len(products), attempt),
        )
        if products:
            conn.execute("DELETE FROM sitemap_urls WHERE source = ?", (source,))
            conn.executemany(
                "INSERT INTO sitemap_urls (source, url, fetched_at) VALUES (?, ?, ?)",
                [(source, page, stamp) for page in products],
            )
    log.info("sitemap source=%s url=%s children=%d pages=%d products=%d", source, url,
             len(children), len(pages), len(products))  # fmt: skip
    return len(products)


def _read_sitemap(client: PoliteClient, spec: SourceSpec, url: str) -> tuple[list[str], list[str]]:
    response = client.get(spec, url, accept=SITEMAP_ACCEPT, conditional=False)
    if not 200 <= response.status < 300:
        raise SitemapError(f"{url} answered {response.status}")
    return parse_sitemap(response.body)


def suggestions(conn: sqlite3.Connection, source: str, *, limit: int) -> list[Suggestion]:
    """The best URLs of the sitemap for each active basket item without a match."""
    urls = [row[0] for row in conn.execute(
        "SELECT url FROM sitemap_urls WHERE source = ? ORDER BY url", (source,))]  # fmt: skip
    slugs = [(url, _slug_tokens(url)) for url in urls]
    items = conn.execute(
        """SELECT b.item_id, b.name_fr, b.name_en FROM basket_items b
           WHERE b.active = 1 AND NOT EXISTS (
             SELECT 1 FROM item_matches m JOIN products p ON p.id = m.product_id
             JOIN sources s ON s.id = p.source_id
             WHERE m.item_id = b.item_id AND s.key = ? AND m.removed_at IS NULL)
           ORDER BY b.item_id""",
        (source,),
    ).fetchall()
    found = []
    for item in items:
        # Slugs mix languages ("hummus" for "Houmous"): the best of the two names.
        names = [words for words in (_tokens(item["name_fr"]), _tokens(item["name_en"])) if words]
        if not names:
            continue
        scored = sorted(
            (
                (max(len(words & tokens) / len(words) for words in names), url)
                for url, tokens in slugs
            ),
            key=lambda pair: (-pair[0], pair[1]),
        )
        found.extend(
            Suggestion(item["item_id"], item["name_fr"], url, round(score, 2))
            for score, url in scored[:limit]
            if score > 0
        )
    return found


def match_suggest(
    config: Config,
    source_key: str,
    env: Environment,
    *,
    limit: int,
) -> list[Suggestion]:
    """Suggestions from the stored sitemap; fetch it when the wait of politeness 10.1
    is over: 30 days after a successful parse, 7 days after a failure. No override."""
    require_file(config, "match suggest")
    source = config.sources.get(source_key)
    if source is None or not source.enabled:
        raise UsageError(f"{source_key} is not an enabled source of the configuration")
    adapter = ADAPTERS.get(source.adapter)
    if not isinstance(adapter, WebAdapter):
        raise UsageError(
            f"{source_key} has no sitemap discovery: write its product URLs by hand in"
            f" the matches file"
        )
    with runs.process_lock(config.state_dir):
        conn = db.open_database(config.database)
        try:
            ready = _next_fetch(conn, source_key)
            if ready is None or env.clock.now() >= ready:
                _fetch_in_run(conn, config, adapter, source_key, env)
            else:
                log.info(
                    "sitemap source=%s: next fetch at %s (politeness 10.1)",
                    source_key,
                    db.format_timestamp(ready),
                )
            return suggestions(conn, source_key, limit=limit)
        finally:
            conn.close()


def _fetch_in_run(
    conn: sqlite3.Connection,
    config: Config,
    adapter: WebAdapter,
    source_key: str,
    env: Environment,
) -> None:
    clock = env.clock
    run_id = runs.start_run(conn, "match suggest", clock.now())
    status, error_text = "failed", None
    try:
        with PoliteClient(
            conn,
            config,
            run_id,
            clock=clock,
            rng=env.rng,
            transport=env.transport,
            fetch_robots=True,  # for the sitemaps it lists (politeness 4 and 10.1)
        ) as client:
            fetch_sitemap(conn, client, adapter, source_key)
        status = "ok"
    except BaseException as error:
        error_text = f"{type(error).__name__}: {error}"
        raise
    finally:
        runs.finish_run(conn, run_id, clock.now(), status=status, error_text=error_text)


def format_suggestions(found: list[Suggestion]) -> str:
    """Rows to check, then copy into the matches file (fill confidence, who and when)."""
    lines = ["item_id,url,score,item_name"]
    lines += [f"{s.item_id},{s.url},{s.score},{s.item_name}" for s in found]
    return "\n".join(lines)
