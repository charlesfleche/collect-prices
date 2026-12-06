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
    IdentificationError,
    NetworkError,
    RequestFailed,
)

__all__ = [
    "HTML_ACCEPT",
    "Blocked",
    "BudgetExhausted",
    "Clock",
    "Disallowed",
    "HostStopped",
    "IdentificationError",
    "NetworkError",
    "PoliteClient",
    "RequestFailed",
    "Response",
    "SourceSpec",
    "SystemClock",
    "Transport",
]
