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
        "week_basket": "Comparable basket, week {week}",
        "week_basket_note": (
            "{items} items priced at all {stores} compared stores this week. Each item is priced"
            " at its reference quantity, at the lowest price per unit among the products"
            " of the store."
        ),
        "no_comparison": (
            "Fewer than two stores priced {coverage} % of the basket this week: no ranking."
        ),
        "partial_title": "Stores with a partial basket, not ranked",
        "partial_note": (
            "These stores priced less than {coverage} % of the basket this week. Their"
            " cost covers only the items they priced, so it is not comparable."
        ),
        "partial_cost": "Cost of the priced items",
        "no_data": "No prices yet.",
        "store": "Store",
        "comparable_cost": "Comparable basket",
        "items_priced": "Items priced",
        "full_cost": "Cost of all priced items",
        "freshness": "Data freshness",
        "last_reading": "Last reading",
        "days_ago": "Days ago",
        "readings_week": "Readings this week",
        "items_title": "Price per unit, item by store",
        "items_note": (
            "Latest price of each item at each store, per normalization unit. The lowest"
            " price of a row is marked “lowest”. A sale price is marked “sale”."
        ),
        "item": "Item",
        "reference": "Reference",
        "statcan_qc": "StatCan Quebec",
        "lowest": "lowest",
        "sale": "sale",
        "substitute": "substitute",
        "no_price": "no price",
        "evolution_title": "Evolution",
        "index_title": "Basket cost index per store",
        "index_note": (
            "100 is the first week of each store. From one week to the next, the index"
            " moves by the geometric mean of the price changes of the items priced in"
            " both weeks, as the elementary price indices of Statistics Canada do."
        ),
        "index_need_two": "The index needs two weeks of readings.",
        "per_item_title": "Price per unit by item",
        "per_item_note": (
            "Weekly price per unit at each store. The dashed line is the Statistics"
            " Canada monthly average price for Quebec, where the item has one."
        ),
        "no_readings": "Items without readings",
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
        "chart_index": "Line chart of the basket cost index per store",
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
