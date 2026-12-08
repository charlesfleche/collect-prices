"""Maxi and Provigo through the PC Express API (docs/politeness.md 13.7).

The websites are behind Akamai, but their own JSON API answers. One GET of the
product detail endpoint per product per week, with the headers of the website's
script. Group ``loblaw``: the API host shares the budgets of the two banners.

Configuration of a source (``adapter = "pcexpress"``)::

    [sources.maxi_verdun]
    enabled = true
    adapter = "pcexpress"
    banner = "Maxi"
    store_id = "8662"
    site_banner = "maxi"  # "maxi" or "provigo"
    api_key = "..."  # the public x-apikey of the website's script

The matches give the product page of the website (``https://www.maxi.ca/fr/lait-2/p/
20137611_EA``), which a person can open. The request goes to the API.
"""

import json
import logging
import re
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar
from urllib.parse import urlencode, urlsplit

from collect_prices import db
from collect_prices.config import ConfigError, SourceConfig
from collect_prices.http import HostStopped, PoliteClient, SourceSpec
from collect_prices.money import Multibuy
from collect_prices.scheduler import Task, match_candidates
from collect_prices.sources.base import SourceContext, Unparsable
from collect_prices.sources.candidates import Candidate
from collect_prices.sources.records import ProductInfo, Reading, unit_price_note
from collect_prices.sources.web import WebAdapter
from collect_prices.units import UnitParseError, UnitPrice, parse_size, parse_unit_price

log = logging.getLogger(__name__)

API = "https://api.pcexpress.ca/pcx-bff/api/v1"
BANNERS = {"maxi": "www.maxi.ca", "provigo": "www.provigo.ca"}


def product_code(url: str) -> str | None:
    """
    >>> product_code("https://www.maxi.ca/fr/lait-2/p/20137611_EA")
    '20137611_EA'
    """
    parts = urlsplit(url).path.rstrip("/").split("/")
    if len(parts) >= 2 and parts[-2] == "p" and parts[-1]:
        return parts[-1]
    return None


def _decimal(value: Any, what: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise Unparsable(f"{what} is not a number: {value!r}") from error
    if not number.is_finite():
        raise Unparsable(f"{what} is not a number: {value!r}")
    return number


# A multi-buy badge: "6,00 $ MIN 2" is 6.00 $ each when you buy at least 2.
_MIN_QUANTITY = re.compile(r"([0-9]+(?:[.,][0-9]{1,2})?)\s*\$\s*MIN\.?\s*([0-9]+)", re.IGNORECASE)
_STORE_KEYS = frozenset({"storeid", "store_id", "pickuplocationid", "locationid"})


def store_evidence(data: Any, path: str = "") -> dict[str, str]:
    """Every field of the answer that names a store or a pickup location, by path.

    The real answers of 2026-12 have none (``storeId`` is absent or null), so the
    store of an observation is the store of the request. If the API adds such a
    field, the adapter checks it (review m8 B1).
    """
    found: dict[str, str] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            where = f"{path}.{key}"
            if str(key).lower() in _STORE_KEYS and isinstance(value, (str, int)):
                found[where] = str(value)
            elif str(key).lower() == "pickuplocation" and isinstance(value, dict):
                for inner in ("id", "storeId", "locationId"):
                    if isinstance(value.get(inner), (str, int)):
                        found[f"{where}.{inner}"] = str(value[inner])
            else:
                found.update(store_evidence(value, where))
    elif isinstance(data, list):
        for index, value in enumerate(data):
            found.update(store_evidence(value, f"{path}[{index}]"))
    return found


# price.unit of an offer: "ch" (chacun) is one package, "kg" is sold by weight.
# Anything else is refused rather than read as a package (review m8 S3).
KNOWN_UNITS = frozenset({"ch", "kg"})


def _comparison(prices: Any, kind: Any) -> tuple[UnitPrice | None, str | None]:
    """The unit price that the website shows (``comparisonPrices``), of the same type
    as the price (REGULAR or SPECIAL) when there is one."""
    if not isinstance(prices, list):
        return None, None
    usable = [p for p in prices if isinstance(p, dict) and p.get("value") and p.get("unit")]
    usable.sort(key=lambda p: p.get("type") != kind)
    for item in usable:
        text = f"{item['value']} $ /{item.get('quantity') or 1} {item['unit']}"
        try:
            return parse_unit_price(text), text
        except UnitParseError:
            continue
    return None, None


def _weighted(data: dict[str, Any]) -> bool:
    """A product priced by weight: ``pricingUnits.weighted``, or a code in _KG."""
    units = data.get("pricingUnits")
    weighted = isinstance(units, dict) and units.get("weighted") is True
    return weighted or str(data.get("code", "")).upper().endswith("_KG")


def _per_kilogram(
    piece: Decimal, unit_price: UnitPrice | None, average: Any
) -> tuple[Decimal, str]:
    """The price of 1 kg from the unit price of the answer, and a note."""
    kilogram = parse_size("1 kg")
    if unit_price is None or unit_price.basis.dimension != kilogram.dimension:
        raise Unparsable("sold by weight without a price per mass in comparisonPrices")
    per_kg = (unit_price.price * kilogram.amount / unit_price.basis.amount).quantize(
        Decimal("0.01")
    )
    note = f"sold by weight: about {piece} $ a piece"
    if average not in (None, "", 0):
        note += f" of about {average}"
    return per_kg, note


def _deal(offer: dict[str, Any], notes: list[str]) -> tuple[Multibuy | None, str | None]:
    """A multi-buy offer: ``dealPrice`` with a badge "6,00 $ MIN 2" (review testdrive
    S5). The shelf price stays the price of one. Another deal goes in the note."""
    deal = offer.get("dealPrice")
    if deal in (None, "", 0):
        return None, None
    badges = offer.get("badges")
    badge = badges.get("dealBadge") if isinstance(badges, dict) else None
    text = badge.get("text") if isinstance(badge, dict) else None
    each = _decimal(deal, "deal price")
    found = _MIN_QUANTITY.search(text or "")
    if found is None or int(found[2]) < 2:
        notes.append(f"deal price {each} $" + (f" ({text})" if text else ""))
        return None, None
    count = int(found[2])
    total = each * count
    return Multibuy(count, total), f"{count} for {total:.2f} $ ({text})"


def _deposit(value: Any) -> Decimal | None:
    if isinstance(value, dict):
        value = value.get("value")
    if value in (None, "", 0):
        return None
    return _decimal(value, "deposit")


class PcExpressAdapter(WebAdapter):
    name = "pcexpress"
    hosts: ClassVar[frozenset[str]] = frozenset({"api.pcexpress.ca"})
    accept: ClassVar[str] = "application/json, text/plain, */*"
    accept_language: ClassVar[str | None] = "fr"

    @staticmethod
    def _options(source: SourceConfig) -> tuple[str, str, str]:
        banner = source.options.get("site_banner")
        key = source.options.get("api_key")
        if banner not in BANNERS:
            raise ConfigError(f"sources.{source.key}.site_banner must be maxi or provigo")
        if not isinstance(key, str) or not key:
            raise ConfigError(f"sources.{source.key}.api_key is required (PC Express key)")
        if not source.store_id:
            raise ConfigError(f"sources.{source.key}.store_id is required")
        return banner, key, source.store_id

    def spec_for(self, source: SourceConfig) -> SourceSpec:
        banner, key, _store = self._options(source)
        site = f"https://{BANNERS[banner]}"
        headers = (
            ("x-apikey", key),
            ("x-application-type", "Web"),
            ("x-loblaw-tenant-id", "ONLINE_GROCERIES"),
            ("Business-User-Agent", "PCXWEB"),
            ("Site-Banner", banner),
            ("baseSiteId", banner),
            ("Origin", site),
            ("Referer", f"{site}/"),
        )
        return SourceSpec(source.key, self.hosts, self.accept_language, headers=headers)

    def is_product_url(self, url: str) -> bool:
        return urlsplit(url).hostname in BANNERS.values() and product_code(url) is not None

    def product_id_from_url(self, url: str) -> str:
        return product_code(url) or url

    def page_url(self, store: SourceConfig, url: str, now: datetime) -> str:
        banner, _key, store_id = self._options(store)
        code = product_code(url)
        if code is None:
            raise ValueError(f"not a PC Express product URL: {url}")
        query = {
            "lang": "fr",
            "date": now.strftime("%d%m%Y"),
            "pickupType": "STORE",
            "storeId": store_id,
            "banner": banner,
        }
        return f"{API}/products/{code}?{urlencode(query)}"

    def check_store_on_gone(self, context: SourceContext, spec: SourceSpec, task: Task) -> None:
        """The API answers 404 for an unknown store, as for a gone product (smoke test
        1, B10). At the first 404 of a run, ask once for a product known at the store:
        the last one read there, else another match. A second 404 makes a
        ``wrong_store`` incident and stops the source, instead of 83 gone products."""
        conn, source = context.conn, context.source
        row = conn.execute(
            """SELECT p.url FROM observations o JOIN products p ON p.id = o.product_id
               WHERE p.source_id = ? AND o.store_id = ? AND p.id != ? AND p.url IS NOT NULL
               ORDER BY o.observed_at DESC LIMIT 1""",
            (context.source_id, source.store_id, task.product_id),
        ).fetchone()
        if row is None:
            others = [url for pid, url in match_candidates(conn, source.key)
                      if pid != task.product_id]  # fmt: skip
            if not others:
                return
            known = others[0]
        else:
            known = row[0]
        response = self.fetch(
            context, spec, self.page_url(source, known, context.client.clock.now())
        )
        if response.status not in {404, 410}:
            return
        reason = (f"store {source.store_id}: {known} is also gone; check the store_id"
                  " with `probe --check-store`")  # fmt: skip
        conn.execute(
            """INSERT INTO incidents (at, run_id, source, host, url, kind, status, signature)
               VALUES (?, ?, ?, ?, ?, 'wrong_store', ?, ?)""",
            (db.format_timestamp(context.client.clock.now()), context.run_id, source.key,
             urlsplit(response.url).hostname, task.url, response.status, reason),
        )  # fmt: skip
        log.error("incident source=%s kind=wrong_store %s", source.key, reason)
        raise HostStopped(f"{source.key}: {reason}")

    def parse_page(self, store: SourceConfig, url: str, body: bytes) -> tuple[ProductInfo, Reading]:
        info, reading = self.parse(url, body)
        banner, _key, store_id = self._options(store)
        try:
            evidence = store_evidence(json.loads(body))
        except ValueError:
            evidence = {}
        other = {path: value for path, value in evidence.items() if value != store_id}
        if other:
            raise Unparsable(f"the answer names another store than {store_id}: {other}")
        link = f"https://{BANNERS[banner]}/fr/p/{info.source_product_id}"
        return replace(info, url=link), replace(reading, store_id=store_id)

    def parse(self, url: str, body: bytes) -> tuple[ProductInfo, Reading]:
        try:
            data = json.loads(body)
            offer = data["offers"][0]
            price = offer["price"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise Unparsable(f"no product offer in the API answer: {error}") from error
        code, name = data.get("code"), data.get("name")
        if not isinstance(code, str) or not isinstance(name, str):
            raise Unparsable("no product code or name")
        unit, quantity = price.get("unit"), price.get("quantity", 1)
        if unit not in KNOWN_UNITS:
            raise Unparsable(f"price for an unknown unit: {unit!r}")
        if quantity not in (1, None):
            raise Unparsable(f"price for {quantity} {unit}, not for one")
        shelf = _decimal(price.get("value"), "price")
        size_text = data.get("packageSize")
        notes = []
        unit_price, unit_text = _comparison(offer.get("comparisonPrices"), price.get("type"))
        if unit == "kg":
            # Sold by weight: the price is per kilogram.
            size_text = "1 kg"
            notes.append("price per kg (sold by weight)")
        elif _weighted(data):
            # Sold by the piece, priced by weight (bananas 20175355001_KG, matching
            # phase B12): the price of a piece is an estimate, the price per kg is
            # the real one. Read it like IGA's KG hits and Metro's weighted pages.
            shelf, note = _per_kilogram(shelf, unit_price, data.get("averageWeight"))
            size_text = "1 kg"
            notes.append(note)
        size = None
        if isinstance(size_text, str):
            try:
                size = parse_size(size_text)
            except UnitParseError:
                notes.append(f"size {size_text!r} not understood: no price per unit")
        was = offer.get("wasPrice") or {}
        on_sale = price.get("type") == "SPECIAL"
        regular = _decimal(was["value"], "regular price") if was.get("value") else None
        member = offer.get("memberOnlyPrice") or {}
        member_price = None
        if isinstance(member, dict) and member.get("value"):
            member_price = _decimal(member["value"], "member price")
            notes.insert(0, f"member price {member_price} $")
        multibuy, multibuy_text = _deal(offer, notes)
        expiry = str(price.get("expiryDate") or "")[:10]
        if on_sale and expiry and not expiry.startswith("9999"):
            notes.append(f"sale until {expiry}")
        deposit = _deposit(offer.get("deposit"))
        if deposit is not None:
            notes.append(f"deposit {deposit} $ not included")
        if (check := unit_price_note(shelf, size, unit_price)) is not None:
            notes.append(check)
        info = ProductInfo(code, name, data.get("brand"), url, size_text, size)
        reading = Reading(
            shelf_price=shelf,
            shelf_price_text=str(price.get("value")),
            regular_price=regular,
            on_sale=on_sale,
            unit_price=unit_price,
            unit_price_text=unit_text,
            in_stock=offer.get("stockStatus") == "OK" if offer.get("stockStatus") else None,
            note="; ".join(notes) or None,
            member_price=member_price,
            deposit=deposit,
            multibuy=multibuy,
            multibuy_text=multibuy_text,
        )
        return info, reading

    def search(
        self, client: PoliteClient, source: SourceConfig, spec: SourceSpec, query: str
    ) -> list[Candidate]:
        """One keyword search, first page only, 24 results as the website (10.4)."""
        banner, _key, store_id = self._options(source)
        body = {
            "lang": "fr", "term": query, "banner": banner, "storeId": store_id,
            "pagination": {"from": 0, "size": 24},
        }  # fmt: skip
        response = client.post(
            spec, f"{API}/products/search", json.dumps(body).encode(),
            content_type="application/json", accept=self.accept,
        )  # fmt: skip
        return parse_search(response.body, banner)


def parse_search(body: bytes, banner: str) -> list[Candidate]:
    """The products of a search answer, without the sponsored ones (ads)."""
    try:
        results = json.loads(body)["results"]
    except (ValueError, KeyError, TypeError) as error:
        raise Unparsable(f"no results in the search answer: {error}") from error
    found = []
    for item in results:
        if not isinstance(item, dict) or item.get("sponsored") or not item.get("code"):
            continue
        price = ((item.get("prices") or {}).get("price") or {}).get("value")
        found.append(
            Candidate(
                item["code"],
                str(item.get("name") or ""),
                f"https://{BANNERS[banner]}/fr{item.get('link') or '/p/' + item['code']}",
                item.get("brand"),
                item.get("packageSize"),
                None if price is None else str(price),
            )
        )
    return found
