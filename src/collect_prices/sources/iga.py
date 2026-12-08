"""IGA through the Algolia search API of iga.ca (docs/politeness.md 13.8).

The iga.ca pages are behind Akamai and have no prices in their HTML; the page reads
them from Algolia. The weekly run asks Algolia for up to 20 products of one store in
one request: a filter on the product numbers. Group ``sobeys``.

Configuration of a source (``adapter = "iga"``)::

    [sources.iga_mullins]
    enabled = true
    adapter = "iga"
    banner = "IGA"
    store_id = "8639"
    algolia_app_id = "L0APUSIH50"
    algolia_api_key = "..."  # the public search key of the iga.ca script

The matches give the product page (``https://www.iga.ca/fr/produits/<slug>``) and
the product number (``articleNumber``) in the ``source_product_id`` column. Product
numbers are the same in every IGA store.
"""

import json
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar
from urllib.parse import urlsplit

from collect_prices import db
from collect_prices.config import ConfigError, SourceConfig
from collect_prices.http import PoliteClient, RequestFailed, SourceSpec
from collect_prices.http.clock import MONTREAL
from collect_prices.scheduler import SourceJob, Task, finish_task, match_candidates
from collect_prices.sources.base import SourceContext, Unparsable
from collect_prices.sources.candidates import Candidate
from collect_prices.sources.records import (
    ProductInfo,
    Reading,
    check_reading,
    record_observation,
    update_product,
)
from collect_prices.units import Quantity, UnitParseError, parse_size

log = logging.getLogger(__name__)

HOST = "l0apusih50-dsn.algolia.net"
QUERIES = f"https://{HOST}/1/indexes/*/queries"
INDEX = "dxp_product_fr"
BATCH = 20  # products per request, the most that 13.8 allows


def _decimal(value: Any, what: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise Unparsable(f"{what} is not a number: {value!r}") from error
    if not number.is_finite() or number <= 0:
        raise Unparsable(f"{what} is not a positive number: {value!r}")
    return number


# rewardTypeCode of a promotion whose value_1 is the price that the customer pays
# ("Customer Price"). Other types are ignored without a note: type 18 ("COV Per
# Disc $") is an employee discount, and its value_1 is a discount (review m8 S1).
PRICE_REWARD = 4


def _promotion_days(promotion: dict[str, Any]) -> tuple[date, date] | None:
    """The first and last day of a promotion.

    Algolia gives 00:00:00 UTC of the first day and 23:59:59 UTC of the last day:
    calendar days, not instants. They are compared with the day in Montreal, so a
    sale does not end at 19:00 on its last day (review m8 N1).
    """
    start, end = promotion.get("startDate"), promotion.get("endDate")
    if not isinstance(start, int) or not isinstance(end, int):
        return None
    return datetime.fromtimestamp(start, UTC).date(), datetime.fromtimestamp(end, UTC).date()


@dataclass(frozen=True, slots=True)
class _Offers:
    sale: Decimal | None = None
    until: date | None = None
    member: Decimal | None = None
    notes: tuple[str, ...] = ()


def _offers(hit: dict[str, Any], now: datetime) -> _Offers:
    """The sale that anyone gets for one item today, the card price, and notes for
    the offers with a quantity to buy."""
    today = now.astimezone(MONTREAL).date()
    sale = until = member = None
    notes = []
    for promotion in hit.get("promotions") or []:
        days = _promotion_days(promotion)
        if days is None or not days[0] <= today <= days[1]:
            continue
        try:
            reward = promotion["promotionReward"][0]
            price = reward["value1Value20"][0]["value_1"]
            conditions = promotion.get("promotionCondition") or [{}]
            quantity = conditions[0].get("value1Value20", [{}])[0].get("value_1") or "1"
        except (KeyError, IndexError, TypeError):
            continue
        if reward.get("rewardTypeCode") != PRICE_REWARD:
            continue
        card = "Y" in (reward.get("membershipLevelText") or "") or (
            promotion.get("loadToCardFlag") == "Y"
        )
        if Decimal(str(quantity)) != 1:
            notes.append(f"offer {price} $ for {quantity} until {days[1].isoformat()}")
        elif card:
            member = _decimal(price, "card price")
            notes.append(f"card price {price} $ until {days[1].isoformat()}")
        elif sale is None:
            sale, until = _decimal(price, "sale price"), days[1]
    return _Offers(sale, until, member, tuple(notes))


# uom of a hit: "EA" is a package at its price; "KG" is sold by weight, priced per
# kilogram. Anything else is refused rather than read as a package (review m8 S3).
KNOWN_UOM = frozenset({"EA", "KG"})


def _size(hit: dict[str, Any]) -> tuple[str | None, Quantity | None, str | None]:
    """The size text, the size and a note when the size is not understood."""
    uom = hit.get("uom")
    if uom not in KNOWN_UOM:
        raise Unparsable(f"unknown sale unit uom={uom!r}")
    if str(hit.get("priceQuantity") or "1") != "1":
        raise Unparsable(f"price for {hit.get('priceQuantity')} units, not for one")
    if uom == "KG":
        return "1 kg", parse_size("1 kg"), None  # sold by weight: the price is per kg
    if not (hit.get("itemAmountValue") and hit.get("itemAmountUnit")):
        return None, None, "no size in the answer: no price per unit"
    size_text = f"{hit['itemAmountValue']} {str(hit['itemAmountUnit']).lower()}"
    try:
        return size_text, parse_size(size_text), None
    except UnitParseError:
        return size_text, None, f"size {size_text!r} not understood: no price per unit"


def hit_store(hit: dict[str, Any]) -> str | None:
    """The store of a hit: ``storeId``, also the end of ``objectID`` (577689_EA_8639)."""
    store = hit.get("storeId")
    return None if store is None else str(store)


def parse_hit(
    hit: dict[str, Any], now: datetime, store: str | None = None
) -> tuple[ProductInfo, Reading]:
    """Read one hit. With ``store``, a hit of another store is refused (review m8 B1)."""
    number, name = hit.get("articleNumber"), hit.get("name")
    if not isinstance(number, str) or not isinstance(name, str):
        raise Unparsable("no articleNumber or name")
    shown = hit_store(hit)
    if store is not None:
        object_id = str(hit.get("objectID") or "")
        if shown != store or not object_id.endswith(f"_{store}"):
            raise Unparsable(f"hit of store {shown} ({object_id}), not of store {store}")
    regular = _decimal(hit.get("price"), "price")
    size_text, size, size_note = _size(hit)
    offers = _offers(hit, now)
    sale = offers.sale if offers.sale is not None and offers.sale < regular else None
    notes = list(offers.notes)
    if offers.sale is not None and sale is None:
        notes.append(f"sale price {offers.sale} $ not lower than {regular} $: ignored")
    if sale is not None and offers.until is not None:
        notes.insert(0, f"sale until {offers.until.isoformat()}")
    if size_note is not None:
        notes.append(size_note)
    slug = hit.get("pageSlug")
    url = f"https://www.iga.ca/fr/produits/{slug}" if slug else None
    info = ProductInfo(number, " ".join(name.split()), hit.get("brand"), url, size_text, size)
    reading = Reading(
        shelf_price=sale or regular,
        shelf_price_text=str(sale or hit.get("price")),
        regular_price=regular if sale else None,
        on_sale=sale is not None,
        in_stock=hit.get("inStock") if isinstance(hit.get("inStock"), bool) else None,
        note="; ".join(notes) or None,
        store_id=shown,
        member_price=offers.member,
    )
    return info, reading


class IgaAdapter:
    name: ClassVar[str] = "iga"
    uses_network: ClassVar[bool] = True
    hosts: ClassVar[frozenset[str]] = frozenset({HOST})

    def __init__(self) -> None:
        # Tasks that a batch already observed in this run: (run id, task id).
        self._observed: set[tuple[int, int]] = set()

    @staticmethod
    def _options(source: SourceConfig) -> tuple[str, str, str]:
        app, key = source.options.get("algolia_app_id"), source.options.get("algolia_api_key")
        if not isinstance(app, str) or not app or not isinstance(key, str) or not key:
            raise ConfigError(f"sources.{source.key} needs algolia_app_id and algolia_api_key")
        if not source.store_id or not source.store_id.isdigit():
            raise ConfigError(f"sources.{source.key}.store_id must be the store number")
        return app, key, source.store_id

    def spec_for(self, source: SourceConfig) -> SourceSpec:
        app, key, _store = self._options(source)
        headers = (
            ("x-algolia-api-key", key),
            ("x-algolia-application-id", app),
            ("Origin", "https://www.iga.ca"),
            ("Referer", "https://www.iga.ca/"),
        )
        return SourceSpec(source.key, self.hosts, headers=headers)

    def is_product_url(self, url: str) -> bool:
        parts = urlsplit(url)
        return parts.hostname == "www.iga.ca" and parts.path.startswith("/fr/produits/")

    def product_id_from_url(self, url: str) -> str:
        return url  # the matches give the articleNumber in source_product_id

    def job(self, context: SourceContext) -> SourceJob:
        spec = self.spec_for(context.source)
        candidates = match_candidates(context.conn, context.source.key)
        return SourceJob(spec, candidates, lambda task: self._execute(context, spec, task))

    def _execute(self, context: SourceContext, spec: SourceSpec, task: Task) -> str | None:
        if (context.run_id, task.id) in self._observed:
            return "done"  # read by an earlier batch of this run
        conn = context.conn
        others = conn.execute(
            """SELECT t.id, p.source_product_id FROM tasks t JOIN products p
                 ON p.id = t.product_id
               WHERE t.source = ? AND t.iso_week = ? AND t.state = 'pending' AND t.id != ?
               ORDER BY t.id LIMIT ?""",
            (task.source, task.iso_week, task.id, BATCH - 1),
        ).fetchall()
        mine = conn.execute(
            "SELECT source_product_id FROM products WHERE id = ?", (task.product_id,)
        ).fetchone()
        if mine is None:
            raise ValueError(f"task {task.id} has no product")
        batch = {mine[0]: task.id, **{row[1]: row[0] for row in others}}
        hits = self.query_products(context, spec, list(batch))
        store = self._options(context.source)[2]
        now = context.client.clock.now()
        found = None
        for number, task_id in batch.items():
            hit = hits.get(number)
            if hit is None:
                continue
            try:
                info, reading = parse_hit(hit, now, store)
                check_reading(reading)
            except Unparsable as error:
                context.client.report_unparsable(spec, QUERIES, json.dumps(hit).encode())
                if task_id == task.id:
                    raise RequestFailed(f"unparsable product {number}: {error}") from error
                continue
            self._record(context, task_id, info, reading, now)
            if task_id == task.id:
                found = True
        if not found:
            log.warning("gone source=%s product=%s: not in the store", task.source, mine[0])
            return "gone"
        context.client.report_parsed(spec)
        return None

    def query_products(
        self, context: SourceContext, spec: SourceSpec, numbers: list[str]
    ) -> dict[str, dict[str, Any]]:
        _app, _key, store = self._options(context.source)
        wanted = " OR ".join(f"articleNumber:{number}" for number in numbers)
        body = {
            "requests": [
                {
                    "indexName": INDEX,
                    "query": "",
                    "filters": f"storeId:{store} AND ({wanted})",
                    "hitsPerPage": len(numbers),
                }
            ]
        }
        response = context.client.post(
            spec, QUERIES, json.dumps(body).encode(), content_type="text/plain"
        )
        try:
            hits = json.loads(response.body)["results"][0]["hits"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            context.client.report_unparsable(spec, QUERIES, response.body)
            raise RequestFailed(f"unparsable Algolia answer: {error}") from error
        return {hit.get("articleNumber"): hit for hit in hits if isinstance(hit, dict)}

    def _record(
        self, context: SourceContext, task_id: int, info: ProductInfo, reading: Reading,
        now: datetime,
    ) -> None:  # fmt: skip
        conn = context.conn
        row = conn.execute(
            """SELECT id, source, iso_week, product_id, url, failures FROM tasks
               WHERE id = ?""",
            (task_id,),
        ).fetchone()
        task = Task(*row)
        if task.product_id is None:
            raise ValueError(f"task {task_id} has no product")
        with db.transaction(conn):
            update_product(conn, task.product_id, info, now)
            record_observation(
                conn,
                run_id=context.run_id,
                product_id=task.product_id,
                observed_at=now,
                reading=reading,
                size_text=info.size_text,
                size=info.size,
            )
            finish_task(conn, task, "done", now)
        self._observed.add((context.run_id, task_id))

    def search(
        self, client: PoliteClient, source: SourceConfig, spec: SourceSpec, query: str
    ) -> list[Candidate]:
        """One keyword search, first page only, 20 hits as the iga.ca page (10.4)."""
        _app, _key, store = self._options(source)
        body = {
            "requests": [{
                "indexName": INDEX, "query": query, "hitsPerPage": 20, "page": 0,
                "filters": f"storeId:{store} AND isVisible:true AND isMassOffers:false",
            }]
        }  # fmt: skip
        response = client.post(spec, QUERIES, json.dumps(body).encode(), content_type="text/plain")
        return parse_search(response.body)


def parse_search(body: bytes) -> list[Candidate]:
    try:
        hits = json.loads(body)["results"][0]["hits"]
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise Unparsable(f"no hits in the Algolia answer: {error}") from error
    found = []
    for hit in hits:
        if not isinstance(hit, dict) or not hit.get("articleNumber"):
            continue
        size = None
        if hit.get("itemAmountValue") and hit.get("itemAmountUnit"):
            size = f"{hit['itemAmountValue']} {str(hit['itemAmountUnit']).lower()}"
        found.append(
            Candidate(
                str(hit["articleNumber"]),
                " ".join(str(hit.get("name") or "").split()),
                f"https://www.iga.ca/fr/produits/{hit.get('pageSlug') or ''}",
                hit.get("brand"),
                size,
                None if hit.get("price") is None else str(hit["price"]),
            )
        )
    return found
