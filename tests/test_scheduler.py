"""The weekly spread of docs/politeness.md section 6.2, simulated with a fake clock."""

import random
import sqlite3
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeClock, FakeWeb, html, robots

from collect_prices import db, scheduler
from collect_prices.config import DEFAULT_TIMER_STARTS, Config, NetworkConfig
from collect_prices.http import PoliteClient, SourceSpec
from collect_prices.http.clock import MONTREAL

AVRIL = SourceSpec("avril", frozenset({"avril.ca"}))
NETWORK = NetworkConfig(
    contact_url="https://prices.owner.test/about", contact_email="me@owner.test"
)
# Monday 2026-12-07, 00:00 in Montreal.
MONDAY = datetime(2026, 12, 7, tzinfo=MONTREAL).astimezone(UTC)


def urls(count: int) -> list[str]:
    return [f"https://avril.ca/fr/product-{n}.html" for n in range(count)]


class World:
    def __init__(self, tmp: Path, task_count: int, network: NetworkConfig = NETWORK) -> None:
        self.conn = db.open_database(":memory:")
        self.clock = FakeClock(MONDAY)
        self.web = FakeWeb(self.clock, {"https://avril.ca/robots.txt": robots()})
        for url in urls(task_count):
            self.web.routes[url] = html()
        self.config = Config(tmp / "state", tmp / "db", tmp / "b.csv", network)
        self.rng = random.Random(42)
        self.candidates: list[tuple[int | None, str]] = [(None, url) for url in urls(task_count)]
        self.tasks_per_run: list[int] = []

    def client(self) -> PoliteClient:
        run_id = self.conn.execute(
            "INSERT INTO runs (command, started_at) VALUES ('collect', ?) RETURNING id",
            (db.format_timestamp(self.clock.now()),),
        ).fetchone()[0]
        return PoliteClient(
            self.conn, self.config, run_id, clock=self.clock, rng=self.rng,
            transport=self.web.transport,
        )  # fmt: skip

    def run(self, execute: scheduler.Executor | None = None) -> scheduler.SourceResult:
        with self.client() as client:

            def fetch(task: scheduler.Task) -> str:
                response = client.get(AVRIL, task.url)
                return "not_modified" if response.not_modified else "done"

            job = scheduler.SourceJob(AVRIL, self.candidates, execute or fetch)
            result = scheduler.run_source(
                self.conn,
                client,
                job,
                timer_starts=DEFAULT_TIMER_STARTS,
                rng=self.rng,
                week_budget=self.config.network.requests_per_week,
            )
        self.tasks_per_run.append(result.done + result.failed)
        return result

    def run_at(self, moment: datetime) -> scheduler.SourceResult:
        if moment > self.clock.now():
            self.clock.advance((moment - self.clock.now()).total_seconds())
        return self.run()

    def states(self, week: str = "2026-W50") -> Counter[str]:
        rows = self.conn.execute("SELECT state FROM tasks WHERE iso_week = ?", (week,))
        return Counter(row[0] for row in rows)

    def timer_times(self, days: range) -> list[datetime]:
        times = []
        for day in days:
            for start in DEFAULT_TIMER_STARTS:
                hour, minute = (int(part) for part in start.split(":"))
                local = datetime(2026, 12, 7 + day, hour, minute, tzinfo=MONTREAL)
                times.append(local.astimezone(UTC) + timedelta(minutes=self.rng.uniform(0, 50)))
        return times


def test_runs_left() -> None:
    assert scheduler.runs_left(MONDAY, DEFAULT_TIMER_STARTS) == 29
    after_first = MONDAY + timedelta(hours=1, minutes=30)
    assert scheduler.runs_left(after_first, DEFAULT_TIMER_STARTS) == 28
    sunday_evening = MONDAY + timedelta(days=6, hours=20)
    assert scheduler.runs_left(sunday_evening, DEFAULT_TIMER_STARTS) == 1
    assert scheduler.runs_left(sunday_evening - timedelta(hours=6), DEFAULT_TIMER_STARTS) == 2


def test_a_week_of_150_tasks_and_28_starts_is_spread_evenly(tmp_path: Path) -> None:
    world = World(tmp_path, 150)
    for moment in world.timer_times(range(7)):
        world.run_at(moment)
    assert world.states() == Counter({"done": 150})
    assert len(world.tasks_per_run) == 28
    assert max(world.tasks_per_run) <= 7
    assert min(world.tasks_per_run[:-3]) >= 4  # no idle run before the end of the week
    per_day = Counter(
        datetime.fromisoformat(row[0]).astimezone(MONTREAL).date()
        for row in world.conn.execute("SELECT started_at FROM http_requests")
    )
    assert max(per_day.values()) <= 40


def test_a_missed_day_does_not_exceed_the_day_budget(tmp_path: Path) -> None:
    world = World(tmp_path, 240, replace_network(requests_per_week=1000))
    times = world.timer_times(range(7))
    for moment in times[:4] + times[12:]:  # Tuesday and Wednesday missed
        world.run_at(moment)
    per_day = Counter(
        datetime.fromisoformat(row[0]).astimezone(MONTREAL).date()
        for row in world.conn.execute("SELECT started_at FROM http_requests")
    )
    assert max(per_day.values()) <= 40
    assert max(world.tasks_per_run) <= 15


def replace_network(**values: int) -> NetworkConfig:
    return replace(NETWORK, **values)


def test_an_interrupted_run_loses_at_most_one_task(tmp_path: Path) -> None:
    world = World(tmp_path, 20)
    calls = []

    def crash_on_third(task: scheduler.Task) -> str:
        calls.append(task)
        if len(calls) == 3:
            raise KeyboardInterrupt  # the process stops in the middle of a task
        return "done"

    world.clock.advance((6 * 24 + 8) * 3600)  # Sunday 08:00: 3 runs left, quota 7
    with pytest.raises(KeyboardInterrupt):
        world.run(crash_on_third)
    assert world.states() == Counter({"pending": 17, "done": 2, "running": 1})
    world.clock.advance(4 * 3600)
    world.run()
    states = world.states()
    assert states["running"] == 0
    assert states["done"] + states["pending"] == 20


def test_week_end_skips_pending_tasks_and_new_week_starts_fresh(tmp_path: Path) -> None:
    world = World(tmp_path, 10)
    world.run_at(MONDAY + timedelta(hours=2))
    world.run_at(MONDAY + timedelta(days=7, hours=2))
    old = world.states("2026-W50")
    assert old["pending"] == 0
    assert old["skipped"] == 10 - old["done"]
    reasons = {
        row[0] for row in world.conn.execute("SELECT reason FROM tasks WHERE state = 'skipped'")
    }
    assert reasons == {"week ended"}
    assert sum(world.states("2026-W51").values()) == 10


def test_week_list_longer_than_budget_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    world = World(tmp_path, 30, replace_network(requests_per_week=20))
    world.run_at(MONDAY + timedelta(hours=2))
    assert "week-list-too-long" in caplog.text


@pytest.mark.parametrize(("tasks", "warns"), [(12, False), (14, True)])
def test_week_list_warns_at_80_percent_with_robots(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, tasks: int, warns: bool
) -> None:
    """12 + 7 robots.txt = 19 <= 80 % of 25; 14 + 7 = 21 > 20 (politeness review m3 N2)."""
    world = World(tmp_path, tasks, replace_network(requests_per_week=25))
    world.run_at(MONDAY + timedelta(hours=2))
    assert ("week-list-too-long" in caplog.text) is warns


def test_failed_task_goes_back_to_pending_once(tmp_path: Path) -> None:
    world = World(tmp_path, 1)
    world.web.routes[urls(1)[0]] = html(status_code=500)
    world.run_at(MONDAY + timedelta(hours=2))
    assert world.states() == Counter({"pending": 1})
    world.run_at(MONDAY + timedelta(hours=8))
    assert world.states() == Counter({"failed": 1})
    world.run_at(MONDAY + timedelta(hours=14))
    assert world.tasks_per_run[-1] == 0


def test_gone_and_not_modified(tmp_path: Path) -> None:
    world = World(tmp_path, 2)
    world.web.routes[urls(2)[0]] = html(status_code=404)

    def execute(task: scheduler.Task) -> str:
        return "gone" if task.url == urls(2)[0] else "not_modified"

    world.clock.advance(3600 * 2)
    world.candidates = world.candidates[:2]
    for _ in range(2):
        world.run(execute)
        world.clock.advance(3600 * 6)
    assert world.states() == Counter({"gone": 1, "not_modified": 1})


def test_block_skips_the_rest_of_the_week(tmp_path: Path) -> None:
    world = World(tmp_path, 30)
    world.web.routes.update({url: html(status_code=403) for url in urls(30)})
    world.run_at(MONDAY + timedelta(hours=2))
    assert world.states() == Counter({"skipped": 30})
    sent = len(world.web.requests)
    world.run_at(MONDAY + timedelta(hours=8))
    assert len(world.web.requests) == sent


def test_no_work_sends_no_request(tmp_path: Path) -> None:
    world = World(tmp_path, 0)
    world.run_at(MONDAY + timedelta(hours=2))
    assert world.web.requests == []


def test_budget_exhausted_puts_the_task_back(tmp_path: Path) -> None:
    world = World(tmp_path, 40, replace_network(requests_per_run=3))
    world.run_at(MONDAY + timedelta(hours=2))
    states = world.states()
    assert states["running"] == 0
    assert states["done"] == 2  # robots.txt and two pages
    assert states["pending"] == 38


def test_adapter_bug_stops_the_source(tmp_path: Path) -> None:
    world = World(tmp_path, 10)

    def broken(task: scheduler.Task) -> str:
        raise ValueError("cannot parse")

    world.clock.advance(3600 * 2)
    result = world.run(broken)
    assert result.stopped_by == "error"
    assert world.tasks_per_run == [1]


def test_finish_task_rejects_unknown_state(tmp_path: Path) -> None:
    conn: sqlite3.Connection = World(tmp_path, 0).conn
    task = scheduler.Task(1, "avril", "2026-W50", None, "https://avril.ca/", 0)
    with pytest.raises(ValueError, match="final"):
        scheduler.finish_task(conn, task, "pending", MONDAY)


def test_a_match_accepted_during_the_week_joins_the_list(tmp_path: Path) -> None:
    """Review of milestone 2, Q3."""
    world = World(tmp_path, 4)
    world.run_at(MONDAY + timedelta(hours=2))
    extra = "https://avril.ca/fr/new.html"
    world.web.routes[extra] = html()
    world.candidates = [*world.candidates[1:], (None, extra)]  # one removed, one added
    world.run_at(MONDAY + timedelta(days=1, hours=2))
    rows = dict(world.conn.execute("SELECT url, state FROM tasks WHERE iso_week = '2026-W50'"))
    assert extra in rows
    first = urls(4)[0]
    assert rows[first] in {"done", "skipped"}
    if rows[first] == "skipped":
        reason = world.conn.execute("SELECT reason FROM tasks WHERE url = ?", (first,))
        assert reason.fetchone()[0] == "match removed"


def test_two_products_with_one_url_warn(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Review of milestone 2, N5."""
    world = World(tmp_path, 1)
    world.candidates = [(None, urls(1)[0]), (None, urls(1)[0])]
    world.run_at(MONDAY + timedelta(hours=2))
    assert "duplicate-url source=avril" in caplog.text


@pytest.mark.parametrize(
    ("monday", "hours"),
    [
        (datetime(2026, 10, 26, tzinfo=MONTREAL), 169),  # 2026-W44: fall back, 25-hour day
        (datetime(2027, 3, 8, tzinfo=MONTREAL), 167),  # 2027-W10: spring forward
        (datetime(2026, 12, 28, tzinfo=MONTREAL), 168),  # 2026-W53
    ],
)
def test_dst_weeks_and_week_53(monday: datetime, hours: int) -> None:
    """Review of milestone 2, N4: what the reviewer checked by hand stays checked."""
    from collect_prices.http.clock import week_end, week_start

    start = monday.astimezone(UTC)
    assert scheduler.runs_left(start, DEFAULT_TIMER_STARTS) == 29
    assert week_end(start) - week_start(start) == timedelta(hours=hours)
    assert week_start(start) == start


def test_new_year_is_in_week_53() -> None:
    from collect_prices.http.clock import iso_week

    assert iso_week(datetime(2027, 1, 1, 12, tzinfo=UTC)) == "2026-W53"
