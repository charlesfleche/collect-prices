import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from fakes import START

from collect_prices import db, metrics, runs


def make_db() -> tuple[sqlite3.Connection, int]:
    conn = db.open_database(":memory:")
    run_id = runs.start_run(conn, "collect", START)
    stamp = db.format_timestamp(START)
    for status, error in [(200, None), (200, None), (304, None), (503, None), (None, "timeout")]:
        conn.execute(
            "INSERT INTO http_requests (run_id, source, host, url, started_at, status,"
            " error_kind, bytes) VALUES (?, 'avril', 'avril.ca', 'https://avril.ca/', ?, ?, ?, 10)",
            (run_id, stamp, status, error),
        )
    for number, state in enumerate(["done", "done", "pending", "not_modified"]):
        conn.execute(
            "INSERT INTO tasks (source, iso_week, url, state, updated_at)"
            " VALUES ('avril', '2026-W50', ?, ?, ?)",
            (f"https://avril.ca/{number}", state, stamp),
        )
    conn.execute(
        "INSERT INTO host_state (host, robots_fetched_at) VALUES ('avril.ca', ?)", (stamp,)
    )
    conn.execute("INSERT INTO source_state (source, breaker) VALUES ('metro', 'open')")
    conn.execute(
        "INSERT INTO incidents (at, source, kind) VALUES (?, 'metro', 'breaker')", (stamp,)
    )
    return conn, run_id


def test_render_metrics() -> None:
    conn, _ = make_db()
    text = metrics.render(conn, metrics.RunInfo(START + timedelta(hours=1), 3600, True))
    assert "collect_prices_last_run_success 1\n" in text
    assert "collect_prices_last_run_duration_seconds 3600\n" in text
    assert 'collect_prices_week_requests{host="avril.ca",class="2xx"} 2\n' in text
    assert 'collect_prices_week_requests{host="avril.ca",class="304"} 1\n' in text
    assert 'collect_prices_week_requests{host="avril.ca",class="5xx"} 1\n' in text
    assert 'collect_prices_week_requests{host="avril.ca",class="error"} 1\n' in text
    assert 'collect_prices_week_tasks{source="avril",state="done"} 2\n' in text
    assert 'collect_prices_week_progress_ratio{source="avril"} 0.75\n' in text
    assert 'collect_prices_breaker_open{source="metro"} 1\n' in text
    assert 'collect_prices_robots_age_seconds{host="avril.ca"} 3600\n' in text
    assert "collect_prices_incidents_open 1\n" in text
    assert "# TYPE collect_prices_incidents_open gauge" in text


def test_textfile_is_written_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "metrics" / "collect_prices.prom"
    metrics.write_textfile(path, "a 1\n")
    assert path.read_text() == "a 1\n"
    assert oct(path.stat().st_mode & 0o777) == "0o644"

    def broken_replace(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(metrics.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        metrics.write_textfile(path, "a 2\n")
    assert path.read_text() == "a 1\n"  # the old file stays whole
    assert [p.name for p in path.parent.iterdir()] == ["collect_prices.prom"]


def test_finish_run_and_summary(caplog: pytest.LogCaptureFixture) -> None:
    conn, run_id = make_db()
    runs.finish_run(conn, run_id, START + timedelta(minutes=5), status="ok", observations=2)
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert (row["status"], row["requests_count"], row["observations_count"]) == ("ok", 5, 2)
    caplog.set_level("INFO")
    runs.log_summary(conn, run_id)
    assert "host=avril.ca requests=5 2xx=2 304=1 3xx=0 4xx=0 5xx=1 network_errors=1" in caplog.text


def test_process_lock(tmp_path: Path) -> None:
    with runs.process_lock(tmp_path):
        errors = []

        def other() -> None:
            try:
                with runs.process_lock(tmp_path):
                    pass
            except runs.AlreadyRunning as error:
                errors.append(error)

        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        assert len(errors) == 1
    with runs.process_lock(tmp_path):  # released
        pass
