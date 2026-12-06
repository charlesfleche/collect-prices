from decimal import Decimal

import pytest

from collect_prices.money import PriceParseError, from_cents, parse_price, to_cents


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


@pytest.mark.parametrize("text", ["", "$", "free", "2/5,00 $", "2 for $5", "-2.99", "2,99 €"])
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
