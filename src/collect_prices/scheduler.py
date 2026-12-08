"""Spread the weekly work over the week (docs/politeness.md section 6.2).

Each enabled source has one task list per ISO week, built from the accepted product
matches. At each run, for each source:

1. Close the lists of past weeks: their pending tasks become ``skipped`` ("week ended").
2. Create the list of the current week, or bring it in line with the accepted
   matches: new matches join it, pending tasks of removed matches are skipped.
3. Reset the tasks left ``running`` by an interrupted run to ``pending``.
4. ``quota = min(ceil(pending / runs_left), budget left)``, where ``runs_left`` counts
   the planned timer starts until the end of the week, this run included.
5. Run ``quota`` pending tasks, picked at random, one by one through the http module.

A task becomes ``done`` only in the transaction that saves its observation: the
executor calls ``finish_task`` there. A run that stops loses at most one task, which
the next run does again. There is no "collect everything now" path.
"""

import logging
import math
import random
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from collect_prices import db
from collect_prices.http import (
    Blocked,
    BudgetExhausted,
    Disallowed,
    HostStopped,
    PoliteClient,
    RequestFailed,
    SourceSpec,
    Unreadable,
)
from collect_prices.http.clock import MONTREAL, iso_week, local, week_end

log = logging.getLogger(__name__)

# robots.txt fetches per host and week (a 24 h cache), counted in the week budget.
ROBOTS_PER_WEEK = 7
WEEK_BUDGET_WARNING = 0.8

FINAL_STATES = frozenset({"done", "not_modified", "gone"})


@dataclass(frozen=True, slots=True)
class Task:
    id: int
    source: str
    iso_week: str
    product_id: int | None
    url: str
    failures: int


# Runs one task. First the fetch through the client, outside any transaction (the
# client writes its request log and breaker state at once, and refuses to run inside
# a transaction). Then one transaction saves the observation and calls finish_task.
# Returns the final state, or None if it called finish_task itself.
Executor = Callable[[Task], str | None]


@dataclass(frozen=True, slots=True)
class SourceJob:
    spec: SourceSpec
    # (product id, URL) of each accepted match; product id None for a data file.
    candidates: Sequence[tuple[int | None, str]]
    execute: Executor


@dataclass(slots=True)
class Plan:
    source: str
    week: str
    pending: int
    runs_left: int
    budget_left: int
    quota: int
    tasks: list[Task] = field(default_factory=list)


@dataclass(slots=True)
class SourceResult:
    source: str
    done: int = 0  # tasks that reached a final state, "gone" included
    observed: int = 0  # tasks that recorded an observation: done and not_modified
    failed: int = 0
    stopped_by: str | None = None


def runs_left(now: datetime, timer_starts: Iterable[str]) -> int:
    """Planned starts from ``now`` to the end of the ISO week, this run included."""
    end = week_end(now)
    today = local(now).date()
    count = 1
    for day in range((end.astimezone(MONTREAL).date() - today).days + 1):
        date = today + timedelta(days=day)
        for start in timer_starts:
            hour, minute = (int(part) for part in start.split(":"))
            moment = datetime.combine(date, time(hour, minute), tzinfo=MONTREAL)
            if now < moment < end:
                count += 1
    return count


def match_candidates(conn: sqlite3.Connection, source_key: str) -> list[tuple[int | None, str]]:
    """Product URLs of the accepted matches of a source, one per product."""
    rows = conn.execute(
        """SELECT DISTINCT p.id, p.url FROM item_matches m
           JOIN products p ON p.id = m.product_id
           JOIN sources s ON s.id = p.source_id
           JOIN basket_items b ON b.item_id = m.item_id
           WHERE s.key = ? AND p.url IS NOT NULL AND b.active = 1
             AND m.removed_at IS NULL
           ORDER BY p.id""",
        (source_key,),
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def prepare_week(
    conn: sqlite3.Connection,
    job: SourceJob,
    now: datetime,
    week_budget: int,
) -> str:
    """Steps 1 to 3 of the module docstring. Return the current ISO week."""
    with db.transaction(conn):
        return _prepare_week(conn, job, now, week_budget)


def preview(
    conn: sqlite3.Connection,
    client: PoliteClient,
    job: SourceJob,
    *,
    timer_starts: Sequence[str],
    rng: random.Random,
    week_budget: int,
) -> Plan:
    """The plan of this run without any change to the database (``--dry-run``)."""
    with db.rolled_back(conn):
        return preview_in_transaction(
            conn, client, job, timer_starts=timer_starts, rng=rng, week_budget=week_budget
        )


def preview_in_transaction(
    conn: sqlite3.Connection,
    client: PoliteClient,
    job: SourceJob,
    *,
    timer_starts: Sequence[str],
    rng: random.Random,
    week_budget: int,
) -> Plan:
    """``preview`` inside the caller's ``db.rolled_back`` block."""
    if not conn.in_transaction:
        raise RuntimeError("preview_in_transaction() needs a db.rolled_back() block")
    _prepare_week(conn, job, client.clock.now(), week_budget)
    return plan(conn, client, job, timer_starts, rng)


def _sync_week_list(
    conn: sqlite3.Connection, job: SourceJob, week: str, stamp: str, week_budget: int
) -> None:
    """Make the task list of the week follow the accepted matches (review m2, Q3).

    A match accepted during the week joins the list at the next run, and the quota
    of each run is computed again from the pending tasks. A pending task whose match
    is gone (removed, or its basket item made inactive) becomes ``skipped``. Tasks
    already run this week stay as they are.
    """
    key = job.spec.key
    by_url: dict[str, list[int | None]] = {}
    for product_id, url in job.candidates:
        by_url.setdefault(url, []).append(product_id)
    for url, products in by_url.items():
        if len(products) > 1:
            # One request serves one product: the others get no observation (m2, N5).
            log.warning(
                "duplicate-url source=%s url=%s products=%s: only the first one is read;"
                " fix the matches",
                key,
                url,
                products,
            )
    known = {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT url, state FROM tasks WHERE source = ? AND iso_week = ?", (key, week)
        )
    }
    new = [(key, week, products[0], url, stamp) for url, products in by_url.items()
           if url not in known]  # fmt: skip
    conn.executemany(
        """INSERT INTO tasks (source, iso_week, product_id, url, updated_at)
           VALUES (?, ?, ?, ?, ?)""",
        new,
    )
    removed = [url for url, state in known.items() if url not in by_url and state == "pending"]
    conn.executemany(
        """UPDATE tasks SET state = 'skipped', reason = 'match removed', updated_at = ?
           WHERE source = ? AND iso_week = ? AND url = ?""",
        [(stamp, key, week, url) for url in removed],
    )
    if not known:
        log.info("week-list source=%s week=%s tasks=%d", key, week, len(new))
    elif new or removed:
        log.info("week-list-changed source=%s added=%d removed=%d", key, len(new), len(removed))
    if not known or new:
        # robots.txt (about 7 a week per host) and retries share the week budget:
        # warn at 80 % of it (politeness review m3 N2).
        count = len(by_url) + ROBOTS_PER_WEEK
        if count > week_budget * WEEK_BUDGET_WARNING:
            log.warning(
                "week-list-too-long source=%s tasks=%d (with robots.txt) week_budget=%d:"
                " more than 80 %%, shorten the list or raise network.requests_per_week"
                " (within the hard limit)",
                key,
                count,
                week_budget,
            )


def _prepare_week(conn: sqlite3.Connection, job: SourceJob, now: datetime, week_budget: int) -> str:
    week = iso_week(now)
    stamp = db.format_timestamp(now)
    key = job.spec.key
    closed = conn.execute(
        """UPDATE tasks SET state = 'skipped', reason = 'week ended', updated_at = ?
           WHERE source = ? AND iso_week < ? AND state IN ('pending', 'running')""",
        (stamp, key, week),
    ).rowcount
    _sync_week_list(conn, job, week, stamp, week_budget)
    reset = conn.execute(
        """UPDATE tasks SET state = 'pending', updated_at = ?
           WHERE source = ? AND iso_week = ? AND state = 'running'""",
        (stamp, key, week),
    ).rowcount
    if closed:
        log.info("week-ended source=%s skipped=%d", key, closed)
    if reset:
        log.warning("interrupted source=%s tasks_reset=%d", key, reset)
    return week


def plan(
    conn: sqlite3.Connection,
    client: PoliteClient,
    job: SourceJob,
    timer_starts: Sequence[str],
    rng: random.Random,
    *,
    budget_share: int = 1,
) -> Plan:
    """Compute the quota of this run and pick the tasks (steps 4 and 5).

    ``budget_share`` is the number of sources still to run on the same hosts in
    this run, this one included: each gets its share of the run budget left, so
    the first store of a banner cannot take the budget of the second every run.
    """
    now = client.clock.now()
    week = iso_week(now)
    rows = conn.execute(
        """SELECT id, source, iso_week, product_id, url, failures FROM tasks
           WHERE source = ? AND iso_week = ? AND state = 'pending' ORDER BY id""",
        (job.spec.key, week),
    ).fetchall()
    pending = [Task(*row) for row in rows]
    left = runs_left(now, timer_starts)
    budget = min((client.budget_left(host) for host in sorted(job.spec.hosts)), default=0)
    budget = math.ceil(budget / max(1, budget_share))
    quota = max(0, min(math.ceil(len(pending) / left), budget))
    chosen = rng.sample(pending, quota)
    result = Plan(job.spec.key, week, len(pending), left, budget, quota, chosen)
    log.info(
        "plan source=%s week=%s pending=%d runs_left=%d quota=%d budget_left=%d",
        result.source,
        week,
        result.pending,
        left,
        quota,
        budget,
    )
    return result


def finish_task(
    conn: sqlite3.Connection, task: Task, state: str, now: datetime, reason: str | None = None
) -> None:
    """Record the final state of a task. Call it in the observation's transaction."""
    if state not in FINAL_STATES:
        raise ValueError(f"not a final task state: {state}")
    conn.execute(
        "UPDATE tasks SET state = ?, reason = ?, updated_at = ? WHERE id = ?",
        (state, reason, db.format_timestamp(now), task.id),
    )


def _set_state(
    conn: sqlite3.Connection, task: Task, state: str, now: datetime, reason: str | None = None
) -> None:
    conn.execute(
        "UPDATE tasks SET state = ?, reason = ?, updated_at = ? WHERE id = ?",
        (state, reason, db.format_timestamp(now), task.id),
    )


def _fail(
    conn: sqlite3.Connection, task: Task, now: datetime, reason: str, *, final: bool = False
) -> None:
    """A failed task goes back to pending once in the week; the second failure stays.
    ``final``: an unreadable page fails at once, until the next week (smoke test 1, B5)."""
    state = "pending" if task.failures == 0 and not final else "failed"
    conn.execute(
        """UPDATE tasks SET state = ?, failures = failures + 1, reason = ?, updated_at = ?
           WHERE id = ?""",
        (state, reason, db.format_timestamp(now), task.id),
    )


def _skip_pending(
    conn: sqlite3.Connection, source: str, week: str, now: datetime, reason: str
) -> None:
    conn.execute(
        """UPDATE tasks SET state = 'skipped', reason = ?, updated_at = ?
           WHERE source = ? AND iso_week = ? AND state IN ('pending', 'running')""",
        (reason, db.format_timestamp(now), source, week),
    )


def run_plan(
    conn: sqlite3.Connection, client: PoliteClient, job: SourceJob, the_plan: Plan
) -> SourceResult:
    """Run the chosen tasks one by one. Stop early on a block or a used-up budget."""
    result = SourceResult(job.spec.key)
    clock = client.clock
    for task in the_plan.tasks:
        _set_state(conn, task, "running", clock.now())
        try:
            state = job.execute(task)
        except Blocked as error:
            _skip_pending(conn, task.source, task.iso_week, clock.now(), f"breaker: {error}")
            result.stopped_by = "blocked"
            break
        except (BudgetExhausted, HostStopped) as error:
            _set_state(conn, task, "pending", clock.now(), str(error))
            result.stopped_by = type(error).__name__
            break
        except Disallowed as error:
            _set_state(conn, task, "skipped", clock.now(), str(error))
            result.failed += 1
            continue
        except Unreadable as error:
            _fail(conn, task, clock.now(), str(error), final=True)
            result.failed += 1
            continue
        except RequestFailed as error:
            _fail(conn, task, clock.now(), str(error))
            result.failed += 1
            continue
        except Exception as error:
            # A bug in an adapter: stop the source so it cannot burn the budget.
            log.exception("task-error source=%s task=%d", task.source, task.id)
            _fail(conn, task, clock.now(), f"{type(error).__name__}: {error}")
            result.failed += 1
            result.stopped_by = "error"
            break
        row = conn.execute("SELECT state FROM tasks WHERE id = ?", (task.id,)).fetchone()
        if row[0] == "running":
            if state is None:
                raise RuntimeError(f"executor left task {task.id} running and returned None")
            finish_task(conn, task, state, clock.now())
            row = (state,)
        result.done += 1
        if row[0] in {"done", "not_modified"}:
            result.observed += 1
    return result


def run_source(
    conn: sqlite3.Connection,
    client: PoliteClient,
    job: SourceJob,
    *,
    timer_starts: Sequence[str],
    rng: random.Random,
    week_budget: int,
    budget_share: int = 1,
) -> SourceResult:
    """Prepare the week, plan and run one source."""
    try:
        client.check_source(job.spec)
    except Blocked as error:
        prepare_week(conn, job, client.clock.now(), week_budget)
        _skip_pending(conn, job.spec.key, iso_week(client.clock.now()), client.clock.now(),
                      f"breaker: {error}")  # fmt: skip
        log.warning("source-blocked source=%s reason=%s", job.spec.key, error)
        return SourceResult(job.spec.key, stopped_by="blocked")
    prepare_week(conn, job, client.clock.now(), week_budget)
    the_plan = plan(conn, client, job, timer_starts, rng, budget_share=budget_share)
    return run_plan(conn, client, job, the_plan)
