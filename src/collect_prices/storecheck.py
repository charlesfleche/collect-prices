"""``probe --check-store``: which store does a site really price at? (review m8 B1)

One request for one known product, at the configured store or at the store given
with ``--store``. It prints the store that the answer names, if it names one, and the
price. The smoke test runs it with a store id that does not exist, to learn whether
the PC Express API refuses it or falls back to another store.

It never sets the store of a Metro session: it only reads the store that the page
shows, so the cookie jar keeps the store of the weekly run.
"""

import json
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from collect_prices.config import SourceConfig
from collect_prices.errors import UsageError
from collect_prices.sources.base import SourceContext, Unparsable
from collect_prices.sources.iga import IgaAdapter, hit_store, parse_hit
from collect_prices.sources.metro import MetroAdapter, store_of
from collect_prices.sources.pcexpress import PcExpressAdapter, store_evidence
from collect_prices.sources.records import ProductInfo, Reading, check_reading
from collect_prices.sources.web import WebAdapter


def check_store(context: SourceContext, adapter: Any, product: str) -> list[str]:
    """Lines to print for one product of ``context.source``. Sends one request."""
    source, client = context.source, context.client
    lines = [f"source {source.key}, adapter {source.adapter}, store asked {source.store_id}"]
    if isinstance(adapter, IgaAdapter):
        spec = adapter.spec_for(source)
        hits = adapter.query_products(context, spec, [product])
        hit = hits.get(product)
        if hit is None:
            return [*lines, f"no hit for product {product} at this store"]
        lines.append(f"answer store: storeId={hit_store(hit)} objectID={hit.get('objectID')}")
        return [*lines, _reading(lambda: parse_hit(hit, client.clock.now(), source.store_id))]
    if not isinstance(adapter, WebAdapter):
        raise ValueError(f"adapter {source.adapter} has no store to check")
    spec = adapter.spec_for(source)
    url = adapter.page_url(source, product, client.clock.now())
    response = client.get(spec, url, accept=adapter.accept, conditional=False)
    lines.append(f"status {response.status} for {url}")
    if response.status != 200:
        return lines
    if isinstance(adapter, MetroAdapter):
        lines.append(f"answer store: userStoreId={store_of(response.body)}")
    elif isinstance(adapter, PcExpressAdapter):
        lines.extend(_pcexpress(response.body))
    reading = _reading(lambda: adapter.parse_page(source, response.url, response.body))
    return [*lines, reading]


@dataclass(frozen=True, slots=True)
class Checked:
    """A product read at the store of a source before a person accepts it."""

    url: str  # the product URL to keep: the end of a redirect of the same product
    info: ProductInfo
    # None for a recent candidate: no request, the stored search result (10.4).
    reading: Reading | None
    found_at: str | None = None  # the time of the search of a stored candidate
    price_text: str | None = None  # the price that the search showed
    # The run of the read and its time: match accept keeps the price (testdrive S1).
    run_id: int | None = None
    read_at: datetime | None = None


def from_candidate(row: Any) -> Checked:
    """A candidate of a recent search, as the search stored it: ``match accept`` does
    not read the page again (politeness 10.4, incident of 2026-12-08). The first
    collect reads it at the store of the source."""
    info = ProductInfo(
        row["source_product_id"], row["name"], row["brand"], row["url"], row["size_text"]
    )
    return Checked(row["url"], info, None, found_at=row["found_at"], price_text=row["price_text"])


def read_product(context: SourceContext, adapter: Any, url: str, product_id: str) -> Checked:
    """``match accept``: read the product once at the store of the source (smoke
    test 1, B2, B3, B8). Refuse a product that the store does not sell, a page that
    does not parse, or a page of another product. A redirect to another URL of the
    same product gives the URL to keep, so each weekly read costs one request."""
    source, client = context.source, context.client
    if isinstance(adapter, IgaAdapter):
        spec = adapter.spec_for(source)
        hit = adapter.query_products(context, spec, [product_id]).get(product_id)
        if hit is None:
            raise UsageError(f"{source.key}: product {product_id} is not sold at store"
                             f" {source.store_id}")  # fmt: skip
        info, reading = _parsed(lambda: parse_hit(hit, client.clock.now(), source.store_id))
        if hit.get("pageSlug"):
            url = f"https://www.iga.ca/fr/produits/{hit['pageSlug']}"
        return Checked(url, info, reading)
    if not isinstance(adapter, WebAdapter):
        raise UsageError(f"{source.key}: adapter {source.adapter} has no product to read")
    spec = adapter.spec_for(source)
    page = adapter.page_url(source, url, client.clock.now())
    response = adapter.fetch(context, spec, page)
    if response.status != 200:
        raise UsageError(
            f"{source.key}: status {response.status} for {page}: the URL is wrong, or the"
            f" product is not sold at store {source.store_id or '(the only one)'}"
        )
    if response.url != page:
        if (
            page != url
            or not adapter.is_product_url(response.url)
            or (adapter.product_id_from_url(response.url) != product_id)
        ):
            raise UsageError(f"{source.key}: {url} moves to another page: {response.url}")
        url = response.url  # the same product under its own slug (B2)
    info, reading = _parsed(lambda: adapter.parse_page(source, response.url, response.body))
    if info.source_product_id != product_id:
        raise UsageError(f"{source.key}: the page is product {info.source_product_id},"
                         f" not {product_id}")  # fmt: skip
    return Checked(url, info, reading)


def _parsed(parse: Any) -> tuple[ProductInfo, Reading]:
    try:
        info, reading = parse()
        check_reading(reading)
    except Unparsable as error:
        raise UsageError(f"the collector cannot read this product: {error}") from error
    return info, reading


def _pcexpress(body: bytes) -> list[str]:
    try:
        data = json.loads(body)
    except ValueError:
        return ["answer is not JSON"]
    evidence = store_evidence(data)
    lines = [f"answer store fields: {evidence or 'none'}"]
    try:
        offer = data["offers"][0]
        lines.append(
            f"offer: price={offer['price']} comparisonPrices={offer.get('comparisonPrices')}"
            f" stockStatus={offer.get('stockStatus')} shoppable={offer.get('shoppable')}"
        )
    except (KeyError, IndexError, TypeError):
        lines.append("answer has no offer")
    return lines


def _reading(parse: Any) -> str:
    try:
        info, reading = parse()
    except Unparsable as error:
        return f"refused: {error}"
    return (
        f"recorded as: {info.name} ({info.size_text}) {reading.shelf_price} $"
        f" store_id={reading.store_id}"
    )


def with_store(source: SourceConfig, store: str | None) -> SourceConfig:
    return source if store is None else replace(source, store_id=store)
