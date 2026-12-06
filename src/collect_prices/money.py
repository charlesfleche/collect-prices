"""Money amounts: parse prices as Quebec sites show them, convert to and from cents.

The code uses ``Decimal`` for every amount. The database stores amounts as an integer
number of cents, which is exact, sorts and sums correctly in SQL.
"""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from collect_prices.textnorm import normalize_text

CENT = Decimal("0.01")

_PRICE = re.compile(
    r"""
    ^(?:\$|ca\$|cad)?\s*            # optional currency before: $2.99, CA$2.99
    (?P<number>\d[\d ]*(?:[.,]\d+)?)
    \s*(?P<suffix>\$|¢|c|cad)?$     # optional currency after: 2,99 $, 99¢
    """,
    re.VERBOSE,
)


class PriceParseError(ValueError):
    """The text is not a price that this module understands."""


def parse_price(text: str) -> Decimal:
    """Parse a shelf price such as ``"2,99 $"``, ``"$2.99"``, ``"1 299,00 $"`` or ``"99¢"``.

    A comma or a dot is the decimal separator. A space separates thousands. Multi-buy
    offers such as ``"2/5,00 $"`` are not prices: they raise ``PriceParseError``.
    """
    normalized = normalize_text(text)
    match = _PRICE.fullmatch(normalized)
    if match is None:
        raise PriceParseError(f"not a price: {text!r}")
    number = match["number"].replace(" ", "").replace(",", ".")
    try:
        value = Decimal(number)
    except InvalidOperation as error:  # pragma: no cover - the regex prevents it
        raise PriceParseError(f"not a price: {text!r}") from error
    if match["suffix"] in {"¢", "c"}:
        value = value / 100
    return value


def to_cents(amount: Decimal) -> int:
    """Round an amount to the nearest cent (half up, as shelf prices round) in cents."""
    return int(amount.quantize(CENT, rounding=ROUND_HALF_UP) * 100)


def from_cents(cents: int) -> Decimal:
    """Convert an integer number of cents to an amount in dollars."""
    return (Decimal(cents) / 100).quantize(CENT)
