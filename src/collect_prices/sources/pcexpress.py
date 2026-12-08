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
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar
from urllib.parse import urlencode, urlsplit

from collect_prices.config import ConfigError, SourceConfig
from collect_prices.http import PoliteClient, SourceSpec
from collect_prices.sources.base import Unparsable
from collect_prices.sources.candidates import Candidate
from collect_prices.sources.records import ProductInfo, Reading
from collect_prices.sources.web import WebAdapter
from collect_prices.units import UnitParseError, parse_size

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
        shelf = _decimal(price.get("value"), "price")
        size_text = data.get("packageSize")
        note = None
        if price.get("unit") == "kg":
            # Sold by weight: the price is per kilogram.
            size_text, note = "1 kg", "price per kg (sold by weight)"
        size = None
        if isinstance(size_text, str):
            try:
                size = parse_size(size_text)
            except UnitParseError:
                size = None
        was = offer.get("wasPrice") or {}
        on_sale = price.get("type") == "SPECIAL"
        regular = _decimal(was["value"], "regular price") if was.get("value") else None
        info = ProductInfo(code, name, data.get("brand"), url, size_text, size)
        reading = Reading(
            shelf_price=shelf,
            shelf_price_text=str(price.get("value")),
            regular_price=regular,
            on_sale=on_sale,
            in_stock=offer.get("stockStatus") == "OK" if offer.get("stockStatus") else None,
            note=note,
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
