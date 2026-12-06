from decimal import Decimal

import pytest

from collect_prices.units import (
    NORMALIZATION_UNITS,
    Dimension,
    IncompatibleUnitsError,
    Quantity,
    UnitParseError,
    UnitPrice,
    convert,
    find_size,
    parse_size,
    parse_unit_price,
    price_per,
)

MASS, VOLUME, COUNT = Dimension.MASS, Dimension.VOLUME, Dimension.COUNT


def _round(value: Decimal) -> Decimal:
    """Compare results to 12 decimals: pound conversions do not terminate."""
    return value.quantize(Decimal("1e-12"))


@pytest.mark.parametrize(
    ("text", "amount", "dimension"),
    [
        # Metric, with and without space, any case
        ("4 L", "4000", VOLUME),
        ("4L", "4000", VOLUME),
        ("4 l", "4000", VOLUME),
        ("1,89 L", "1890", VOLUME),
        ("1.89 L", "1890", VOLUME),
        ("796 mL", "796", VOLUME),
        ("796ml", "796", VOLUME),
        ("75 cl", "750", VOLUME),
        ("5 dl", "500", VOLUME),
        ("2 litres", "2000", VOLUME),
        ("2 liters", "2000", VOLUME),
        ("500 millilitres", "500", VOLUME),
        ("500g", "500", MASS),
        ("500 g", "500", MASS),
        ("500 G", "500", MASS),
        ("454 gr", "454", MASS),
        ("500 grammes", "500", MASS),
        ("1,36 kg", "1360", MASS),
        ("1.36 kg", "1360", MASS),
        ("1,36kg", "1360", MASS),
        ("2,5 KG", "2500", MASS),
        ("1 kilo", "1000", MASS),
        ("0,875 kg", "875", MASS),  # weighed pack, three decimals in French
        ("250 mg", "0.250", MASS),
        # Imperial weights, exact factors
        ("1 lb", "453.59237", MASS),
        ("3 lb", "1360.77711", MASS),
        ("10 lbs", "4535.9237", MASS),
        ("1 livre", "453.59237", MASS),
        ("16 oz", "453.59237", MASS),
        ("8 onces", "226.796185", MASS),
        # English thousands: only for grams and millilitres
        ("1,000 g", "1000", MASS),
        ("1,500 ml", "1500", VOLUME),
        ("1,234.5 g", "1234.5", MASS),
        ("1.234,5 g", "1234.5", MASS),
        ("0,500 g", "0.500", MASS),  # half a gram, not 500 g (review S7)
        ("0.500 g", "0.500", MASS),
        ("1.500 kg", "1500", MASS),  # three decimals of a kg are fine
        # Counts
        ("dozen", "12", COUNT),
        ("1 dozen", "12", COUNT),
        ("1 douzaine", "12", COUNT),
        ("2 dz", "24", COUNT),
        ("12 un.", "12", COUNT),
        ("12 unités", "12", COUNT),
        ("18 units", "18", COUNT),
        ("6 ct", "6", COUNT),
        ("each", "1", COUNT),
        ("ch.", "1", COUNT),
        ("unit", "1", COUNT),
        ("unité", "1", COUNT),
        # Sale units: "per" forms, a unit without a number is one of it
        ("per kg", "1000", MASS),
        ("/kg", "1000", MASS),
        ("/ kg", "1000", MASS),
        ("le kg", "1000", MASS),
        ("par kg", "1000", MASS),
        ("la lb", "453.59237", MASS),
        ("/lb", "453.59237", MASS),
        ("/100 g", "100", MASS),
        ("/100g", "100", MASS),
        ("par 100 g", "100", MASS),
        ("pour 100 g", "100", MASS),
        ("per 100 ml", "100", VOLUME),
        ("l'unité", "1", COUNT),
        ("l\u2019unit\u00e9", "1", COUNT),  # typographic apostrophe (review Q5)
        ("kg", "1000", MASS),
        ("L", "1000", VOLUME),
        # Approximate weights and a second unit in parentheses
        ("env. 1,2 kg", "1200", MASS),
        ("environ 1,2 kg", "1200", MASS),
        ("approx. 1.2 kg", "1200", MASS),
        ("~1.2 kg", "1200", MASS),
        ("500 g (1.1 lb)", "500", MASS),
        ("1,36 kg (3 lb)", "1360", MASS),
        # Surrounding spaces
        ("  4   L ", "4000", VOLUME),
    ],
)
def test_parse_size(text: str, amount: str, dimension: Dimension) -> None:
    quantity = parse_size(text)
    assert quantity.amount == Decimal(amount)
    assert quantity.dimension is dimension
    assert quantity.pieces == 1


@pytest.mark.parametrize(
    ("text", "amount", "dimension", "pieces"),
    [
        ("12 x 355 mL", "4260", VOLUME, 12),
        ("12x355ml", "4260", VOLUME, 12),
        ("12 \u00d7 355 mL", "4260", VOLUME, 12),
        ("12 X 355 ML", "4260", VOLUME, 12),
        ("355 mL x 12", "4260", VOLUME, 12),
        ("6 x 100 g", "600", MASS, 6),
        ("2 x 1,5 kg", "3000", MASS, 2),
        ("3 x 1 L", "3000", VOLUME, 3),
        ("1 x 4 L", "4000", VOLUME, 1),
        ("2 x dozen", "24", COUNT, 2),
    ],
)
def test_parse_size_multipack(text: str, amount: str, dimension: Dimension, pieces: int) -> None:
    assert parse_size(text) == Quantity(Decimal(amount), dimension, pieces)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "4",  # a number without a unit
        "12 x",
        "x 12",
        "4 gallons",  # unknown unit
        "16 fl oz",  # ambiguous fluid ounce, refused on purpose
        "1,2,3 kg",
        "1.2.3 kg",
        "0 g",
        "0 x 100 g",
        "12 x 355 mL x 2",  # two piece counts
        "big bag",
        "4 L jug",
        "per",
        "1 kg - 2 kg",
        # Digits split by a space: thousands or a lost "x"? Refused (review B1).
        "1 500 g",
        "1\u00a0500 g",
        "1\u202f500 g",
        "6 355 ml",
        "1 500 500 g",
        # Review S7: thousands groups never start with 0; "1.000 g" is ambiguous
        "pack",  # a container, not a piece (review N4)
        "1 pk",
        "1.000 g",
        "1.500 ml",
        "0,500,000 g",
        "0,234.5 g",
        "12,34.5 g",
    ],
)
def test_parse_size_refuses(text: str) -> None:
    with pytest.raises(UnitParseError):
        parse_size(text)


def test_reference_basket_sizes_parse() -> None:
    """The reference_quantity and reference_unit pairs of the basket CSV all parse."""
    for text in ["750 g", "1 kg", "1 unit", "1.36 kg", "796 ml", "1.89 L", "1 dozen", "4.54 kg"]:
        parse_size(text)


def test_normalization_units_parse() -> None:
    expected = {"kg": MASS, "L": VOLUME, "unit": COUNT, "dozen": COUNT}
    assert {unit: parse_size(unit).dimension for unit in NORMALIZATION_UNITS} == expected


@pytest.mark.parametrize(
    ("size", "unit", "expected"),
    [
        ("500 g", "kg", "0.5"),
        ("1,36 kg", "kg", "1.36"),
        ("3 lb", "kg", "1.36077711"),
        ("12 x 355 mL", "L", "4.26"),
        ("796 ml", "L", "0.796"),
        ("4 L", "L", "4"),
        ("4 L", "100 ml", "40"),
        ("1 kg", "100 g", "10"),
        ("18 un.", "dozen", "1.5"),
        ("dozen", "unit", "12"),
        ("1 kg", "lb", "2.204622621849"),
    ],
)
def test_convert(size: str, unit: str, expected: str) -> None:
    assert _round(convert(parse_size(size), unit)) == _round(Decimal(expected))


@pytest.mark.parametrize(
    ("size", "unit"),
    [("500 g", "L"), ("1 L", "kg"), ("dozen", "kg"), ("1 kg", "unit")],
)
def test_convert_refuses_other_dimension(size: str, unit: str) -> None:
    with pytest.raises(IncompatibleUnitsError):
        convert(parse_size(size), unit)


@pytest.mark.parametrize(
    ("price", "size", "unit", "expected"),
    [
        ("2.99", "500 g", "kg", "5.98"),
        ("6.49", "4 L", "L", "1.6225"),
        ("8.99", "12 x 355 mL", "L", "2.110328638498"),
        ("4.29", "1 dozen", "dozen", "4.29"),
        ("6.99", "18 un.", "dozen", "4.66"),
        ("1.99", "per lb", "kg", "4.387199017479"),
        ("0.66", "/100 g", "kg", "6.6"),
        ("2.49", "unit", "unit", "2.49"),
    ],
)
def test_price_per(price: str, size: str, unit: str, expected: str) -> None:
    assert _round(price_per(Decimal(price), parse_size(size), unit)) == _round(Decimal(expected))


def test_price_per_is_consistent_across_sizes() -> None:
    """A bag of 3 lb and a bag of 1,36 kg at the same price per kg compare equal to the cent."""
    per_kg_lb = price_per(Decimal("4.99"), parse_size("3 lb"), "kg")
    per_kg_metric = price_per(Decimal("4.99"), parse_size("1,36 kg"), "kg")
    assert abs(per_kg_lb - per_kg_metric) < Decimal("0.01")


@pytest.mark.parametrize(
    ("text", "price", "basis"),
    [
        ("0,66 $/100 g", "0.66", "100 g"),
        ("0,66\u00a0$/100\u00a0g", "0.66", "100 g"),
        ("$0.66/100g", "0.66", "100 g"),
        ("6,59 $ /kg", "6.59", "kg"),
        ("6,59 $/kg", "6.59", "kg"),
        ("1,32 $ le kg", "1.32", "kg"),
        ("$2.99/lb", "2.99", "lb"),
        ("2,99 $ / lb", "2.99", "lb"),
        ("2,99 $ la lb", "2.99", "lb"),
        ("2,99 $ ch.", "2.99", "unit"),
        ("$2.99 ea.", "2.99", "unit"),
        ("4.99 $ / dozen", "4.99", "dozen"),
        ("0.25 $/100 ml", "0.25", "100 ml"),
        ("99¢/100 g", "0.99", "100 g"),
        ("1 299,00 $/kg", "1299.00", "kg"),
        ("0,149 $/100 ml", "0.149", "100 ml"),
        ("0,6 ¢/g", "0.006", "g"),
    ],
)
def test_parse_unit_price(text: str, price: str, basis: str) -> None:
    assert parse_unit_price(text) == UnitPrice(Decimal(price), parse_size(basis))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "2,99 $",
        "/kg",
        "free/kg",
        "2/5,00 $",
        "2,99 $/12 x 355 ml",
        "2,99 $/gallon",
        "2 99 $/kg",  # superscript cents flattened: refused, not 299 $
    ],
)
def test_parse_unit_price_refuses(text: str) -> None:
    with pytest.raises(UnitParseError):
        parse_unit_price(text)


def test_quantity_str() -> None:
    assert str(parse_size("1,36 kg")) == "1360 g"
    assert str(parse_size("12 x 355 mL")) == "4260 ml (12 pieces)"
    assert str(parse_size("250 mg")) == "0.25 g"


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("Lait 2 % 4 L", "4 L"),
        ("Tomates en dés 796 ml", "796 ml"),
        ("Oeufs gros 12 un.", "12 un."),
        ("Bière 12 x 355 ml", "12 x 355 ml"),
        ("Pommes Gala 3 lb", "3 lb"),
        ("Tomates en dés (796 ml)", "796 ml"),
        ("Carottes 3 lb (1,36 kg)", "1,36 kg"),
        ("Lentilles vertes 1,8 kg", "1,8 kg"),
        ("Farine de blé entier 2,5kg", "2,5 kg"),
        ("Margarine molle 907 G", "907 g"),
        ("Bananes biologiques (au kg)", "1 kg"),  # sold by weight (review m3 S7)
        ("Boeuf haché mi-maigre /kg", "1 kg"),
        ("Pommes Cortland au lb", "1 lb"),
        ("Poivrons verts le kg", "1 kg"),
        ("Courge musquée (/lb)", "1 lb"),
        ("Concombre anglais ch.", "1 un."),  # sold by the piece (review m4-m5 S2)
        ("Laitue iceberg (unité)", "1 un."),
        ("Cantaloup each", "1 un."),
        ("Céleri /ea", "1 un."),
    ],
)
def test_find_size(name: str, size: str) -> None:
    found = find_size(name)
    assert found is not None
    assert found[1] == parse_size(size)


@pytest.mark.parametrize(
    "name",
    [
        "Biscuits pacanes et érable surgelés",
        "Lait 2%",
        "Oeufs gros 12",
        "Boisson 2 x 6 x 355 ml",  # refused rather than 6 x 355 ml
        "Pain kg",  # a unit without a number is not a size in a name
        "Beurre d'arachide 1 kg 500 g",  # two sizes: ambiguous (review m3 S7)
        "Fromage 500 g au kg",
        "",
    ],
)
def test_find_size_none(name: str) -> None:
    assert find_size(name) is None
