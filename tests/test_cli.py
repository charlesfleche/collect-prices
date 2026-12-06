import sqlite3
from pathlib import Path

import pytest

from collect_prices.cli import EXIT_ERROR, EXIT_NOT_IMPLEMENTED, EXIT_OK, main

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
    assert conn.execute("SELECT count(*) FROM basket_items").fetchone()[0] == 61


def test_load_basket_missing_file(config: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert main(["--config", str(config), "load-basket", "/nonexistent.csv"]) == EXIT_ERROR
    assert "nonexistent.csv" in caplog.text


def test_bad_config(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[paths]\nstate = 1\n")
    assert main(["--config", str(path), "init-db"]) == EXIT_ERROR
    assert "unknown configuration key: paths.state" in caplog.text


@pytest.mark.parametrize("command", ["import-manual", "import-statcan", "export", "report"])
def test_planned_commands_are_stubs(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([command]) == EXIT_NOT_IMPLEMENTED
    assert f"'{command}' is not implemented yet" in capsys.readouterr().err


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

    monkeypatch.setattr(cli, "load_basket", broken)
    with pytest.raises(ValueError, match="unpack"):
        main(["--config", str(config), "load-basket"])


def test_expected_errors_are_one_line(
    config: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from collect_prices import cli
    from collect_prices.basket import BasketError

    def refused(_config: object, _path: Path, **_kwargs: object) -> None:
        raise BasketError("row 3: unknown unit")

    monkeypatch.setattr(cli, "load_basket", refused)
    assert main(["--config", str(config), "load-basket"]) == EXIT_ERROR
    assert "row 3: unknown unit" in caplog.text
    assert "Traceback" not in caplog.text
