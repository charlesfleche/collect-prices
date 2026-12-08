"""Errors of the http module. The scheduler decides what each one means for a task."""

from collect_prices.errors import CollectPricesError


class NetworkError(CollectPricesError):
    """Base class: the request was not sent, or did not give a usable answer."""


class Blocked(NetworkError):
    """The circuit breaker of the source is open: no request to the source this week."""


class Disallowed(NetworkError):
    """robots.txt disallows the URL. The request was not sent."""


class BudgetExhausted(NetworkError):
    """The run, day or week budget of the host is used up."""


class HostStopped(NetworkError):
    """No more requests to this host in this run: transient errors, a long
    Retry-After, or a robots.txt that cannot be read."""


class RequestFailed(NetworkError):
    """The request got no usable answer: 5xx after retries, another 4xx, too large,
    too many redirects. The task fails."""


class Unreadable(RequestFailed):
    """The answer came, but the adapter cannot read it. The task fails for the rest
    of the ISO week: asking again the same day gets the same page (smoke test 1, B5)."""
