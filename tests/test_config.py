from pathlib import Path

import pytest

from collect_prices.config import (
    CONFIG_ENV,
    STATE_DIRECTORY_ENV,
    ConfigError,
    find_config_file,
    load_config,
    parse_config,
)

REPO = Path(__file__).resolve().parent.parent


def test_example_config_loads() -> None:
    config = load_config(REPO / "config.example.toml", environ={})
    assert config.state_dir == REPO / "state"
    assert config.database == REPO / "state" / "collect-prices.sqlite"
    assert config.basket_csv == REPO / "data/reference/nnfb_2019_basket.csv"
    assert config.basket_csv.is_file()
    assert config.contact_email == "prices@example.org"
    assert config.sources["manual"].enabled
    assert not config.sources["avril"].enabled


def test_defaults_without_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    config = load_config(environ={})
    assert config.state_dir == tmp_path / "state"
    assert config.database == tmp_path / "state" / "collect-prices.sqlite"
    assert config.contact_url == ""
    assert config.sources == {}


def test_state_directory_from_systemd(tmp_path: Path) -> None:
    config = parse_config({}, base_dir=tmp_path, environ={STATE_DIRECTORY_ENV: "/var/lib/cp"})
    assert config.database == Path("/var/lib/cp/collect-prices.sqlite")


def test_paths_are_relative_to_config_file(tmp_path: Path) -> None:
    data = {"paths": {"state_dir": "var", "database": "x.sqlite", "basket_csv": "b.csv"}}
    config = parse_config(data, base_dir=tmp_path, environ={STATE_DIRECTORY_ENV: "/ignored"})
    assert config.state_dir == tmp_path / "var"
    assert config.database == tmp_path / "var" / "x.sqlite"
    assert config.basket_csv == tmp_path / "b.csv"


def test_absolute_paths_stay_absolute(tmp_path: Path) -> None:
    data = {"paths": {"state_dir": "/srv/cp", "database": "/data/db.sqlite"}}
    config = parse_config(data, base_dir=tmp_path, environ={})
    assert config.database == Path("/data/db.sqlite")


def test_find_config_file_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert find_config_file(None, {}) is None
    (tmp_path / "config.toml").write_text("")
    assert find_config_file(None, {}) == Path("config.toml")
    assert find_config_file(None, {CONFIG_ENV: "/etc/cp.toml"}) == Path("/etc/cp.toml")
    assert find_config_file(Path("a.toml"), {CONFIG_ENV: "/etc/cp.toml"}) == Path("a.toml")


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"databse": {}}, "unknown configuration key: databse"),
        ({"paths": {"state": "x"}}, "unknown configuration key: paths.state"),
        ({"network": {"contact": "x"}}, "unknown configuration key: network.contact"),
        ({"paths": "x"}, "paths must be a table"),
        ({"paths": {"database": 3}}, "paths.database must be a string"),
        ({"network": {"contact_email": 3}}, "network.contact_email must be a string"),
        ({"sources": {"avril": True}}, "sources.avril must be a table"),
        ({"sources": {"avril": {}}}, "sources.avril.enabled must be true or false"),
        ({"sources": {"avril": {"enabled": "yes"}}}, "sources.avril.enabled must be true"),
    ],
)
def test_invalid_values(data: dict[str, object], message: str, tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config(data, base_dir=tmp_path, environ={})


def test_source_options_are_kept(tmp_path: Path) -> None:
    data = {"sources": {"avril": {"enabled": True, "store_id": "42"}}}
    source = parse_config(data, base_dir=tmp_path, environ={}).sources["avril"]
    assert source.options == {"store_id": "42"}


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml", environ={})


def test_invalid_toml(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[paths\n")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(path, environ={})
