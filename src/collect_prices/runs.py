"""Runs: the process lock, the ``runs`` rows and the end-of-run summary."""

import fcntl
import logging
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from collect_prices import db

log = logging.getLogger(__name__)

LOCK_FILE = "collect-prices.lock"


class AlreadyRunning(Exception):
    """Another collect-prices process holds the lock."""


@contextmanager
def process_lock(state_dir: Path) -> Generator[None]:
    """One process at a time (docs/politeness.md section 5): flock on a state file."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / LOCK_FILE).open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise AlreadyRunning(f"another run holds {state_dir / LOCK_FILE}") from error
        try:
            yield
        finally:
            fcntl.flock(file, fcntl.LOCK_UN)


def start_run(conn: sqlite3.Connection, command: str, now: datetime) -> int:
    """Insert the ``runs`` row of a new run. Call it under ``process_lock``.

    A row still ``running`` belongs to a process that died without its ``finally``
    blocks (SIGKILL, power loss). The lock proves that no other run is active, so such
    a row is closed as failed and "interrupted" (review of milestone 2, S3).
    """
    stamp = db.format_timestamp(now)
    closed = conn.execute(
        """UPDATE runs SET status = 'failed', finished_at = max(started_at, ?),
             error_text = 'interrupted' WHERE status = 'running'""",
        (stamp,),
    ).rowcount
    if closed:
        log.warning("runs-interrupted count=%d closed as failed", closed)
    return conn.execute(
        "INSERT INTO runs (command, started_at) VALUES (?, ?) RETURNING id",
        (command, db.format_timestamp(now)),
    ).fetchone()[0]


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    now: datetime,
    *,
    status: str,
    observations: int = 0,
    errors: int = 0,
    error_text: str | None = None,
) -> None:
    requests = conn.execute(
        "SELECT count(*) FROM http_requests WHERE run_id = ?", (run_id,)
    ).fetchone()[0]
    conn.execute(
        """UPDATE runs SET finished_at = ?, status = ?, observations_count = ?,
           errors_count = ?, error_text = ?, requests_count = ? WHERE id = ?""",
        (db.format_timestamp(now), status, observations, errors, error_text, requests, run_id),
    )


def log_summary(conn: sqlite3.Connection, run_id: int) -> None:
    """One INFO line per host with the counts of section 11.2."""
    rows = conn.execute(
        """SELECT host, count(*) AS requests,
             count(*) FILTER (WHERE status BETWEEN 200 AND 299) AS s2xx,
             count(*) FILTER (WHERE status = 304) AS s304,
             count(*) FILTER (WHERE status BETWEEN 300 AND 399 AND status != 304) AS s3xx,
             count(*) FILTER (WHERE status BETWEEN 400 AND 499) AS s4xx,
             count(*) FILTER (WHERE status >= 500) AS s5xx,
             count(*) FILTER (WHERE error_kind IS NOT NULL) AS errors,
             sum(bytes) AS bytes, sum(slept_ms) AS slept_ms
           FROM http_requests WHERE run_id = ? GROUP BY host ORDER BY host""",
        (run_id,),
    ).fetchall()
    for row in rows:
        log.info(
            "summary run=%d host=%s requests=%d 2xx=%d 304=%d 3xx=%d 4xx=%d 5xx=%d"
            " network_errors=%d bytes=%d slept_s=%.0f",
            run_id, row["host"], row["requests"], row["s2xx"], row["s304"], row["s3xx"],
            row["s4xx"], row["s5xx"], row["errors"], row["bytes"], row["slept_ms"] / 1000,
        )  # fmt: skip
