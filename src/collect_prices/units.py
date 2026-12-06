"""Package sizes and unit prices, as Quebec grocery sites show them, in French and English.

A size such as ``"12 x 355 mL"`` becomes a ``Quantity``: a total amount in the base
unit of its dimension (grams, millilitres or units) and the number of pieces in the
package. The comparison of stores divides a price by the quantity expressed in the
normalization unit of the basket item (``kg``, ``L``, ``unit`` or ``dozen``).

Parsing is strict: a text that this module does not fully understand raises
``UnitParseError``. A wrong guess here gives a wrong comparison, so the caller must
skip the product or ask a person, never guess.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from collect_prices.errors import CollectPricesError
from collect_prices.money import NUMBER, parse_amount
from collect_prices.textnorm import normalize_text


class Dimension(StrEnum):
    MASS = "mass"
    VOLUME = "volume"
    COUNT = "count"

    @property
    def base_unit(self) -> str:
        return _BASE_UNITS[self]


_BASE_UNITS = {Dimension.MASS: "g", Dimension.VOLUME: "ml", Dimension.COUNT: "unit"}

# The normalization units of the reference basket (column ``normalization_unit``).
NORMALIZATION_UNITS = ("kg", "L", "unit", "dozen")

_GRAM = (Dimension.MASS, Decimal(1))
_KILOGRAM = (Dimension.MASS, Decimal(1000))
# Exact by definition of the international pound (1959).
_POUND = (Dimension.MASS, Decimal("453.59237"))
_OUNCE = (Dimension.MASS, Decimal("28.349523125"))
_MILLILITRE = (Dimension.VOLUME, Decimal(1))
_LITRE = (Dimension.VOLUME, Decimal(1000))
_UNIT = (Dimension.COUNT, Decimal(1))
_DOZEN = (Dimension.COUNT, Decimal(12))

_COUNT_WORDS = [
    "unit",
    "units",
    "un",
    "unite",
    "unites",
    "u",
    "ea",
    "each",
    "ch",
    "chacun",
    "chacune",
    "ct",
    "count",
    "pc",
    "pcs",
    "piece",
    "pieces",
]
# Not "pack" or "pk": they name a container, not a piece ("1 pack" of 12 rolls).

# Keys are normalized: lower case, no accents, no final dot.
# "fl oz" is not here on purpose: Canadian labels mix imperial (28.41 mL) and US
# (29.57 mL) fluid ounces, and the error is too large for a fair comparison.
_UNITS: dict[str, tuple[Dimension, Decimal]] = {
    **dict.fromkeys(["g", "gr", "gram", "grams", "gramme", "grammes"], _GRAM),
    **dict.fromkeys(["mg"], (Dimension.MASS, Decimal("0.001"))),
    **dict.fromkeys(
        ["kg", "kgs", "kilo", "kilos", "kilogram", "kilograms", "kilogramme", "kilogrammes"],
        _KILOGRAM,
    ),
    **dict.fromkeys(["lb", "lbs", "livre", "livres", "pound", "pounds"], _POUND),
    **dict.fromkeys(["oz", "once", "onces", "ounce", "ounces"], _OUNCE),
    **dict.fromkeys(["ml", "millilitre", "millilitres", "milliliter", "milliliters"], _MILLILITRE),
    **dict.fromkeys(["cl"], (Dimension.VOLUME, Decimal(10))),
    **dict.fromkeys(["dl"], (Dimension.VOLUME, Decimal(100))),
    **dict.fromkeys(["l", "litre", "litres", "liter", "liters"], _LITRE),
    **dict.fromkeys(_COUNT_WORDS, _UNIT),
    **dict.fromkeys(["dozen", "dozens", "doz", "dz", "douzaine", "douzaines", "douz"], _DOZEN),
}

_PARENTHESES = re.compile(r"\([^)]*\)")
# "per kg", "/100 g", "le kg", "env. 1,2 kg": words that come before a size.
_PREFIX = re.compile(
    r"^(?:(?:approx\.?|environ|env\.|about|per|par|pour|au|le|la)\s+|l'\s*|[/~]\s*)"
)
# A size with a number in a product name, to see a name with two sizes.
_SIZE_IN_NAME = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)?\s*(?:kg|mg|g|ml|cl|l|lb|lbs|oz)\b")
# A product sold by the piece, at the end of its name: "Concombre ch.", "Laitue
# romaine (unité)", "Cantaloup each". Only when the name has no other size.
_PER_PIECE = re.compile(
    r"(?:^|\s|\(|/)(?:ch\.?|chacun|chacune|un\.?|unite|l'unite|la piece|each|ea\.?)\)?\s*$"
)
# A product sold by weight: "Bananes (au kg)", "Boeuf haché /kg", "Pommes la lb".
_SALE_UNIT = re.compile(r"(?:^|\s|\()(?:au|le|la|par|per|/)\s*(kg|lb)\)?\s*$")
_SIZE = re.compile(
    r"""
    ^(?:(?P<pieces>\d+)\s*x\s*)?      # "12 x " of a multipack
    (?P<number>\d[\d.,]*)?\s*         # "355"; absent in "dozen" or "per kg"
    (?P<unit>[a-z]+)\.?               # "ml"
    (?:\s*x\s*(?P<pieces_after>\d+))? # " x 12", the other order of a multipack
    $""",
    re.VERBOSE,
)


class UnitParseError(CollectPricesError, ValueError):
    """The text is not a size or a unit price that this module understands."""


class IncompatibleUnitsError(CollectPricesError, ValueError):
    """The quantity and the target unit measure different things (mass and volume)."""


@dataclass(frozen=True, slots=True)
class Quantity:
    """A total amount in the base unit of its dimension, and the number of pieces."""

    amount: Decimal
    dimension: Dimension
    pieces: int = 1

    @property
    def base_unit(self) -> str:
        return self.dimension.base_unit

    def __str__(self) -> str:
        amount = format(self.amount.normalize(), "f")
        text = f"{amount} {self.base_unit}"
        return text if self.pieces == 1 else f"{text} ({self.pieces} pieces)"


@dataclass(frozen=True, slots=True)
class UnitPrice:
    """A unit price as the store shows it, such as ``"0,66 $/100 g"``."""

    price: Decimal
    basis: Quantity


def parse_size(text: str) -> Quantity:
    """Parse a package size or a sale unit.

    Accepted forms, among others: ``"4 L"``, ``"500g"``, ``"1,36 kg"``, ``"1.36 kg"``,
    ``"12 x 355 mL"``, ``"355 ml x 12"``, ``"3 lb"``, ``"dozen"``,
    ``"1 douzaine"``, ``"12 un."``, ``"per kg"``, ``"/100 g"``, ``"le kg"``, ``"la lb"``,
    ``"env. 1,2 kg"``, ``"500 g (1.1 lb)"``. A unit without a number is one of that unit.

    Digits separated by a space are refused: "1 500 g" (French thousands) and
    "6 355 ml" (a six-pack whose "x" was lost) cannot be told apart.
    """
    normalized = _PARENTHESES.sub(" ", normalize_text(text)).strip()
    while (stripped := _PREFIX.sub("", normalized, count=1)) != normalized and stripped:
        normalized = stripped
    match = _SIZE.fullmatch(normalized)
    if match is None:
        raise UnitParseError(f"not a size: {text!r}")
    unit = _UNITS.get(match["unit"])
    if unit is None:
        raise UnitParseError(f"unknown unit {match['unit']!r} in {text!r}")
    dimension, factor = unit
    if match["pieces"] is not None and match["pieces_after"] is not None:
        raise UnitParseError(f"two piece counts in {text!r}")
    pieces = int(match["pieces"] or match["pieces_after"] or 1)
    number = Decimal(1) if match["number"] is None else _parse_number(match["number"], unit, text)
    amount = number * factor * pieces
    if pieces < 1 or amount <= 0:
        raise UnitParseError(f"size must be positive: {text!r}")
    return Quantity(amount=amount, dimension=dimension, pieces=pieces)


def find_size(name: str) -> tuple[str, Quantity] | None:
    """Find the size at the end of a product name: "Lait 2 % 4 L" gives "4 L".

    Many sites put the size only in the name. The longest tail of up to 4 words that
    ``parse_size`` fully understands, that has a digit, and that does not follow a
    number or an "x", wins; a size in parentheses
    at the end counts too ("Tomates en dés (796 ml)"). A product sold by weight
    ("Bananes (au kg)", "Boeuf haché /kg") has a size of 1 kg or 1 lb: its price is
    per kg or per lb. A product sold by the piece ("Concombre ch.", "(unité)") has a
    size of 1 unit. Return None when there is no size, or when the name has two
    ("1 kg 500 g"): the caller records the price without a size, never a guessed one.

    >>> find_size("Bananes biologiques (au kg)")
    ('au kg', Quantity(amount=Decimal('1000'), dimension=<Dimension.MASS: 'mass'>, pieces=1))
    >>> find_size("Beurre d'arachide 1 kg 500 g") is None
    True
    """
    text = normalize_text(name)
    if sale_unit := _SALE_UNIT.search(text):
        if _SIZE_IN_NAME.search(text):
            return None  # "500 g /kg": a size and a sale unit
        return sale_unit[0].strip(" ()"), parse_size(sale_unit[1])
    candidates = []
    if match := re.search(r"\(([^()]*)\)\s*$", text):
        candidates.append(match[1].strip())
        text = text[: match.start()].strip()
    if len(_SIZE_IN_NAME.findall(text)) > 1:
        return None
    words = text.split()
    tails = []
    for count in range(min(4, len(words)), 0, -1):
        before = words[-count - 1] if count < len(words) else ""
        # "2 x 6 x 355 ml" must not give "6 x 355 ml": the word before the size
        # must not continue a number or a multipack.
        if before == "x" or re.search(r"\d", before):
            continue
        tails.append(" ".join(words[-count:]))
    for candidate in [*candidates, *tails]:
        if not re.search(r"\d", candidate):
            continue
        try:
            return candidate, parse_size(candidate)
        except UnitParseError:
            continue
    if (piece := _PER_PIECE.search(normalize_text(name))) and not _SIZE_IN_NAME.search(text):
        return piece[0].strip(" ()/"), parse_size("1 un.")
    return None


def _parse_number(number: str, unit: tuple[Dimension, Decimal], text: str) -> Decimal:
    """Read a number with a comma or a dot as decimal separator.

    With both separators, the last one is the decimal separator ("1,234.5", "1.234,5"),
    and the other must form strict thousands groups. A single comma is a decimal
    separator ("1,36 kg"), except in "1,000 g" and "1,500 ml": nobody writes three
    decimals of a gram, so it is an English thousand. A thousands group never starts
    with 0 ("0,500 g" is half a gram). By the same argument "1.000 g" could be a
    European thousand or one gram: it is refused.
    """
    dimension, factor = unit
    is_small_unit = dimension is not Dimension.COUNT and factor == 1  # g or ml
    has_comma, has_dot = "," in number, "." in number
    if has_comma and has_dot:
        decimal_sep = "," if number.rfind(",") > number.rfind(".") else "."
        thousands_sep = "." if decimal_sep == "," else ","
        whole, _, decimals = number.rpartition(decimal_sep)
        if not re.fullmatch(rf"[1-9]\d{{0,2}}(?:\{thousands_sep}\d{{3}})+", whole):
            raise UnitParseError(f"ambiguous number {number!r} in {text!r}")
        number = whole.replace(thousands_sep, "") + "." + decimals
    elif has_comma:
        is_grouped = re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", number) is not None
        if is_grouped and is_small_unit:
            number = number.replace(",", "")
        elif number.count(",") == 1:
            number = number.replace(",", ".")
        else:
            raise UnitParseError(f"ambiguous number {number!r} in {text!r}")
    elif number.count(".") > 1:
        raise UnitParseError(f"ambiguous number {number!r} in {text!r}")
    elif is_small_unit and re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", number):
        raise UnitParseError(f"ambiguous number {number!r} in {text!r}: thousands or decimals?")
    try:
        return Decimal(number)
    except InvalidOperation as error:
        raise UnitParseError(f"not a number {number!r} in {text!r}") from error


def convert(quantity: Quantity, unit: str) -> Decimal:
    """Express ``quantity`` in ``unit``, which may carry a number (``"100 g"``).

    >>> convert(parse_size("12 x 355 mL"), "L")
    Decimal('4.26')
    """
    target = parse_size(unit)
    if target.dimension is not quantity.dimension:
        raise IncompatibleUnitsError(
            f"cannot express {quantity} ({quantity.dimension}) in {unit!r} ({target.dimension})"
        )
    return quantity.amount / target.amount


def price_per(price: Decimal, quantity: Quantity, unit: str) -> Decimal:
    """Price of one ``unit`` when ``quantity`` costs ``price``, without rounding.

    >>> price_per(Decimal("2.99"), parse_size("500 g"), "kg")
    Decimal('5.98')
    """
    return price / convert(quantity, unit)


_UNIT_PRICE = re.compile(rf"^(?P<price>\$?\s*{NUMBER}\s*(?:\$|¢)?)\s*(?P<basis>\S.*)$")


def parse_unit_price(text: str) -> UnitPrice:
    """Parse a unit price as shown on a shelf label or a product page.

    Accepted forms, among others: ``"0,66 $/100 g"``, ``"$0.66/100g"``, ``"6,59 $ /kg"``,
    ``"1,32 $ le kg"``, ``"$2.99/lb"``, ``"2,99 $ ch."``, ``"4.99 $ / dozen"``.
    """
    match = _UNIT_PRICE.fullmatch(normalize_text(text))
    if match is None:
        raise UnitParseError(f"not a unit price: {text!r}")
    try:
        # A unit price can have more than two decimals: "0,149 $/100 ml".
        price = parse_amount(match["price"])
    except ValueError as error:
        raise UnitParseError(f"not a unit price: {text!r}") from error
    basis = parse_size(match["basis"])
    if basis.pieces != 1:
        raise UnitParseError(f"a unit price basis cannot be a multipack: {text!r}")
    return UnitPrice(price=price, basis=basis)
