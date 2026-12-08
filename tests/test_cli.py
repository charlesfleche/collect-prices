import random
import sqlite3
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock, FakeWeb, robots

from collect_prices import db, operations, runs
from collect_prices.cli import EXIT_ALARM, EXIT_ERROR, EXIT_OK, main
from collect_prices.config import load_config
from collect_prices.runs import process_lock

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text('[paths]\nstate_dir = "state"\n')
    return path


def test_command_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([])
    assert exit_info.value.code == 2
    assert "COMMAND" in capsys.readouterr().err


def test_init_db(config: Path, tmp_path: Path) -> None:
    assert main(["--config", str(config), "init-db"]) == EXIT_OK
    database = tmp_path / "state" / "collect-prices.sqlite"
    assert database.is_file()
    assert main(["--config", str(config), "init-db"]) == EXIT_OK  # again: nothing to do


def test_load_basket(config: Path, tmp_path: Path) -> None:
    assert main(["--config", str(config), "load-basket"]) == EXIT_OK
    assert main(["--config", str(config), "load-basket"]) == EXIT_OK
    conn = sqlite3.connect(tmp_path / "state" / "collect-prices.sqlite")
    counts = dict(conn.execute("SELECT basket, count(*) FROM basket_items GROUP BY basket"))
    assert counts == {"nnfb": 61, "extra": 22}  # both files (milestone 8)


def test_load_basket_missing_file(config: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert main(["--config", str(config), "load-basket", "/nonexistent.csv"]) == EXIT_ERROR
    assert "nonexistent.csv" in caplog.text


def test_bad_config(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[paths]\nstate = 1\n")
    assert main(["--config", str(path), "init-db"]) == EXIT_ERROR
    assert "unknown configuration key: paths.state" in caplog.text


@pytest.mark.parametrize("command", [["collect"], ["collect", "--dry-run"], ["probe"]])
def test_network_commands_need_a_config_file(
    command: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Review of milestone 2 (politeness B2): a shell run must share the service database."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("COLLECT_PRICES_CONFIG", raising=False)
    monkeypatch.setattr("collect_prices.config.SYSTEM_CONFIG", tmp_path / "none.toml")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert main(command) == EXIT_ERROR
    assert "configuration file of the service" in caplog.text
    assert not (tmp_path / "state").exists()


def test_probe_refuses_without_a_terminal(
    config: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(["--config", str(config), "probe"]) == EXIT_ERROR
    assert "terminal" in caplog.text


def test_system_config_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from collect_prices.config import load_config

    monkeypatch.chdir(tmp_path)
    system = tmp_path / "etc.toml"
    system.write_text('[paths]\nstate_dir = "/var/lib/collect-prices"\n')
    config = load_config(None, environ={}, system=system)
    assert config.file == system
    assert config.state_dir == Path("/var/lib/collect-prices")


def test_a_bug_keeps_its_traceback(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of milestone 2, S5: only expected errors become one line."""
    from collect_prices import cli

    def broken(_config: object, _path: Path, **_kwargs: object) -> None:
        raise ValueError("too many values to unpack (expected 2)")

    monkeypatch.setattr(cli, "load_baskets", broken)
    with pytest.raises(ValueError, match="unpack"):
        main(["--config", str(config), "load-basket"])


def test_expected_errors_are_one_line(
    config: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from collect_prices import cli
    from collect_prices.basket import BasketError

    def refused(_config: object, _path: Path, **_kwargs: object) -> None:
        raise BasketError("row 3: unknown unit")

    monkeypatch.setattr(cli, "load_baskets", refused)
    assert main(["--config", str(config), "load-basket"]) == EXIT_ERROR
    assert "row 3: unknown unit" in caplog.text
    assert "Traceback" not in caplog.text


# --------------------------------------------------------- backup, restore, query


def _db_path(config: Path) -> Path:
    return load_config(config, environ={}).database


def test_backup_restore_and_query(
    config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--config", str(config), "init-db"]) == EXIT_OK
    database = _db_path(config)
    conn = sqlite3.connect(database)
    conn.execute(
        "INSERT INTO runs (command, started_at, finished_at, status)"
        " VALUES ('t', '2026-12-06T10:00:00Z', '2026-12-06T10:01:00Z', 'ok')"
    )
    conn.commit()
    conn.close()
    # Default destination: <state_dir>/backup/, the latest copy only.
    assert main(["--config", str(config), "backup"]) == EXIT_OK
    copy = database.parent / "backup" / database.name
    assert copy.is_file()
    assert main(["--config", str(config), "backup"]) == EXIT_OK
    assert sorted(p.name for p in copy.parent.iterdir()) == [database.name]

    conn = sqlite3.connect(database)
    conn.execute("DELETE FROM runs")
    conn.commit()
    conn.close()
    assert main(["--config", str(config), "restore", str(copy)]) == EXIT_OK
    capsys.readouterr()
    assert main(["--config", str(config), "query", "SELECT command, status FROM runs"]) == 0
    assert capsys.readouterr().out == "command\tstatus\nt\tok\n"
    # Read-only: a write fails and changes nothing.
    assert main(["--config", str(config), "query", "DELETE FROM runs"]) == EXIT_ERROR


def test_restore_refuses_a_file_that_is_not_a_database(config: Path, tmp_path: Path) -> None:
    assert main(["--config", str(config), "init-db"]) == EXIT_OK
    bad = tmp_path / "bad.sqlite"
    bad.write_text("not a database" * 100)
    assert main(["--config", str(config), "restore", str(bad)]) == EXIT_ERROR
    assert main(["--config", str(config), "restore", str(tmp_path / "none")]) == EXIT_ERROR


def test_init_db_fails_while_a_run_holds_the_lock(config: Path) -> None:
    with process_lock(_db_path(config).parent):
        assert main(["--config", str(config), "init-db"]) == EXIT_ERROR


def test_match_commands(
    config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """Review m8 S4: accept, list, remove and export the matches in the database."""
    config.write_text(
        '[paths]\nstate_dir = "state"\n'
        '[sources.avril]\nenabled = false\nadapter = "avril"\nbanner = "Avril"\n'
    )
    assert main(["--config", str(config), "load-basket"]) == EXIT_OK
    milk = "https://avril.ca/fr/lait-2-4-l-200111-1.html"
    clock = FakeClock()
    body = (REPO / "tests" / "fixtures" / "avril" / "jsonld.html").read_bytes()
    web = FakeWeb(clock, {
        "https://avril.ca/robots.txt": robots(),
        milk: httpx.Response(200, headers={"content-type": "text/html"}, content=body),
    })  # fmt: skip
    env = operations.Environment(clock, random.Random(1), web.transport, hostname="pi")
    monkeypatch.setattr("collect_prices.cli.operations.Environment", lambda: env)
    accept = ["--config", str(config), "match", "accept", "milk_2pct", "avril", milk]
    # Smoke test 1, B8: one request reads the product, then a person says yes.
    monkeypatch.setattr("builtins.input", lambda _prompt: "no")
    assert main([*accept, "--by", "charles"]) == EXIT_ERROR
    assert "not accepted" in capsys.readouterr().out
    assert web.urls()[-1] == milk
    assert main([*accept, "--by", "charles", "--yes"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "product 200111-1:" in out and "page: " + milk in out
    assert "avril: milk_2pct = 200111-1 (accepted)" in out
    gone = "https://avril.ca/fr/lait-2-4-l-200999-1.html"
    assert main([*accept[:-1], gone, "--yes"]) == EXIT_ERROR
    assert "status 404 for" in caplog.text
    assert main(["--config", str(config), "match", "list", "--source", "avril"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "milk_2pct" in out and "charles" in out
    assert main(["--config", str(config), "match", "export", str(tmp_path / "out")]) == EXIT_OK
    assert (tmp_path / "out" / "avril.csv").read_text(encoding="utf-8").count("\n") == 2
    assert main(["--config", str(config), "match", "remove", "avril", "milk_2pct"]) == EXIT_OK
    assert main(["--config", str(config), "match", "remove", "avril", "milk_2pct"]) == EXIT_ERROR
    assert main(["--config", str(config), "match", "accept", "999"]) == EXIT_ERROR
    assert main(["--config", str(config), "match", "accept", "a", "b"]) == EXIT_ERROR
    capsys.readouterr()
    assert main(["--config", str(config), "match", "list", "--candidates"]) == EXIT_OK
    assert capsys.readouterr().out == "(none)\n"
    (tmp_path / "state" / "candidates").mkdir()
    (tmp_path / "state" / "candidates" / "iga-iga.csv").write_text("x\n")
    assert main(["--config", str(config), "match", "list", "--candidates"]) == EXIT_OK
    assert "old candidate files" in caplog.text


def test_collect_exits_with_3_when_a_site_blocked_it(
    config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review si-role S2: the unit fails, so its OnFailure notification goes out."""
    assert main(["--config", str(config), "init-db"]) == EXIT_OK
    monkeypatch.setattr("collect_prices.cli.operations.collect", lambda *a, **k: 0)
    conn = db.open_database(tmp_path / "state" / "collect-prices.sqlite")
    run = runs.start_run(conn, "collect", FakeClock().now())
    conn.close()
    assert main(["--config", str(config), "collect"]) == EXIT_OK
    conn = db.open_database(tmp_path / "state" / "collect-prices.sqlite")
    conn.execute(
        "INSERT INTO incidents (at, run_id, source, kind, signature)"
        " VALUES ('2026-12-07T00:00:00Z', ?, 'metro_verdun', 'breaker', 'status:403')",
        (run,),
    )
    conn.close()
    assert main(["--config", str(config), "collect"]) == EXIT_ALARM
