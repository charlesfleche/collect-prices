"""The probe command (docs/politeness.md section 13.5).

A person runs it by hand on the server, to see which candidate sites answer the
server's own network. For each site: robots.txt first, then at most one page if
robots.txt allows it. No retry, at least 10 s between two requests, every request
through the http module with its delays and budgets. A block trips the breaker of the
source and stops that site. A host probed less than 30 days ago is refused without
``--force``. A site whose breaker is open or disabled is never probed again by this
command: a person must reset it first.
"""

import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from collect_prices import db
from collect_prices.http import (
    Blocked,
    BudgetExhausted,
    HostStopped,
    NetworkError,
    PoliteClient,
    SourceSpec,
)
from collect_prices.http.robots import Access

log = logging.getLogger(__name__)

MIN_GAP_SECONDS = 10
PROBE_INTERVAL = timedelta(days=30)


@dataclass(frozen=True, slots=True)
class Site:
    key: str  # the source key, so a block opens the breaker of the right source
    url: str


# docs/research/stores-and-sources.md, section 7.
SITES = (
    Site("maxi", "https://www.maxi.ca/fr"),
    Site("provigo", "https://www.provigo.ca/fr"),
    Site("metro", "https://www.metro.ca/"),
    Site("superc", "https://www.superc.ca/"),
    Site("iga", "https://www.iga.net/"),
    Site("walmart", "https://www.walmart.ca/fr"),
    Site("avril", "https://avril.ca/fr"),
)


@dataclass(frozen=True, slots=True)
class ProbeResult:
    site: str
    host: str
    robots_result: str
    robots_status: int | None
    page_status: int | None
    challenge: bool
    signature: str | None = None
    error: str | None = None


def spec_for(site: Site) -> SourceSpec:
    host = urlsplit(site.url).hostname or ""
    bare = host.removeprefix("www.")
    return SourceSpec(site.key, frozenset({bare, f"www.{bare}"}))


def last_probe(conn: sqlite3.Connection, host: str) -> datetime | None:
    row = conn.execute("SELECT max(at) FROM probes WHERE host = ?", (host,)).fetchone()
    if row[0] is None:
        return None
    return datetime.strptime(row[0], db.TIMESTAMP_FORMAT).replace(tzinfo=UTC)


def is_challenge(signature: str) -> bool:
    """A vendor or CAPTCHA signature, or a redirect to a challenge path. Not a status,
    a redirect to another host or a login page, nor unparsable pages."""
    if signature == "redirect:challenge-path":
        return True
    return not signature.startswith(("status:", "redirect:")) and "unparsable" not in signature


def probe_site(
    conn: sqlite3.Connection, client: PoliteClient, run_id: int, site: Site, *, force: bool
) -> ProbeResult:
    spec = spec_for(site)
    host = urlsplit(site.url).hostname or ""
    now = client.clock.now()
    previous = last_probe(conn, host)
    if previous is not None and now - previous < PROBE_INTERVAL and not force:
        detail = f"probed on {db.format_timestamp(previous)}; use --force"
        return ProbeResult(site.key, host, "not probed", None, None, False, error=detail)
    try:
        client.check_source(spec)
    except Blocked as error:
        return ProbeResult(site.key, host, "not probed", None, None, False, error=str(error))
    if (blocked_by := client.host_blocked_by(host)) is not None:
        detail = f"host blocked after a breaker trip of source {blocked_by}"
        return ProbeResult(site.key, host, "not probed", None, None, False, error=detail)
    blocked_before = conn.execute(
        "SELECT at FROM incidents WHERE source = ? AND kind = 'breaker' AND acknowledged = 0"
        " ORDER BY at DESC",
        (site.key,),
    ).fetchone()
    if blocked_before is not None:
        # Never probe again a site that blocked us, even when its breaker has closed for
        # a new week: a person reads the incident and runs `source reset` first.
        detail = f"blocked on {blocked_before[0]}; run `collect-prices source reset {site.key}`"
        return ProbeResult(site.key, host, "not probed", None, None, False, error=detail)

    robots_result = "allow"
    page_status: int | None = None
    error_text: str | None = None
    try:
        policy = client.robots_policy(spec, host)
        if policy.access is Access.DISALLOW_ALL:
            robots_result = "unreachable"
            error_text = policy.reason
        elif policy.access is Access.ALLOW_ALL:
            robots_result = "unavailable (allow all)"
        if robots_result != "unreachable":
            if policy.allows(site.url):
                response = client.get(spec, site.url, conditional=False)
                page_status = response.status
            else:
                robots_result = "disallow"
    except Blocked as error:
        error_text = str(error)
        if _robots_was_last(conn, run_id, host):
            robots_result = "blocked"
    except (BudgetExhausted, HostStopped, NetworkError) as error:
        error_text = str(error)

    robots_status, page_from_log = _statuses(conn, run_id, spec)
    signature = conn.execute(
        "SELECT signature FROM incidents WHERE run_id = ? AND source = ? AND kind = 'breaker'",
        (run_id, site.key),
    ).fetchone()
    signature = None if signature is None else signature[0]
    # A challenge is a vendor signature; a bare blocking status is a block, not a challenge.
    challenge = signature is not None and is_challenge(signature)
    result = ProbeResult(
        site.key,
        host,
        robots_result,
        robots_status,
        page_status if page_status is not None else page_from_log,
        challenge,
        signature,
        error_text,
    )
    conn.execute(
        """INSERT INTO probes (run_id, at, site, host, robots_result, robots_status, page_url,
           page_status, challenge, signature, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            run_id,
            db.format_timestamp(client.clock.now()),
            result.site,
            result.host,
            result.robots_result,
            result.robots_status,
            site.url,
            result.page_status,
            int(result.challenge),
            result.signature,
            result.error,
        ),
    )
    return result


def _robots_was_last(conn: sqlite3.Connection, run_id: int, host: str) -> bool:
    row = conn.execute(
        "SELECT is_robots FROM http_requests WHERE run_id = ? AND host = ? ORDER BY id DESC",
        (run_id, host),
    ).fetchone()
    return row is not None and row[0] == 1


def _statuses(
    conn: sqlite3.Connection, run_id: int, spec: SourceSpec
) -> tuple[int | None, int | None]:
    """Last robots.txt status and last page status of this run for the site."""
    marks = ", ".join("?" * len(spec.hosts))
    rows = conn.execute(
        f"""SELECT is_robots, status FROM http_requests
            WHERE run_id = ? AND source = ? AND host IN ({marks}) ORDER BY id""",  # noqa: S608
        (run_id, spec.key, *sorted(spec.hosts)),
    ).fetchall()
    robots = [row[1] for row in rows if row[0] == 1]
    pages = [row[1] for row in rows if row[0] == 0]
    return (robots[-1] if robots else None, pages[-1] if pages else None)


def format_table(results: list[ProbeResult]) -> str:
    header = ("site", "host", "robots.txt", "page", "challenge", "detail")
    rows = [
        (
            r.site,
            r.host,
            r.robots_result
            if r.robots_status is None
            else f"{r.robots_result} ({r.robots_status})",
            "-" if r.page_status is None else str(r.page_status),
            "yes" if r.challenge else "no",
            r.signature or r.error or "",
        )
        for r in results
    ]
    widths = [max(len(row[i]) for row in [header, *rows]) for i in range(len(header) - 1)]
    lines = []
    for row in [header, *rows]:
        cells = [cell.ljust(width) for cell, width in zip(row, widths, strict=False)]
        lines.append("  ".join([*cells, row[-1]]).rstrip())
    return "\n".join(lines)
