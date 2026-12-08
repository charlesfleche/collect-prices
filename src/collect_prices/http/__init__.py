"""The only way for code to reach the network (docs/politeness.md).

No module outside this package creates an HTTP client, sleeps, or reads the clock for
a network decision; ``tests/test_network_isolation.py`` enforces it.
"""

from httpx import BaseTransport as Transport

from collect_prices.http.client import HTML_ACCEPT, PoliteClient, Response, SourceSpec
from collect_prices.http.clock import Clock, SystemClock
from collect_prices.http.errors import (
    Blocked,
    BudgetExhausted,
    Disallowed,
    HostStopped,
    NetworkError,
    RequestFailed,
    Unreadable,
)
from collect_prices.http.groups import site_group

__all__ = [
    "HTML_ACCEPT",
    "Blocked",
    "BudgetExhausted",
    "Clock",
    "Disallowed",
    "HostStopped",
    "NetworkError",
    "PoliteClient",
    "RequestFailed",
    "Response",
    "SourceSpec",
    "SystemClock",
    "Transport",
    "Unreadable",
    "site_group",
]
