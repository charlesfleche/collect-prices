"""node_exporter textfile metrics (docs/politeness.md section 11.3).

The file is written to a temporary file in the same directory, then renamed, so
node_exporter never reads half a file.
"""

import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from collect_prices import db
from collect_prices.http.clock import iso_week, week_start


@dataclass(frozen=True, slots=True)
class RunInfo:
    ended_at: datetime
    duration_seconds: float
    success: bool


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _status_class(status: int | None) -> str:
    if status is None:
        return "error"
    if status == 304:
        return "304"
    return f"{status // 100}xx"


def render(conn: sqlite3.Connection, run: RunInfo) -> str:
    now = run.ended_at
    week = iso_week(now)
    lines: list[str] = []

    def metric(name: str, kind: str, help_text: str, samples: list[tuple[str, float]]) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {kind}")
        lines.extend(f"{name}{labels} {value:g}" for labels, value in samples)

    metric(
        "collect_prices_last_run_timestamp_seconds",
        "gauge",
        "End time of the last run.",
        [("", now.timestamp())],
    )
    metric(
        "collect_prices_last_run_success",
        "gauge",
        "1 if the last run ended without an unexpected error.",
        [("", 1 if run.success else 0)],
    )
    metric(
        "collect_prices_last_run_duration_seconds",
        "gauge",
        "Length of the last run.",
        [("", run.duration_seconds)],
    )

    requests: dict[tuple[str, str], int] = {}
    for host, status in conn.execute(
        "SELECT host, status FROM http_requests WHERE started_at >= ?",
        (db.format_timestamp(week_start(now)),),
    ):
        key = (host, _status_class(status))
        requests[key] = requests.get(key, 0) + 1
    metric(
        "collect_prices_week_requests",
        "gauge",
        "Requests this ISO week, by status class.",
        [(f'{{host="{_label(h)}",class="{c}"}}', n) for (h, c), n in sorted(requests.items())],
    )

    tasks = conn.execute(
        "SELECT source, state, count(*) FROM tasks WHERE iso_week = ? GROUP BY source, state"
        " ORDER BY source, state",
        (week,),
    ).fetchall()
    metric(
        "collect_prices_week_tasks",
        "gauge",
        "Tasks this ISO week, by state.",
        [(f'{{source="{_label(s)}",state="{st}"}}', n) for s, st, n in tasks],
    )
    totals: dict[str, list[int]] = {}
    for source, state, count in tasks:
        total = totals.setdefault(source, [0, 0])
        total[1] += count
        if state in {"done", "not_modified"}:
            total[0] += count
    metric(
        "collect_prices_week_progress_ratio",
        "gauge",
        "Done tasks divided by all tasks.",
        [(f'{{source="{_label(s)}"}}', d / t) for s, (d, t) in sorted(totals.items()) if t],
    )

    breakers = conn.execute("SELECT source, breaker FROM source_state ORDER BY source").fetchall()
    metric(
        "collect_prices_breaker_open",
        "gauge",
        "1 if the breaker is open or the source is disabled.",
        [(f'{{source="{_label(s)}"}}', 0 if b == "closed" else 1) for s, b in breakers],
    )

    ages = []
    for host, fetched_at in conn.execute(
        "SELECT host, robots_fetched_at FROM host_state WHERE robots_fetched_at IS NOT NULL"
        " ORDER BY host"
    ):
        fetched = datetime.strptime(fetched_at, db.TIMESTAMP_FORMAT).replace(tzinfo=UTC)
        ages.append((f'{{host="{_label(host)}"}}', (now - fetched).total_seconds()))
    metric("collect_prices_robots_age_seconds", "gauge", "Age of the cached robots.txt.", ages)

    open_incidents = conn.execute(
        "SELECT count(*) FROM incidents WHERE acknowledged = 0"
    ).fetchone()[0]
    metric(
        "collect_prices_incidents_open",
        "gauge",
        "Incidents not acknowledged.",
        [("", open_incidents)],
    )
    return "\n".join(lines) + "\n"


def write_textfile(path: Path, content: str) -> None:
    """Write atomically: a temporary file in the same directory, then a rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(content)
        os.chmod(temporary, 0o644)  # node_exporter runs as another user
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
