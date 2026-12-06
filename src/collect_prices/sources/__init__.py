"""Source adapters and their registry. See docs/adding-a-source.md."""

from collect_prices.sources.avril import AvrilAdapter
from collect_prices.sources.base import Adapter, SourceContext, Unparsable
from collect_prices.sources.manual import ManualAdapter
from collect_prices.sources.statcan import StatcanAdapter

# Adapter name (the `adapter` key of [sources.<key>]) -> adapter.
ADAPTERS: dict[str, Adapter] = {
    AvrilAdapter.name: AvrilAdapter(),
    ManualAdapter.name: ManualAdapter(),
    StatcanAdapter.name: StatcanAdapter(),
}

__all__ = ["ADAPTERS", "Adapter", "SourceContext", "Unparsable"]
