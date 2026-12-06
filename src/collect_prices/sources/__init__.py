"""Source adapters and their registry. See docs/adding-a-source.md."""

from collect_prices.sources.avril import AvrilAdapter
from collect_prices.sources.base import Adapter, SourceContext, Unparsable

# Adapter name (the `adapter` key of [sources.<key>]) -> adapter.
ADAPTERS: dict[str, Adapter] = {
    AvrilAdapter.name: AvrilAdapter(),
}

__all__ = ["ADAPTERS", "Adapter", "SourceContext", "Unparsable"]
