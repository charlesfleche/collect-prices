"""Source adapters and their registry. See docs/adding-a-source.md."""

from collect_prices.sources.avril import AvrilAdapter
from collect_prices.sources.base import Adapter, SourceContext, Unparsable
from collect_prices.sources.iga import IgaAdapter
from collect_prices.sources.manual import ManualAdapter
from collect_prices.sources.metro import MetroAdapter
from collect_prices.sources.pcexpress import PcExpressAdapter
from collect_prices.sources.statcan import StatcanAdapter

# Adapter name (the `adapter` key of [sources.<key>]) -> adapter.
ADAPTERS: dict[str, Adapter] = {
    AvrilAdapter.name: AvrilAdapter(),
    IgaAdapter.name: IgaAdapter(),
    ManualAdapter.name: ManualAdapter(),
    MetroAdapter.name: MetroAdapter(),
    PcExpressAdapter.name: PcExpressAdapter(),
    StatcanAdapter.name: StatcanAdapter(),
}

__all__ = ["ADAPTERS", "Adapter", "SourceContext", "Unparsable"]
