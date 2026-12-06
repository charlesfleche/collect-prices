"""robots.txt rules (RFC 9309) for the product token ``collect-prices``.

protego is an RFC 9309 parser with ``*`` and ``$`` wildcards, longest match, and
``Allow`` winning a tie. ``urllib.robotparser`` supports none of these and must not be
used (docs/politeness.md section 4.2).
"""

from enum import StrEnum

from protego import Protego

PRODUCT_TOKEN = "collect-prices"
# RFC 9309 section 2.5: parse at least the first 500 KiB.
MAX_ROBOTS_BYTES = 500 * 1024


class Access(StrEnum):
    RULES = "rules"  # a 2xx robots.txt: obey its rules
    ALLOW_ALL = "allow_all"  # 404, 410, other 4xx: "unavailable"
    DISALLOW_ALL = "disallow_all"  # unreachable, too many redirects, blocked


class RobotsPolicy:
    """What robots.txt lets the collector fetch on one host."""

    def __init__(self, access: Access, reason: str, body: str | None = None) -> None:
        self.access = access
        self.reason = reason
        self.body = body
        self._parser = Protego.parse(body or "") if access is Access.RULES else None

    def allows(self, url: str) -> bool:
        if self._parser is None:
            return self.access is Access.ALLOW_ALL
        return self._parser.can_fetch(url, PRODUCT_TOKEN)

    @property
    def crawl_delay(self) -> float | None:
        if self._parser is None:
            return None
        delay = self._parser.crawl_delay(PRODUCT_TOKEN)
        return None if delay is None else float(delay)

    @property
    def sitemaps(self) -> list[str]:
        """The Sitemap lines of robots.txt, in file order."""
        if self._parser is None:
            return []
        return list(self._parser.sitemaps)

    def __repr__(self) -> str:
        return f"RobotsPolicy({self.access}, {self.reason!r})"


def decode_robots(body: bytes) -> str:
    return body[:MAX_ROBOTS_BYTES].decode("utf-8", errors="replace")
