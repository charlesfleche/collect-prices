"""Money amounts: parse prices as Quebec sites show them, convert to and from cents.

The code uses ``Decimal`` for every amount. The database stores amounts as an integer
number of cents, which is exact, sorts and sums correctly in SQL.
"""

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from collect_prices.errors import CollectPricesError
from collect_prices.textnorm import normalize_text

CENT = Decimal("0.01")

# A space separates thousands only in the strict form "1 299": a first group of 1 to 3
# digits without a leading zero, then groups of exactly 3. So "2 99 $" (cents shown as
# a superscript, then flattened) is refused instead of read as 299 $.
NUMBER = r"(?:[1-9]\d{0,2}(?:[ ]\d{3})+|\d+)(?:[.,]\d+)?"

_PRICE = re.compile(
    rf"""
    ^(?:\$|ca\$|cad)?\s*            # optional currency before: $2.99, CA$2.99
    (?P<number>{NUMBER})
    \s*(?P<suffix>\$|¢|c|cad)?$     # optional currency after: 2,99 $, 99¢
    """,
    re.VERBOSE,
)


class PriceParseError(CollectPricesError, ValueError):
    """The text is not a price that this module understands."""


def parse_amount(text: str, *, max_decimals: int | None = None) -> Decimal:
    """Parse an amount in dollars or cents: ``"2,99 $"``, ``"$2.99"``, ``"0,6 ¢"``.

    A comma or a dot is the decimal separator; a space separates thousands in the
    strict form only. ``max_decimals`` limits the digits after the separator.
    """
    normalized = normalize_text(text)
    match = _PRICE.fullmatch(normalized)
    if match is None:
        raise PriceParseError(f"not a price: {text!r}")
    number = match["number"].replace(" ", "").replace(",", ".")
    decimals = len(number.partition(".")[2])
    if max_decimals is not None and decimals > max_decimals:
        raise PriceParseError(f"more than {max_decimals} decimals in a price: {text!r}")
    try:
        value = Decimal(number)
    except InvalidOperation as error:  # pragma: no cover - the regex prevents it
        raise PriceParseError(f"not a price: {text!r}") from error
    if match["suffix"] in {"¢", "c"}:
        value = value / 100
    return value


def parse_price(text: str) -> Decimal:
    """Parse a shelf price such as ``"2,99 $"``, ``"$2.99"``, ``"1 299,00 $"`` or ``"99¢"``.

    At most two decimals: ``"$1,299"`` and ``"2.999"`` are refused, since a shelf price
    has cents only and the comma could be an English thousands separator. Multi-buy
    offers such as ``"2/5,00 $"`` are not prices: see ``parse_multibuy``.
    """
    return parse_amount(text, max_decimals=2)


@dataclass(frozen=True, slots=True)
class Multibuy:
    """A multi-buy offer: ``count`` items for ``total``. Not a shelf price."""

    count: int
    total: Decimal

    @property
    def each(self) -> Decimal:
        return self.total / self.count


_MULTIBUY = re.compile(r"^(?P<count>\d+)\s*(?P<word>/|pour|for)\s*(?P<price>\S.*)$")


def parse_multibuy(text: str) -> Multibuy:
    """Parse ``"2/5,00 $"``, ``"2 pour 5 $"``, ``"3 for $10"``. The count is 2 or more.

    With a slash the price needs a currency sign: "2/5" can be a date. The total must
    be more than 0.
    """
    match = _MULTIBUY.fullmatch(normalize_text(text))
    if match is None:
        raise PriceParseError(f"not a multi-buy offer: {text!r}")
    count = int(match["count"])
    if count < 2:
        raise PriceParseError(f"a multi-buy offer is for 2 or more items: {text!r}")
    if match["word"] == "/" and not re.search(r"\$|¢|\bcad\b", match["price"]):
        raise PriceParseError(f"a multi-buy offer with a slash needs a $ sign: {text!r}")
    total = parse_price(match["price"])
    if total <= 0:
        raise PriceParseError(f"a multi-buy offer costs more than 0: {text!r}")
    return Multibuy(count, total)


def decimal_text(value: Decimal) -> str:
    """The one text form of a Decimal in the database: "1360", "0.006", never "1.36E+3".

    The schema checks this form, so equal values compare equal in SQL.
    """
    if not value.is_finite() or value < 0:
        raise ValueError(f"not a non-negative finite decimal: {value}")
    return format(value.normalize(), "f")


def to_cents(amount: Decimal) -> int:
    """Round an amount to the nearest cent (half up, as shelf prices round) in cents."""
    return int(amount.quantize(CENT, rounding=ROUND_HALF_UP) * 100)


def from_cents(cents: int) -> Decimal:
    """Convert an integer number of cents to an amount in dollars."""
    return (Decimal(cents) / 100).quantize(CENT)
