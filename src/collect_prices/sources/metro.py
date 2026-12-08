"""Metro and Super C: product pages through curl_cffi (docs/politeness.md 13.9).

Both banners run on one platform, in the site group ``metro``, whose configuration
must use the curl_cffi backend: httpx gets a Cloudflare challenge. The price is in the
initial HTML of the product page. The store lives in the session cookies, which the
curl_cffi backend keeps in its cookie jar from run to run.

Configuration of a source (``adapter = "metro"``)::

    [sources.metro_verdun]
    enabled = true
    adapter = "metro"
    banner = "Metro"
    store_id = "51"

The matches give the product pages, on www.metro.ca or www.superc.ca.
"""

import html
import itertools
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import ClassVar
from urllib.parse import urlencode, urlsplit

from collect_prices import db
from collect_prices.config import ConfigError, SourceConfig
from collect_prices.http import BudgetExhausted, HostStopped, PoliteClient, Response, SourceSpec
from collect_prices.sources.base import SourceContext, Unparsable
from collect_prices.sources.candidates import Candidate
from collect_prices.sources.records import ProductInfo, Reading
from collect_prices.sources.web import WebAdapter
from collect_prices.units import UnitParseError, parse_size

log = logging.getLogger(__name__)

_STORE_ID = re.compile(rb"var userStoreId\s*=\s*['\"]?([0-9]+)")
_CSRF = re.compile(rb'<meta name="_csrf" content="([^"]*)"')
_CSRF_HEADER = re.compile(rb'<meta name="_csrf_header" content="([^"]*)"')
_CODE_IN_URL = re.compile(r"/p/([0-9A-Za-z_-]+)/?$")
_NAME = re.compile(r'<div class="pi--name" data-product-name="([^"]*)"')
_WEIGHT = re.compile(r'<div class="pi--weight">\s*([^<]*?)\s*</div>')
_MAIN_PRICE = re.compile(r'data-main-price="([0-9.]+)"')
_BEFORE = re.compile(
    r'<div class="pricing__before-price">.*?<span>\s*([0-9][0-9 \xa0]*,[0-9]{2})\s*\$', re.S
)
_SALE_CLASS = re.compile(r'<div class="pricing__sale-price ([^"]*)"')
_UNTIL = re.compile(r'<div class="pricing__until-date">\s*<div>([^<]+)</div>')


def store_of(body: bytes) -> str | None:
    """The store of the session that the page shows (``var userStoreId``)."""
    match = _STORE_ID.search(body)
    return None if match is None else match[1].decode()


def _money(text: str, what: str) -> Decimal:
    try:
        return Decimal(text.replace("\xa0", "").replace(" ", "").replace(",", "."))
    except InvalidOperation as error:
        raise Unparsable(f"{what} is not a price: {text!r}") from error


@dataclass(slots=True)
class _StoreState:
    tried: set[tuple[int, str]] = field(default_factory=set)


class MetroAdapter(WebAdapter):
    name = "metro"
    hosts: ClassVar[frozenset[str]] = frozenset({"www.metro.ca", "www.superc.ca"})

    def __init__(self) -> None:
        self._store = _StoreState()

    @staticmethod
    def _store_id(source: SourceConfig) -> str:
        if not source.store_id or not source.store_id.isdigit():
            raise ConfigError(f"sources.{source.key}.store_id must be the store number")
        return source.store_id

    def spec_for(self, source: SourceConfig) -> SourceSpec:
        self._store_id(source)
        return self.spec(source.key)

    def is_product_url(self, url: str) -> bool:
        return urlsplit(url).hostname in self.hosts and _CODE_IN_URL.search(url) is not None

    def product_id_from_url(self, url: str) -> str:
        match = _CODE_IN_URL.search(url)
        return match[1] if match else url

    def fetch(self, context: SourceContext, spec: SourceSpec, url: str) -> Response:
        """Read the page, and set the store once per run and host if the page shows
        another one (13.9). If the store is still wrong after that, stop the source."""
        client = context.client
        wanted = self._store_id(context.source)
        # Never conditional: a 304 has no page, so no store to check (review m8 Q2).
        response = client.get(spec, url, conditional=False)
        if response.status != 200:
            return response  # 404 is gone
        shown = store_of(response.body)
        if shown == wanted:
            return response
        host = urlsplit(url).hostname or ""
        key = (context.run_id, host)
        if key in self._store.tried:
            self._wrong_store(context, url, shown, wanted)
        if client.budget_left(host) < 2:
            # The POST and the second GET go together: never set the store without
            # reading the page after it (politeness review m8 Q1).
            raise BudgetExhausted(f"{host}: no budget left to set the store and read again")
        self._store.tried.add(key)
        log.warning("store source=%s shown=%s wanted=%s: setting it", spec.key, shown, wanted)
        origin = f"https://{host}"
        headers = {"X-Requested-With": "XMLHttpRequest", "Origin": origin, "Referer": url}
        # The CSRF header, as the site's script sends it, when the page has one (the
        # Super C pages of the probe had none).
        csrf, header = _CSRF.search(response.body), _CSRF_HEADER.search(response.body)
        if csrf is not None and header is not None:
            headers[header[1].decode()] = csrf[1].decode()
        client.post(
            spec,
            f"{origin}/stores/my-store/{wanted}",
            b"userConfirmation=true&lang=fr",
            content_type="application/x-www-form-urlencoded; charset=UTF-8",
            accept="*/*",
            headers=headers,
        )
        response = client.get(spec, url, conditional=False)
        if response.status == 200 and store_of(response.body) != wanted:
            self._wrong_store(context, url, store_of(response.body), wanted)
        return response

    def _wrong_store(
        self, context: SourceContext, url: str, shown: str | None, wanted: str
    ) -> None:
        reason = f"the page shows store {shown}, not {wanted}, after setting it"
        context.conn.execute(
            """INSERT INTO incidents (at, run_id, source, host, url, kind, signature)
               VALUES (?, ?, ?, ?, ?, 'wrong_store', ?)""",
            (db.format_timestamp(context.client.clock.now()), context.run_id,
             context.source.key, urlsplit(url).hostname, url, reason),
        )  # fmt: skip
        log.error("incident source=%s kind=wrong_store %s", context.source.key, reason)
        raise HostStopped(f"{context.source.key}: {reason}")

    def parse(self, url: str, body: bytes) -> tuple[ProductInfo, Reading]:
        page = body.decode("utf-8", errors="replace")
        name_match = _NAME.search(page)
        if name_match is None:
            raise Unparsable("no product name (pi--name)")
        start = name_match.start()
        # The tile of the main product opens just before its name: its last
        # data-product-code, before the related products further down.
        head = page[:start]
        codes = re.findall(r'data-product-code="([0-9A-Za-z_-]+)"', head)
        brands = re.findall(r'data-product-brand="([^"]*)"', head[-3000:])
        price_match = _MAIN_PRICE.search(page, start)
        if not codes or price_match is None:
            raise Unparsable("no product code or no data-main-price")
        price = _money(price_match[1].replace(".", ","), "data-main-price")
        block = page[start : price_match.start()]
        after = page[price_match.start() : price_match.start() + 3000]
        sale_class = _SALE_CLASS.search(after)
        classes = sale_class[1].split() if sale_class else []
        regular = None
        if (before := _BEFORE.search(block)) is not None:
            regular = _money(before[1], "regular price")
        on_sale = "promo-price" in classes or regular is not None
        until = _UNTIL.search(after)
        note = None
        if "member-price" in classes:
            note = "member price"
        if until is not None:
            note = "; ".join(filter(None, [note, html.unescape(until[1]).strip()]))
        size_text, size = None, None
        if (weight := _WEIGHT.search(page, start)) is not None and weight[1]:
            size_text = html.unescape(weight[1])
            try:
                size = parse_size(size_text)
            except UnitParseError:
                size = None
        name = html.unescape(name_match[1])
        brand = html.unescape(brands[-1]) if brands else None
        info = ProductInfo(codes[-1], name, brand, url, size_text, size)
        reading = Reading(
            shelf_price=price,
            shelf_price_text=price_match[1],
            regular_price=regular,
            on_sale=on_sale,
            note=note,
            store_id=store_of(body),
        )
        return info, reading

    def parse_page(self, store: SourceConfig, url: str, body: bytes) -> tuple[ProductInfo, Reading]:
        info, reading = self.parse(url, body)
        if reading.store_id != store.store_id:  # fetch checked it; a second guard
            raise Unparsable(f"the page shows store {reading.store_id}, not {store.store_id}")
        return info, reading

    def search(
        self, client: PoliteClient, source: SourceConfig, spec: SourceSpec, query: str
    ) -> list[Candidate]:
        """The first page of the site's search (10.4). The store is the one of the
        session, which the price run sets; the prices are only hints."""
        if "super c" in source.banner.lower():
            url = f"https://www.superc.ca/recherche?{urlencode({'filter': query})}"
        else:
            url = f"https://www.metro.ca/epicerie-en-ligne/recherche?{urlencode({'filter': query})}"
        response = client.get(spec, url, conditional=False)
        return parse_search(response.body, f"https://{urlsplit(url).hostname}")


_TILE = re.compile(r'<div class="default-product-tile ')


def parse_search(body: bytes, origin: str) -> list[Candidate]:
    """The product tiles of a search page, without the sponsored ones."""
    page = body.decode("utf-8", errors="replace")
    starts = [match.start() for match in _TILE.finditer(page)] + [len(page)]
    found: dict[str, Candidate] = {}
    for start, end in itertools.pairwise(starts):
        tile = page[start:end]
        head = tile[: tile.find(">")]
        code = re.search(r'data-product-code="([0-9A-Za-z_-]+)"', head)
        if code is None or "sponsored" in head or code[1] in found:
            continue
        name = re.search(r'data-product-name="([^"]*)"', head)
        brand = re.search(r'data-product-brand="([^"]*)"', head)
        link = re.search(r'<a href="([^"]*/p/[0-9A-Za-z_-]+)"', tile)
        size = re.search(r'class="head__unit-details">\s*([^<]*?)\s*<', tile)
        price = _MAIN_PRICE.search(tile)
        found[code[1]] = Candidate(
            code[1], html.unescape(name[1]) if name else "",
            origin + (link[1] if link else f"/p/{code[1]}"),
            html.unescape(brand[1]) if brand else None,
            html.unescape(size[1]) if size else None, price[1] if price else None,
        )  # fmt: skip
    return list(found.values())
