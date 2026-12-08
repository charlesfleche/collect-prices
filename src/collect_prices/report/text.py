"""Page text and number formats of the reports.

The text is in ``LABELS``, one dict per language, so French can be added as a second
dict. The number format is separate: Montreal readers expect "2,99 $" even in an
English page (``report.number_format``, default "fr-CA").
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

LABELS: Mapping[str, Mapping[str, str]] = {
    "en": {
        "site_title": "Grocery basket prices",
        "nav_index": "Basket",
        "nav_items": "Items",
        "nav_evolution": "Evolution",
        "nav_quality": "Sources and data quality",
        "generated": "Generated on {date}.",
        "demo": "Demo: synthetic prices and invented stores, not real data.",
        "index_title_page": "Basket cost by store",
        "week_basket": "Comparable basket, week {week}",
        "week_basket_in_progress": "Comparable basket, week {week} (in progress)",
        "extended_week_basket": "Extended basket, week {week}",
        "extended_week_basket_in_progress": "Extended basket, week {week} (in progress)",
        "extended_note": (
            "The same comparison on the extended basket: the Nutritious Food Basket and"
            " the items added to it, {items} items in all."
        ),
        "extra": "extra",
        "current_week_note": (
            "Week {week} is in progress: the collector reads the prices over the whole"
            " week. Its readings so far are in the table “Data freshness”."
        ),
        "week_basket_note": (
            "{items} items priced at all {stores} compared stores this week. Each item is priced"
            " at its reference quantity, at the lowest price per unit among the products"
            " of the store."
        ),
        "no_comparison": (
            "No ranking this week. A ranking needs two stores that each price at least"
            " {coverage} % of the basket in the same week, and {stores} store(s) did."
        ),
        "partial_title": "Stores with a partial basket, not ranked",
        "partial_note": (
            "These stores priced less than {coverage} % of the basket this week. Their"
            " cost covers only the items they priced, so the costs of two stores are not"
            " comparable, and the page draws no bars for them. See the common items"
            " below."
        ),
        "partial_cost": "Cost of the priced items",
        "no_data": "No prices yet.",
        "common_title": "Common items: the same items at each store",
        "common_note": (
            "This is not the basket. It is the {items} items that each of these {stores}"
            " stores priced in the last {days} days, at the reference quantity of each item."
            " Each store gives the price of the product chosen for it, not always the same"
            " brand. Out-of-stock prices and approximate matches (such as organic"
            " products) are left out."
        ),
        "common_none": (
            "No common-items comparison yet: it needs two stores with at least {items}"
            " items priced at both in the same period."
        ),
        "common_cost": "Cost of the common items",
        "common_more": "More than the cheapest",
        "common_items": "The items:",
        "common_left_out": "Stores left out of this comparison:",
        "common_dropped": ("{items} items priced, too few in common with the others"),
        "common_without": "no usable price in the last {days} days",
        "same_prices": (
            "The {stores} {banner} stores have the same prices: {banner} shows one online"
            " price for its stores. This is not an error."
        ),
        "pairs_title": "Store against store",
        "pairs_note": (
            "Each cell compares the store of the row with the store of the column, on the"
            " items that both priced in the last {days} days (at least {items}): the"
            " average difference of their prices per unit (geometric mean). +5 % means"
            " that the row store is 5 % more expensive."
        ),
        "items_short": "items",
        "approx_title": "Approximate matches, not compared",
        "approx_note": (
            "These products are not the ordinary product of the basket item, for example"
            " an organic product. The ranking, the common items and the mark “lowest”"
            " leave them out."
        ),
        "approx_count": "{count} items",
        "state": "State",
        "state_running": "running",
        "source_state": "Source state",
        "blocked_by": "(its site group is blocked after a trip of {source})",
        "state_open": ("stopped by the breaker since {since}, until Monday {until}"),
        "state_disabled": ("stopped by the breaker since {since}, until a person resets it"),
        "store": "Store",
        "comparable_cost": "Comparable basket",
        "items_priced": "Items priced",
        "full_cost": "Cost of all priced items",
        "freshness": "Data freshness",
        "last_reading": "Last reading",
        "days_ago": "Days ago",
        "readings_week": "Items read in {week} (in progress)",
        "items_title": "Price per unit, item by store",
        "items_note": (
            "Latest price of each item at each store, per normalization unit. The lowest"
            " price of a row is marked “lowest of N”, where N is the number of banners"
            " with a current price. A row with fewer than {stores} banners has no"
            " lowest. Stores of one banner count once. A sale price is marked “sale”. A price"
            " older than {days} days is grey, shows its date, and is never the lowest."
            " A price marked “out of stock” is the price of a product that the store"
            " does not sell online that day: it is never the lowest and never in a cost."
            " An item marked “extra” is not in the Nutritious Food Basket."
        ),
        "item": "Item",
        "reference": "Reference",
        "statcan_qc": "StatCan Quebec",
        "lowest": "lowest",
        "lowest_of": "lowest of {stores}",
        "sale": "sale",
        "out_of_stock": "out of stock",
        "substitute": "substitute",
        "no_price": "no price",
        "evolution_title": "Evolution",
        "index_title": "Price index per store",
        "index_note": (
            "100 is the base week of each store: its first complete week with enough of"
            " the extended basket (the Nutritious Food Basket and the extra items). Each"
            " week, the index moves by the geometric mean of the price changes since the"
            " base week, over the items priced in both weeks. Each"
            " item has the same weight, so the index shows how prices changed on"
            " average, not how the cost of the basket changed. A week with fewer than"
            " {items} such items has no point. The current week is not drawn until it"
            " is complete."
        ),
        "index_rebase": (
            "The base of {store} moved to week {week}: fewer than half of the items of"
            " its previous base week were still priced."
        ),
        "index_need_two": (
            "The index needs two complete weeks in which a store prices at least"
            " {coverage} % of the basket."
        ),
        "chart_data": "The values of the chart",
        "week": "Week",
        "index": "Index",
        "items_compared": "Items compared",
        "price": "Price",
        "old_price": "{date}, too old to compare",
        "product_changes": "Product changes, last 8 weeks",
        "product_changes_note": (
            "Weeks in which the price of an item at a store came from another product than"
            " the week before. The prices compare per unit, so a change is expected, but a"
            " large jump in a chart can come from it."
        ),
        "no_product_changes": "No product change.",
        "before": "Before",
        "after": "After",
        "per_item_title": "Price per unit by item",
        "per_item_note": (
            "Weekly price per unit at each store. The dashed line is the Statistics"
            " Canada monthly average price for Quebec, where the item has one."
        ),
        "no_readings": "Items without any reading",
        "no_complete_week": (
            "No complete week yet: the charts start with the first complete week. The"
            " readings of the current week are on the basket and items pages."
        ),
        "quality_title": "Sources and data quality",
        "runs": "Latest runs",
        "command": "Command",
        "started": "Started",
        "status": "Status",
        "observations": "Observations",
        "errors": "Errors",
        "incidents": "Open incidents",
        "no_incidents": "No open incident.",
        "when": "When",
        "source": "Source",
        "kind": "Kind",
        "detail": "Detail",
        "unmatched": "Basket items without a product, per store",
        "unmatched_count": "{count} of {total} items",
        "per": "per",
        "unit_kg": "kg",
        "unit_L": "L",
        "unit_unit": "unit",
        "unit_dozen": "dozen",
        "months": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec",
        "chart_index": "Line chart of the price index per store",
        "chart_bars": "Bar chart of the comparable basket cost per store",
        "chart_item": "Line chart of the price per {unit} of {item} per store",
    },
}


def labels(language: str) -> Mapping[str, str]:
    return LABELS[language]


NBSP = "\N{NO-BREAK SPACE}"
NARROW_NBSP = "\N{NARROW NO-BREAK SPACE}"


@dataclass(frozen=True, slots=True)
class Numbers:
    """Money and numbers in "fr-CA" (2,99 $ ; 1 234,50 $) or "en-CA" ($2.99)."""

    number_format: str = "fr-CA"

    def number(self, value: Decimal, places: int = 2) -> str:
        """
        >>> Numbers("fr-CA").number(Decimal("1234.5"))
        '1\\u202f234,50'
        >>> Numbers("en-CA").number(Decimal("1234.5"), 1)
        '1,234.5'
        """
        quantum = Decimal(1).scaleb(-places)
        text = format(value.quantize(quantum, rounding=ROUND_HALF_UP), f",.{places}f")
        if self.number_format == "fr-CA":
            # A narrow no-break space groups thousands; a comma marks decimals.
            return text.replace(",", NARROW_NBSP).replace(".", ",")
        return text

    def money(self, value: Decimal) -> str:
        """
        >>> Numbers("fr-CA").money(Decimal("2.99"))
        '2,99\\xa0$'
        >>> Numbers("en-CA").money(Decimal("-2.99"))
        '-$2.99'
        """
        text = self.number(abs(value))
        sign = "-" if value < 0 else ""
        if self.number_format == "fr-CA":
            return f"{sign}{text}{NBSP}$"
        return f"{sign}${text}"

    def per_unit(self, value: Decimal, unit: str) -> str:
        """A price per normalization unit: "1,62 $/L"."""
        return f"{self.money(value)}/{unit}"


def short_date(day: date, text: Mapping[str, str]) -> str:
    """ "Dec 7" """
    return f"{text['months'].split()[day.month - 1]} {day.day}"
