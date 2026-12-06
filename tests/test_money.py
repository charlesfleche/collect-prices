from decimal import Decimal

import pytest

from collect_prices.money import (
    Multibuy,
    PriceParseError,
    decimal_text,
    from_cents,
    parse_amount,
    parse_multibuy,
    parse_price,
    to_cents,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2,99 $", "2.99"),
        ("2,99\u00a0$", "2.99"),
        ("2,99$", "2.99"),
        ("$2.99", "2.99"),
        ("$ 2.99", "2.99"),
        ("2.99", "2.99"),
        ("12", "12"),
        ("12 $", "12"),
        ("1 299,00 $", "1299.00"),
        ("1\u202f299,00\u00a0$", "1299.00"),
        ("99¢", "0.99"),
        ("99 ¢", "0.99"),
        ("CA$2.99", "2.99"),
        ("2.99 CAD", "2.99"),
    ],
)
def test_parse_price(text: str, expected: str) -> None:
    assert parse_price(text) == Decimal(expected)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "$",
        "free",
        "2/5,00 $",
        "2 for $5",
        "-2.99",
        "2,99 €",
        # Review B1: digits split by a space that are not a strict thousands group
        "2 99 $",
        "12 34 $",
        "1 2345 $",
        "01 299 $",
        # Review Q4: a shelf price has at most two decimals
        "$1,299",
        "2.999",
    ],
)
def test_parse_price_refuses(text: str) -> None:
    with pytest.raises(PriceParseError):
        parse_price(text)


@pytest.mark.parametrize(
    ("amount", "cents"),
    [
        ("2.99", 299),
        ("0", 0),
        ("5.98", 598),
        ("4.387199982716990268046007908", 439),
        ("1.625", 163),  # half up, as on a shelf label
        ("1.6249", 162),
        ("2.005", 201),
    ],
)
def test_to_cents(amount: str, cents: int) -> None:
    assert to_cents(Decimal(amount)) == cents


def test_from_cents() -> None:
    assert from_cents(299) == Decimal("2.99")
    assert str(from_cents(500)) == "5.00"
    assert to_cents(from_cents(12345)) == 12345


def test_parse_amount_allows_more_decimals() -> None:
    assert parse_amount("0,149 $") == Decimal("0.149")
    assert parse_amount("0,6 ¢") == Decimal("0.006")
    with pytest.raises(PriceParseError):
        parse_amount("0,149 $", max_decimals=2)


@pytest.mark.parametrize(
    ("text", "count", "total"),
    [
        ("2/5,00 $", 2, "5.00"),
        ("2 / 5 $", 2, "5"),
        ("2 pour 5,00 $", 2, "5.00"),
        ("2 POUR 5 $", 2, "5"),
        ("3 pour 10 $", 3, "10"),
        ("2 for $5", 2, "5"),
        ("2/$5.00", 2, "5.00"),
        ("2\u00a0pour\u00a05,00\u00a0$", 2, "5.00"),
        ("2 pour 5", 2, "5"),  # "pour" is clear without a sign
    ],
)
def test_parse_multibuy(text: str, count: int, total: str) -> None:
    assert parse_multibuy(text) == Multibuy(count, Decimal(total))


@pytest.mark.parametrize(
    "text",
    [
        "", "2,99 $", "1/2,99 $", "2/2 99 $", "2 pour", "deux pour 5 $",
        "2/0 $", "2 pour 0,00 $",  # a total of 0 (review of milestone 1, S6 follow-up)
        "2/5", "12/25",  # a slash without a $ sign can be a date
    ],
)  # fmt: skip
def test_parse_multibuy_refuses(text: str) -> None:
    with pytest.raises(PriceParseError):
        parse_multibuy(text)


def test_multibuy_each() -> None:
    assert parse_multibuy("3 pour 10 $").each.quantize(Decimal("0.0001")) == Decimal("3.3333")


@pytest.mark.parametrize(
    ("value", "text"),
    [("1360.00", "1360"), ("1.36E+3", "1360"), ("0.0060", "0.006"), ("0", "0"), ("2.50", "2.5")],
)
def test_decimal_text(value: str, text: str) -> None:
    assert decimal_text(Decimal(value)) == text


@pytest.mark.parametrize("value", ["-1", "NaN", "Infinity"])
def test_decimal_text_refuses(value: str) -> None:
    with pytest.raises(ValueError, match="non-negative"):
        decimal_text(Decimal(value))
