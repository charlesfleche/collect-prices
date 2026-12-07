"""A product that a keyword search proposes for a basket item (``match search``)."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Candidate:
    source_product_id: str
    name: str
    url: str
    brand: str | None = None
    size_text: str | None = None
    price: str | None = None
