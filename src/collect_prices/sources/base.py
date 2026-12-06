"""The source interface. Adding a store is one adapter module plus one config entry.

See docs/adding-a-source.md.
"""

import sqlite3
from dataclasses import dataclass
from typing import ClassVar, Protocol

from collect_prices.config import Config, SourceConfig
from collect_prices.http import PoliteClient
from collect_prices.scheduler import SourceJob


class Unparsable(Exception):
    """The page has no reliable price. It counts for the breaker (politeness 9.1)."""


@dataclass(frozen=True, slots=True)
class SourceContext:
    conn: sqlite3.Connection
    config: Config
    source: SourceConfig
    source_id: int
    run_id: int
    client: PoliteClient


class Adapter(Protocol):
    """What the registry needs from an adapter."""

    name: ClassVar[str]
    # True if the adapter reads a web site through the http module. Its matches then
    # need a product URL.
    uses_network: ClassVar[bool]

    def job(self, context: SourceContext) -> SourceJob | None:
        """The weekly work of the source, or None if it has no network work.

        It only reads the database: it never sends a request. Only the executor of
        the job sends, so ``collect --dry-run`` sends nothing (politeness review, Q1).
        """
        ...

    def is_product_url(self, url: str) -> bool:
        """True for a URL that can be a product page of this source."""
        ...

    def product_id_from_url(self, url: str) -> str:
        """The product id of the source for a product URL (the matches file default)."""
        ...
