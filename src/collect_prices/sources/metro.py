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
from collect_prices.sources.records import ProductInfo, Reading, unit_price_note
from collect_prices.sources.web import WebAdapter
from collect_prices.units import (
    Quantity,
    UnitParseError,
    UnitPrice,
    parse_size,
    parse_unit_price,
)

log = logging.getLogger(__name__)

_STORE_ID = re.compile(rb"var userStoreId\s*=\s*['\"]?([0-9]+)")
# The product page script: "const isAvailable = 1;" (0: not sold online today).
_AVAILABLE = re.compile(r"const isAvailable = ([01]);")
_CSRF = re.compile(rb'<meta name="_csrf" content="([^"]*)"')
_CSRF_HEADER = re.compile(rb'<meta name="_csrf_header" content="([^"]*)"')
_CODE_IN_URL = re.compile(r"/p/([0-9A-Za-z_-]+)/?$")
_NAME = re.compile(r'<div class="pi--name" data-product-name="([^"]*)"')
_WEIGHT = re.compile(r'<div class="pi--weight">\s*([^<]*?)\s*</div>')
_MAIN_PRICE = re.compile(r'data-main-price="([0-9.]+)"')
_BEFORE = re.compile(
    r'<div class="pricing__before-price">.*?<span>\s*([0-9][0-9 \xa0]*,[0-9]{2})\s*\$', re.S
)
_UNTIL = re.compile(r'<div class="pricing__until-date">\s*<div>([^<]+)</div>')


_MEMBER = re.compile(
    r'<div class="pricing__sale-price member-price">.*?<span>\s*([0-9][0-9 \xa0]*,[0-9]{2})\s*\$',
    re.S,
)
_SALE_UNIT = re.compile(r'<div class="pricing__sale-price[^"]*">.*?<abbr title="([^"]*)"', re.S)
_SECONDARY = re.compile(
    r'<div class="pricing__secondary-price(?: promo-price)?">\s*<span>([^<]*)'
    r"<abbr[^>]*>([^<]*)</abbr>",
    re.S,
)
# The container deposit after the size: "2 L, Cons. 0,10 $/emb." (review m8 S3).
_DEPOSIT = re.compile(r",?\s*Cons\.\s*([0-9]+,[0-9]{2})\s*\$\s*/\s*emb\.?\s*$")
# The sale units of a price that the adapter knows: one item. The pages write
# "Chacun" or "chaque" (a cheddar, matching phase B13); compared in lower case.
KNOWN_SALE_UNITS = frozenset({"chacun", "chaque", "unité", "l'unité"})
# A product sold by weight shows "env. ch.": about this much for one piece.
WEIGHTED_SALE_UNITS = frozenset({"environ"})
_SALE_UNITS = re.compile(r'<div class="pricing__sale-price[^"]*">(.*?)</div>', re.S)
_ABBR_TITLE = re.compile(r'<abbr title="([^"]*)"')
_UNIT_VALUE = re.compile(r'<span class="unit-factor">([0-9]+)</span>\s*(?:&nbsp;)?\s*(k?g)')


@dataclass(frozen=True, slots=True)
class _Prices:
    regular: Decimal | None
    member: Decimal | None
    until: str | None
    unit_price: UnitPrice | None
    unit_price_text: str | None


def _read_prices(before: str, after: str, *, weighted: bool = False) -> _Prices:
    """The price blocks of the product, in order: a member price and a regular price
    come before ``data-main-price``; the sale unit, the unit price and the end date
    of a sale come after it (review m8 S2)."""
    after = after[:3000]
    if weighted:
        block = _SALE_UNITS.search(after)
        titles = (
            set()
            if block is None
            else {html.unescape(t).lower() for t in _ABBR_TITLE.findall(block[1])}
        )
        if (
            not titles >= WEIGHTED_SALE_UNITS
            or not titles - WEIGHTED_SALE_UNITS <= KNOWN_SALE_UNITS
        ):
            raise Unparsable(f"sold by weight with unknown sale units: {sorted(titles)}")
    else:
        unit = _SALE_UNIT.search(after)
        if unit is not None and html.unescape(unit[1]).lower() not in KNOWN_SALE_UNITS:
            raise Unparsable(f"price for an unknown sale unit: {unit[1]!r}")
    regular = member = None
    if (match := _BEFORE.search(before)) is not None:
        regular = _money(match[1], "regular price")
    if (match := _MEMBER.search(before)) is not None:
        member = _money(match[1], "member price")
    until = _UNTIL.search(after)
    unit_price = text = None
    if (match := _SECONDARY.search(after)) is not None:
        text = " ".join(html.unescape(match[1] + match[2]).split())
        try:
            unit_price = parse_unit_price(text)
        except UnitParseError:
            unit_price = None
    until_text = None if until is None else html.unescape(until[1]).strip()
    return _Prices(regular, member, until_text, unit_price, text if unit_price else None)


def _per_kilogram(
    piece: Decimal, prices: _Prices, after: str
) -> tuple[Decimal, str, Quantity, str]:
    """A product sold by weight (smoke test 1, B3): the price of one piece is an
    estimate, the price per kilogram is the real one. Read it like IGA's "KG" hits:
    the price of 1 kg. A sale or a member price on such a page is not known yet."""
    if prices.regular is not None or prices.member is not None:
        raise Unparsable("sold by weight with a sale or member price: layout not known yet")
    unit = prices.unit_price
    if unit is None or unit.basis != parse_size("1 kg"):
        raise Unparsable("sold by weight without a price per kilogram")
    note = f"sold by weight: about {piece} $ a piece"
    if (value := _UNIT_VALUE.search(after[:3000])) is not None:
        note += f" of about {value[1]} {value[2]}"
    return unit.price, "1 kg", parse_size("1 kg"), note


def _split_deposit(text: str) -> tuple[str, Decimal | None]:
    """
    >>> _split_deposit("2 L, Cons. 0,10\xa0$/emb.")
    ('2 L', Decimal('0.10'))
    """
    match = _DEPOSIT.search(text.replace("\xa0", " "))
    if match is None:
        return text, None
    return text.replace("\xa0", " ")[: match.start()].strip(), _money(match[1], "deposit")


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
        weighted = 'data-is-weighted="true"' in head[-3000:]
        prices = _read_prices(
            page[start : price_match.start()], page[price_match.start() :], weighted=weighted
        )
        size_text, size, deposit, notes = None, None, None, []
        shelf = _money(price_match[1].replace(".", ","), "data-main-price")
        if weighted:
            shelf, size_text, size, note = _per_kilogram(shelf, prices, page[price_match.start() :])
            notes.append(note)
        elif (weight := _WEIGHT.search(page, start)) is not None and weight[1]:
            size_text, deposit = _split_deposit(html.unescape(weight[1]))
            try:
                size = parse_size(size_text)
            except UnitParseError:
                notes.append(f"size {size_text!r} not understood: no price per unit")
        if prices.member is not None:
            notes.insert(0, f"member price {prices.member} $")
        if prices.until is not None:
            notes.append(prices.until)
        if deposit is not None:
            notes.append(f"deposit {deposit} $ not included")
        if (check := unit_price_note(shelf, size, prices.unit_price)) is not None:
            notes.append(check)
        name = html.unescape(name_match[1])
        brand = html.unescape(brands[-1]) if brands else None
        info = ProductInfo(codes[-1], name, brand, url, size_text, size)
        reading = Reading(
            shelf_price=shelf,
            shelf_price_text=prices.unit_price_text if weighted else price_match[1],
            regular_price=prices.regular,
            # A promo-price class alone is not a sale: the non-member price after a
            # member price has it too (review m8 S2).
            on_sale=prices.regular is not None or prices.until is not None,
            unit_price=prices.unit_price,
            unit_price_text=prices.unit_price_text,
            note="; ".join(notes) or None,
            store_id=store_of(body),
            member_price=prices.member,
            deposit=deposit,
            in_stock=None
            if (available := _AVAILABLE.search(page)) is None
            else available[1] == "1",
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
            _split_deposit(html.unescape(size[1]))[0] if size else None,
            price[1] if price else None,
        )  # fmt: skip
    return list(found.values())
