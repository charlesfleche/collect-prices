"""The manual source: shelf prices that a person reads in a store and types in a CSV.

Each visited store is its own source with ``adapter = "manual"``. It sends no
request; ``collect-prices import-manual FILE`` records its prices (see
``collect_prices.manual``).
"""

from typing import ClassVar

from collect_prices.scheduler import SourceJob
from collect_prices.sources.base import SourceContext


class ManualAdapter:
    name: ClassVar[str] = "manual"
    uses_network: ClassVar[bool] = False

    def job(self, context: SourceContext) -> SourceJob | None:
        return None

    def is_product_url(self, url: str) -> bool:
        return url.startswith(("https://", "http://"))

    def product_id_from_url(self, url: str) -> str:
        return url
