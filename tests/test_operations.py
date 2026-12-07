import random
import sqlite3
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock, FakeWeb, html, robots

from collect_prices import cli, db, operations, probe, runs, scheduler, sources
from collect_prices.config import Config, GroupConfig, NetworkConfig, SourceConfig
from collect_prices.http import SourceSpec

NETWORK = NetworkConfig()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def web(clock: FakeClock) -> FakeWeb:
    return FakeWeb(clock)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        tmp_path / "state",
        tmp_path / "state" / "db.sqlite",
        tmp_path / "b.csv",
        NETWORK,
        metrics_textfile=tmp_path / "metrics" / "cp.prom",
        sources={"avril": SourceConfig("avril", True), "manual": SourceConfig("manual", True)},
    )


@pytest.fixture
def env(clock: FakeClock, web: FakeWeb) -> operations.Environment:
    return operations.Environment(clock, random.Random(3), web.transport)


class FakeAdapter:
    """An adapter that reads the given URLs with the given executor."""

    name = "avril"
    uses_network = True

    def __init__(self, urls: list[str], execute=None) -> None:
        self.urls = urls
        self.execute = execute

    def job(self, context: sources.SourceContext) -> scheduler.SourceJob:
        spec = SourceSpec("avril", frozenset({"avril.ca"}))
        client = context.client

        def fetch(task: scheduler.Task) -> str | None:
            if self.execute is not None:
                return self.execute(client, spec, task)
            client.get(spec, task.url)
            return "done"

        return scheduler.SourceJob(spec, [(None, url) for url in self.urls], fetch)

    def is_product_url(self, url: str) -> bool:
        return True

    def product_id_from_url(self, url: str) -> str:
        return url


def query(config: Config, sql: str) -> list[sqlite3.Row]:
    conn = db.open_database(config.database)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


# ---------------------------------------------------------------------- probe


def setup_sites(web: FakeWeb) -> None:
    web.routes.update(
        {
            "https://www.maxi.ca/robots.txt": robots("User-agent: *\nDisallow: /search\n"),
            "https://www.maxi.ca/fr": html(status_code=403, headers={"server": "AkamaiGHost"}),
            "https://www.provigo.ca/robots.txt": robots("", status_code=403),
            "https://www.metro.ca/robots.txt": html("error code: 1005", status_code=403),
            "https://www.superc.ca/robots.txt": html("<title>Just a moment...</title>",
                                                     status_code=503),
            "https://www.iga.net/robots.txt": robots("", status_code=404),
            "https://www.iga.net/": html(),
            "https://www.walmart.ca/robots.txt": robots("User-agent: *\nDisallow: /fr\n"),
            "https://avril.ca/robots.txt": robots(),
            "https://avril.ca/fr": html(headers={"server": "cloudflare"}),
        }
    )  # fmt: skip


def test_probe_all_sites(config: Config, env: operations.Environment, web: FakeWeb) -> None:
    setup_sites(web)
    results = {r.site: r for r in operations.run_probe(config, env)}
    assert results["maxi"].page_status == 403
    assert results["maxi"].challenge  # Akamai signature
    # A block of one banner stops its whole company (politeness 2.1 and 9.1).
    assert results["provigo"].robots_result == "not probed"
    assert results["provigo"].page_status is None
    assert results["metro"].challenge
    assert results["superc"].robots_result == "not probed"
    assert results["iga"].robots_result == "unavailable (allow all)"
    assert results["iga"].page_status == 200
    assert results["walmart"].robots_result == "disallow"
    assert results["walmart"].page_status is None
    assert "avril" not in results  # an enabled source: the service reads it already
    # One request per host and robots.txt, never a retry.
    assert len(web.requests) == 6
    assert len(set(web.urls())) == 6
    gaps = [(b - a).total_seconds() for a, b in zip(web.times, web.times[1:], strict=False)]
    assert min(gaps) >= probe.MIN_GAP_SECONDS
    assert len(query(config, "SELECT * FROM probes")) == 4  # not the 2 sites not probed
    table = probe.format_table(list(results.values()))
    assert "challenge" in table.splitlines()[0]
    # Only collect writes the metrics (review of milestone 2, Q2).
    assert not (config.metrics_textfile or Path("none")).exists()


def test_probe_names_an_enabled_source_on_purpose(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    setup_sites(web)
    (result,) = operations.run_probe(config, env, ["avril"])
    assert result.page_status == 200
    assert not result.challenge


def test_probe_refuses_a_recent_host_and_a_blocked_site(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    setup_sites(web)
    operations.run_probe(config, env, ["avril", "maxi"])
    sent = len(web.requests)
    clock.advance(86400)
    results = operations.run_probe(config, env, ["avril", "maxi"])
    assert len(web.requests) == sent
    assert all(r.robots_result == "not probed" for r in results)
    clock.advance(40 * 86400)
    results = {r.site: r for r in operations.run_probe(config, env, ["avril", "maxi"])}
    assert results["avril"].page_status == 200
    # Maxi blocked us: the breaker is open or disabled, and probe never retries it.
    assert results["maxi"].robots_result == "not probed"
    results = {r.site: r for r in operations.run_probe(config, env, ["maxi"], force=True)}
    assert results["maxi"].robots_result == "not probed"


def test_probe_force_skips_the_30_day_rule(
    config: Config, env: operations.Environment, web: FakeWeb, clock: FakeClock
) -> None:
    setup_sites(web)
    operations.run_probe(config, env, ["avril"])
    clock.advance(86400)
    results = operations.run_probe(config, env, ["avril"], force=True)
    assert results[0].page_status == 200


def test_probe_unknown_site(config: Config, env: operations.Environment) -> None:
    with pytest.raises(ValueError, match="unknown site: lidl"):
        operations.run_probe(config, env, ["lidl"])


def test_probe_command_runs_under_systemd_run_pty(monkeypatch: pytest.MonkeyPatch) -> None:
    """INVOCATION_ID no longer blocks probe: `systemd-run --pty` sets it and has a terminal.
    Without a configuration file, the command still stops before any request."""
    monkeypatch.setenv("INVOCATION_ID", "abc")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    calls = []
    monkeypatch.setattr(operations, "run_probe", lambda *a, **k: calls.append(a) or [])
    monkeypatch.setattr(
        cli, "load_config", lambda _path: Config(Path("s"), Path("d"), Path("b"), file=Path("c"))
    )
    assert cli.main(["probe"]) == cli.EXIT_OK
    assert len(calls) == 1


# -------------------------------------------------------------------- collect


def test_collect_runs_the_scheduler(
    config: Config,
    env: operations.Environment,
    web: FakeWeb,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pages = [f"https://avril.ca/fr/p{n}.html" for n in range(60)]
    web.routes["https://avril.ca/robots.txt"] = robots()
    web.routes.update({page: html() for page in pages})
    monkeypatch.setitem(sources.ADAPTERS, "avril", FakeAdapter(pages))
    caplog.set_level("INFO")
    done = operations.collect(config, env)
    assert 0 < done <= 15
    assert "summary run=" in caplog.text
    run = query(config, "SELECT status, requests_count FROM runs")[0]
    assert run["status"] == "ok"
    assert run["requests_count"] == done  # the weekly run never reads robots.txt

    run = query(config, "SELECT observations_count FROM runs")[0]
    assert run["observations_count"] == done  # every task was "done"
    assert (config.metrics_textfile or Path()).is_file()

    sent = len(web.requests)
    (config.metrics_textfile or Path()).unlink()
    caplog.clear()
    operations.collect(config, env, dry_run=True)
    assert len(web.requests) == sent
    tasks = query(config, "SELECT count(*) FROM tasks WHERE state = 'done'")[0][0]
    assert tasks == done  # the dry run changed nothing
    assert len(query(config, "SELECT * FROM runs")) == 1  # and wrote no run
    assert not (config.metrics_textfile or Path("none")).exists()  # nor metrics


def test_collect_dry_run_prints_plan(
    config: Config,
    env: operations.Environment,
    web: FakeWeb,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setitem(
        sources.ADAPTERS,
        "avril",
        FakeAdapter(["https://avril.ca/fr/a.html"], lambda _c, _s, _t: "done"),
    )
    operations.collect(config, env, dry_run=True)
    out = capsys.readouterr().out
    assert "avril: week 2026-W50, 1 pending" in out
    assert "https://avril.ca/fr/a.html" in out
    assert "earliest request to avril.ca: 2026-12-07T15:00:00Z" in out
    assert web.requests == []
    assert query(config, "SELECT count(*) FROM tasks")[0][0] == 0


def test_collect_while_another_run_holds_the_lock(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'[paths]\nstate_dir = "{config.state_dir}"\n')
    with runs.process_lock(config.state_dir):
        assert cli.main(["--config", str(path), "collect"]) == cli.EXIT_OK


# --------------------------------------------------------------- source reset


def test_source_reset(config: Config) -> None:
    conn = db.open_database(config.database)
    conn.execute(
        "INSERT INTO source_state (source, breaker, reason, opened_week, trip_weeks_in_row)"
        " VALUES ('avril', 'disabled', 'status:403', '2026-W50', 2)"
    )
    conn.execute(
        "INSERT INTO incidents (at, source, host, kind, status, signature)"
        " VALUES ('2026-12-07T15:00:00Z', 'avril', 'avril.ca', 'breaker', 403, 'status:403')"
    )
    shown: list[str] = []
    assert not operations.reset_source(conn, "avril", lambda _q: "no", shown.append, "now")
    assert "status=403" in "\n".join(shown)
    assert conn.execute("SELECT breaker FROM source_state").fetchone()[0] == "disabled"
    assert operations.reset_source(conn, "avril", lambda _q: "yes", shown.append, "now")
    row = conn.execute("SELECT breaker, trip_weeks_in_row FROM source_state").fetchone()
    assert tuple(row) == ("closed", 0)
    assert conn.execute("SELECT acknowledged FROM incidents").fetchone()[0] == 1
    assert not operations.reset_source(conn, "metro", lambda _q: "yes", shown.append, "now")


def test_source_reset_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[paths]\nstate_dir = "state"\n')
    monkeypatch.setattr("builtins.input", lambda _prompt: "yes")
    assert cli.main(["--config", str(path), "source", "reset", "avril"]) == cli.EXIT_OK


def test_robots_blocked_page_is_not_sent(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    web.routes["https://avril.ca/robots.txt"] = robots("User-agent: collect-prices\nDisallow: /\n")
    web.routes["https://avril.ca/fr"] = httpx.Response(200)
    results = operations.run_probe(config, env, ["avril"])
    assert results[0].robots_result == "disallow"
    assert web.urls() == ["https://avril.ca/robots.txt"]


# ------------------------------------------------------------ interruptions


def test_sigterm_during_collect_closes_the_run(
    config: Config,
    env: operations.Environment,
    web: FakeWeb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of milestone 2 (S3, politeness S1): a stop by systemd raises SystemExit
    through the handler of the CLI, so the run is closed and the metrics are written."""
    import os
    import signal

    page = "https://avril.ca/fr/a.html"
    web.routes["https://avril.ca/robots.txt"] = robots()

    def terminated(request: httpx.Request) -> httpx.Response:
        os.kill(os.getpid(), signal.SIGTERM)  # arrives during the request
        return html()

    web.routes[page] = terminated
    monkeypatch.setitem(sources.ADAPTERS, "avril", FakeAdapter([page]))
    previous = signal.signal(signal.SIGTERM, cli._on_sigterm)
    try:
        with pytest.raises(SystemExit) as stopped:
            operations.collect(config, env)
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert stopped.value.code == 128 + signal.SIGTERM
    run = query(config, "SELECT status, error_text, finished_at FROM runs")[0]
    assert (run["status"], run["error_text"]) == ("failed", "interrupted")
    request = query(config, "SELECT status, error_kind FROM http_requests WHERE is_robots = 0")
    assert [tuple(row) for row in request] == [(None, "interrupted")]
    assert (config.metrics_textfile or Path()).is_file()
    task = query(config, "SELECT state FROM tasks")[0][0]
    assert task in {"running", "pending"}  # the next run does it again


def test_a_killed_run_is_closed_by_the_next_one(config: Config, clock: FakeClock) -> None:
    conn = db.open_database(config.database)
    stale = runs.start_run(conn, "collect", clock.now())  # then SIGKILL: no finally
    clock.advance(3600)
    runs.start_run(conn, "collect", clock.now())
    row = conn.execute("SELECT status, error_text FROM runs WHERE id = ?", (stale,)).fetchone()
    assert tuple(row) == ("failed", "interrupted")
    conn.close()


def test_probe_obeys_a_host_block_of_another_source(
    config: Config, env: operations.Environment, web: FakeWeb
) -> None:
    setup_sites(web)
    conn = db.open_database(config.database)
    conn.execute(
        "INSERT INTO source_state (source, breaker, opened_at, opened_week)"
        " VALUES ('avril_en', 'disabled', '2026-11-30T10:00:00Z', '2026-W49')"
    )
    conn.execute("INSERT INTO group_state (site_group, blocked_by) VALUES ('avril', 'avril_en')")
    conn.close()
    (result,) = operations.run_probe(config, env, ["avril"], force=True)
    assert result.robots_result == "not probed"
    assert "avril_en" in (result.error or "")
    assert web.requests == []


def test_source_reset_with_closed_stdin_changes_nothing(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of milestone 2, N1: end of input means no."""
    conn = db.open_database(config.database)
    conn.execute("INSERT INTO source_state (source, breaker, reason) VALUES ('avril', 'open', 'x')")
    conn.close()
    path = tmp_path / "config.toml"
    path.write_text(f'[paths]\nstate_dir = "{config.state_dir}"\n')

    def closed(_prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", closed)
    assert cli.main(["--config", str(path), "source", "reset", "avril"]) == cli.EXIT_OK
    assert query(config, "SELECT breaker FROM source_state")[0][0] == "open"


def test_source_reset_waits_for_a_running_collect(
    config: Config, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Politeness N2: the reset takes the run lock."""
    path = tmp_path / "config.toml"
    path.write_text(f'[paths]\nstate_dir = "{config.state_dir}"\n')
    caplog.set_level("INFO")
    with runs.process_lock(config.state_dir):
        assert cli.main(["--config", str(path), "source", "reset", "avril"]) == cli.EXIT_OK
    assert "another run holds" in caplog.text


@pytest.mark.parametrize(
    ("signature", "challenge"),
    [
        ("cloudflare:body", True),
        ("captcha:title", True),
        ("redirect:challenge-path", True),
        ("redirect:other-host", False),
        ("redirect:login", False),
        ("status:403", False),
        ("3 unparsable responses in a row", False),
    ],
)
def test_probe_challenge_column(signature: str, challenge: bool) -> None:
    """Politeness N1: "challenge: yes" means a vendor or CAPTCHA signature only."""
    assert probe.is_challenge(signature) is challenge


def test_collect_skips_a_group_of_another_machine(
    config: Config,
    env: operations.Environment,
    web: FakeWeb,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Politeness 5: one machine per site group (run_on)."""
    pages = [f"https://avril.ca/fr/p{n}.html" for n in range(3)]
    web.routes["https://avril.ca/robots.txt"] = robots()
    web.routes.update({page: html() for page in pages})
    monkeypatch.setitem(sources.ADAPTERS, "avril", FakeAdapter(pages))
    caplog.set_level("INFO")
    groups = {"avril": GroupConfig("avril", run_on="pi1")}
    other = replace(env, hostname="srv1")
    assert operations.collect(replace(config, groups=groups), other) == 0
    assert web.requests == []
    assert "reason=run_on group=avril machine=pi1" in caplog.text
    assert operations.collect(replace(config, groups=groups), replace(env, hostname="pi1")) > 0
