"""Site groups (docs/politeness.md 2.1): the hosts of one company share budgets,
delays and the breaker, because the bot protection of a company often shares its
data between its banners. A host that is not in the table is its own group."""

from urllib.parse import urlsplit

SITE_GROUPS: dict[str, frozenset[str]] = {
    "loblaw": frozenset({"www.maxi.ca", "www.provigo.ca", "api.pcexpress.ca"}),
    "metro": frozenset({"www.metro.ca", "www.superc.ca"}),
    "sobeys": frozenset({"www.iga.net", "www.iga.ca", "l0apusih50-dsn.algolia.net"}),
    "avril": frozenset({"avril.ca"}),
    "statcan": frozenset({"www150.statcan.gc.ca"}),
}
_GROUP_OF = {host: group for group, hosts in SITE_GROUPS.items() for host in hosts}


def site_group(host: str) -> str:
    """
    >>> site_group("www.superc.ca"), site_group("WWW.MAXI.CA"), site_group("example.test")
    ('metro', 'loblaw', 'example.test')
    """
    host = host.lower().rstrip(".")
    return _GROUP_OF.get(host, host)


def group_of_url(url: str) -> str:
    return site_group(urlsplit(url).hostname or "")


def hosts_of_group(group: str) -> frozenset[str]:
    return SITE_GROUPS.get(group, frozenset({group}))
