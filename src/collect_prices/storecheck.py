"""``probe --check-store``: which store does a site really price at? (review m8 B1)

One request for one known product, at the configured store or at the store given
with ``--store``. It prints the store that the answer names, if it names one, and the
price. The smoke test runs it with a store id that does not exist, to learn whether
the PC Express API refuses it or falls back to another store.

It never sets the store of a Metro session: it only reads the store that the page
shows, so the cookie jar keeps the store of the weekly run.
"""

import json
from dataclasses import replace
from typing import Any

from collect_prices.config import SourceConfig
from collect_prices.sources.base import SourceContext, Unparsable
from collect_prices.sources.iga import IgaAdapter, hit_store, parse_hit
from collect_prices.sources.metro import MetroAdapter, store_of
from collect_prices.sources.pcexpress import PcExpressAdapter, store_evidence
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
