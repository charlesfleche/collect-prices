"""The base class of the expected failures.

The command line prints one line for a ``CollectPricesError`` (a bad file, a wrong
configuration, a blocked site) and exits with 1. Any other exception is a bug: it
keeps its traceback (review of milestone 2, S5).
"""


class CollectPricesError(Exception):
    """An expected failure, caused by the input, the configuration or the outside world."""


class UsageError(CollectPricesError, ValueError):
    """A wrong argument on the command line, such as an unknown site."""
