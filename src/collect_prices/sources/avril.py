"""Avril Supermarché Santé (avril.ca), a Magento shop (docs/research/stores-and-sources.md 4.6).

Product pages ``https://avril.ca/fr/<slug>-<sku>.html`` carry schema.org Product data:
microdata ``<meta itemprop=...>`` (seen during research), and JSON-LD on some Magento
themes. The parser reads JSON-LD first, then microdata, then the Open Graph product
tags. It refuses the page (``Unparsable``) when there is no product, more than one,
no name, no price, a price that is not in CAD, or sources that disagree.

Rules of docs/politeness.md 13.1: French pages only, product pages only, never
``/catalogsearch/``; product URLs come from the sitemap during matching.
"""

import logging
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, ClassVar

from collect_prices.money import PriceParseError, parse_price
from collect_prices.sources.base import Unparsable
from collect_prices.sources.records import ProductInfo, Reading
from collect_prices.sources.structured import (
    MicrodataItem,
    PageData,
    extract,
    has_type,
    json_ld_nodes,
)
from collect_prices.sources.web import WebAdapter
from collect_prices.units import UnitParseError, find_size, parse_size

log = logging.getLogger(__name__)

_PRODUCT_URL = re.compile(r"^https://avril\.ca/fr/[a-z0-9][a-z0-9-]*\.html$")
_SKU_IN_URL = re.compile(r"-(\d+(?:-\d+)?)\.html$")
# additionalProperty names that hold the package size.
_SIZE_PROPERTIES = frozenset({"format", "size", "taille", "poids", "weight", "volume"})


def _text(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    if isinstance(value, list):
        value = value[0] if len(value) == 1 else None
    if isinstance(value, MicrodataItem):
        value = value.first("name")
    if isinstance(value, (str, int, Decimal)):
        text = " ".join(str(value).split())
        return text or None
    return None


_MACHINE_DECIMAL = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")


def _price(value: Any, what: str) -> Decimal:
    """A price from structured data: a JSON number, a machine decimal or a label.

    A machine decimal such as "12.990000" is rounded to cents, half up (review m3
    Q3). A price of 0 or less is refused: shops show 0 for a product that cannot
    be bought (review m3 S2).
    """
    if isinstance(value, (int, Decimal)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        raise Unparsable(f"{what} missing")
    text = value.strip()
    if _MACHINE_DECIMAL.match(text):
        price = Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if price != Decimal(text):  # "11.995": a strange shelf price (review m3 Q3)
            log.warning("avril: %s %r rounded to %s, check the page", what, text, price)
    else:
        try:
            price = parse_price(text)
        except PriceParseError as error:
            raise Unparsable(f"{what} {value!r} is not a price") from error
    if price <= 0:
        raise Unparsable(f"{what} {value!r} is not a positive price")
    return price


def _amount(value: str) -> Decimal | None:
    try:
        return _price(value, "price box")
    except Unparsable:
        return None


def _in_stock(value: Any) -> bool | None:
    text = _text(value)
    if text is None:
        return None
    name = text.rsplit("/", 1)[-1].lower()
    if name in {"instock", "limitedavailability", "onlineonly", "instoreonly"}:
        return True
    if name in {"outofstock", "soldout", "discontinued"}:
        return False
    return None


# The size next to the name in the title of a real product page (2026-12-07):
# <h1 ...>Biscuits ... <span class="product-item-weight"> | 164 g</span></h1>. The
# "related products" spans have the class "hidden!" too, and are not read.
_TITLE_SIZE = re.compile(rb'<span class="product-item-weight">\s*\|?\s*([^<|]+?)\s*</span>')


def _page_size(body: bytes) -> tuple[str, Any] | None:
    match = _TITLE_SIZE.search(body)
    if match is None:
        return None
    text = match[1].decode("utf-8", errors="replace")
    try:
        return text, parse_size(text)
    except UnitParseError:
        return None


class AvrilAdapter(WebAdapter):
    name = "avril"
    hosts: ClassVar[frozenset[str]] = frozenset({"avril.ca"})
    sitemap_hint: ClassVar[str | None] = "sitemap_ca_fr"

    def is_product_url(self, url: str) -> bool:
        return _PRODUCT_URL.match(url) is not None and "/catalogsearch/" not in url

    def product_id_from_url(self, url: str) -> str:
        """The SKU at the end of the slug: ".../biscuits-115022-1.html" gives "115022-1"."""
        match = _SKU_IN_URL.search(url)
        return match[1] if match else url

    def parse(self, url: str, body: bytes) -> tuple[ProductInfo, Reading]:
        page = extract(body.decode("utf-8", errors="replace"))
        json_ld, microdata = self._from_json_ld(page), self._from_microdata(page)
        for kind, found in (("JSON-LD", json_ld), ("microdata", microdata)):
            if len(found) > 1:
                raise Unparsable(f"{len(found)} {kind} products on one page")
        offers = [*json_ld, *microdata] or self._from_open_graph(page)
        if not offers:
            raise Unparsable("no schema.org Product and no Open Graph price")
        # JSON-LD and microdata often describe the same product twice: they must agree
        # on the price. Names can differ in spacing or case; JSON-LD wins.
        if len({offer[1] for offer in offers}) > 1:
            raise Unparsable("JSON-LD and microdata give different prices")
        name, price, price_text, sku, brand, in_stock, size_text = offers[0]
        regular = self._regular_price(page, price)
        size = None
        if size_text is not None:
            try:
                size = parse_size(size_text)
            except UnitParseError:
                size_text = None
        if size is None and (found := _page_size(body)) is not None:
            size_text, size = found
        if size is None and (found := find_size(name)) is not None:
            size_text, size = found
        sku_match = _SKU_IN_URL.search(url)
        product_id = sku or (sku_match[1] if sku_match else url)
        info = ProductInfo(product_id, name, brand, url, size_text, size)
        reading = Reading(
            shelf_price=price,
            shelf_price_text=price_text,
            regular_price=regular,
            on_sale=regular is not None,
            in_stock=in_stock,
        )
        return info, reading

    @staticmethod
    def _offer(offers: Any) -> dict[str, Any]:
        if isinstance(offers, list):
            if len(offers) != 1:
                raise Unparsable(f"{len(offers)} offers")
            offers = offers[0]
        if not isinstance(offers, dict):
            raise Unparsable("no offer")
        return offers

    def _from_json_ld(self, page: PageData) -> list[tuple[Any, ...]]:
        found = []
        for document in page.json_ld:
            for node in json_ld_nodes(document):
                if not has_type(node, "Product"):
                    continue
                name = _text(node.get("name"))
                if name is None:
                    raise Unparsable("JSON-LD Product without a name")
                offer = self._offer(node.get("offers"))
                currency = _text(offer.get("priceCurrency"))
                if currency not in {None, "CAD"}:
                    raise Unparsable(f"price in {currency}, not CAD")
                raw = offer.get("price")
                price = _price(raw, "JSON-LD price")
                size_text = None
                properties = node.get("additionalProperty") or []
                for prop in properties if isinstance(properties, list) else [properties]:
                    if (
                        isinstance(prop, dict)
                        and str(prop.get("name", "")).lower() in _SIZE_PROPERTIES
                    ):
                        size_text = _text(prop.get("value"))
                found.append((
                    name, price, str(raw).strip(), _text(node.get("sku")),
                    _text(node.get("brand")), _in_stock(offer.get("availability")), size_text,
                ))  # fmt: skip
        return found

    def _from_microdata(self, page: PageData) -> list[tuple[Any, ...]]:
        found = []
        for item in page.microdata:
            if not item.type.rstrip("/").endswith("/Product"):
                continue
            name = _text(item.first("name"))
            if name is None:
                raise Unparsable("microdata Product without a name")
            offers = item.props.get("offers", [])
            if len(offers) != 1 or not isinstance(offers[0], MicrodataItem):
                raise Unparsable(f"microdata Product with {len(offers)} offers")
            offer = offers[0]
            currency = _text(offer.first("priceCurrency"))
            if currency not in {None, "CAD"}:
                raise Unparsable(f"price in {currency}, not CAD")
            raw = offer.first("price")
            price = _price(raw, "microdata price")
            found.append((
                name, price, str(raw).strip(), _text(item.first("sku")),
                _text(item.first("brand")), _in_stock(offer.first("availability")), None,
            ))  # fmt: skip
        return found

    @staticmethod
    def _from_open_graph(page: PageData) -> list[tuple[Any, ...]]:
        titles = page.meta.get("og:title", [])
        amounts = page.meta.get("product:price:amount", [])
        if not amounts:
            return []
        if len(titles) != 1 or len(amounts) != 1:
            raise Unparsable("Open Graph: not exactly one title and one price")
        currency = page.meta.get("product:price:currency", [None])[0]
        if currency not in {None, "CAD"}:
            raise Unparsable(f"price in {currency}, not CAD")
        price = _price(amounts[0], "Open Graph price")
        return [(" ".join(titles[0].split()), price, amounts[0], None, None, None, None)]

    @staticmethod
    def _regular_price(page: PageData, price: Decimal) -> Decimal | None:
        """The price before a sale, from the oldPrice of Magento's price box, if higher.

        A page also shows price boxes of related products. Only a box whose
        finalPrice is the shelf price can be the box of the product. If such boxes
        disagree on the old price, the sale is unknown: no regular price, rather
        than the sale of another product (review m3 S1).
        """
        olds: set[Decimal | None] = set()
        for types in page.price_boxes.values():
            finals = {_amount(value) for value in types.get("finalPrice", [])}
            if finals != {price}:
                continue
            olds |= {_amount(value) for value in types.get("oldPrice", [])}
            if not types.get("oldPrice"):
                olds.add(price)  # this box says: no sale
        if len(olds) != 1 or None in olds:
            if olds:
                log.info("avril: price boxes disagree on the regular price, no sale recorded")
            return None
        regular = olds.pop()
        return regular if regular is not None and regular > price else None
