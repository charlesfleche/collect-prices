from pathlib import Path

import pytest

from collect_prices.config import (
    CONFIG_ENV,
    DEFAULT_BASKET_CSV,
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
    assert config.basket_csv == DEFAULT_BASKET_CSV
    assert config.basket_csv.is_file()
    assert config.basket_csv.is_file()
    assert config.network.min_delay_seconds == 45
    assert config.timer_starts == ("01:23", "06:47", "11:11", "14:37")
    assert config.metrics_textfile is None
    assert config.sources["adonis_verdun"].adapter == "manual"
    assert not config.sources["avril"].enabled


def test_defaults_without_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    config = load_config(environ={})
    assert config.state_dir == tmp_path / "state"
    assert config.database == tmp_path / "state" / "collect-prices.sqlite"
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
        ({"network": {"accept_language": 3}}, "network.accept_language must be a string"),
        ({"sources": {"avril": True}}, "sources.avril must be a table"),
        ({"sources": {"avril": {}}}, "sources.avril.enabled must be true or false"),
        ({"sources": {"avril": {"enabled": "yes"}}}, "sources.avril.enabled must be true"),
        ({"sources": {"walmart": {"enabled": True}}}, "sources.walmart cannot be enabled"),
        (
            {"sources": {"walmart_verdun": {"enabled": True, "adapter": "walmart"}}},
            "sources.walmart_verdun cannot be enabled",
        ),
        ({"sources": {"Avril": {"enabled": True}}}, "lower_snake_case"),
        ({"sources": {"avril": {"enabled": True, "banner": 3}}}, "sources.avril.banner must be"),
        ({"network": {"min_delay_seconds": 9}}, "outside the hard limit: at least 10"),
        ({"network": {"requests_per_run": 61}}, "between 1 and 60"),
        ({"network": {"requests_per_day": 201}}, "between 1 and 200"),
        ({"network": {"requests_per_week": 1001}}, "between 1 and 1000"),
        ({"network": {"connect_timeout_seconds": 31}}, "between 1 and 30"),
        ({"network": {"read_timeout_seconds": 61}}, "between 1 and 60"),
        ({"network": {"total_timeout_seconds": 121}}, "between 1 and 120"),
        ({"network": {"max_body_bytes": 21 * 1024 * 1024}}, "max_body_bytes"),
        ({"network": {"max_redirects": 6}}, "between 0 and 5"),
        ({"network": {"max_retries": 4}}, "between 0 and 3"),
        ({"network": {"robots_cache_hours": 25}}, "between 1 and 24"),
        ({"network": {"raw_retention_days": 91}}, "between 1 and 90"),
        ({"network": {"raw_max_bytes": 2 * 1024**3}}, "raw_max_bytes"),
        ({"network": {"jitter_seconds": -1}}, "jitter_seconds"),
        ({"network": {"requests_per_run": 1.5}}, "must be an integer"),
        ({"network": {"min_delay_seconds": "45"}}, "must be a number"),
        ({"network": {"min_delay_seconds": True}}, "must be a number"),
        ({"network": {"keep_raw": 1}}, "must be true or false"),
        ({"schedule": {"timer_starts": []}}, "non-empty list"),
        ({"schedule": {"timer_starts": ["1:23"]}}, "is not 'HH:MM'"),
        ({"schedule": {"timer_starts": ["24:00"]}}, "is not 'HH:MM'"),
        ({"schedule": {"timer_starts": [f"0{h}:01" for h in range(9)]}}, "at most 8"),
        ({"metrics": {"path": "x"}}, "unknown configuration key: metrics.path"),
    ],
)
def test_invalid_values(data: dict[str, object], message: str, tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config(data, base_dir=tmp_path, environ={})


def test_network_values_within_limits(tmp_path: Path) -> None:
    data = {
        "network": {"min_delay_seconds": 60.5, "requests_per_run": 60, "keep_raw": True},
        "schedule": {"timer_starts": ["14:37", "01:23"]},
        "metrics": {"textfile_path": "metrics/cp.prom"},
    }
    config = parse_config(data, base_dir=tmp_path, environ={})
    assert config.network.min_delay_seconds == 60.5
    assert config.network.requests_per_run == 60
    assert config.network.keep_raw
    assert config.timer_starts == ("01:23", "14:37")
    assert config.metrics_textfile == tmp_path / "metrics/cp.prom"


def test_disabled_source_can_stay_disabled(tmp_path: Path) -> None:
    data = {"sources": {"metro": {"enabled": False}}}
    assert not parse_config(data, base_dir=tmp_path, environ={}).sources["metro"].enabled


def test_source_options_are_kept(tmp_path: Path) -> None:
    data = {"sources": {"avril": {"enabled": True, "store_id": "42", "zone": "verdun"}}}
    source = parse_config(data, base_dir=tmp_path, environ={}).sources["avril"]
    assert source.options == {"zone": "verdun"}
    assert source.store_id == "42"  # the store on the banner's site (review m3 Q2)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml", environ={})


def test_invalid_toml(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[paths\n")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(path, environ={})


def test_source_description(tmp_path: Path) -> None:
    data = {
        "sources": {
            "adonis_verdun": {
                "enabled": True,
                "adapter": "manual",
                "banner": "Adonis",
                "address": "4601 boul. des Sources",
            },
            "avril": {"enabled": True},
        }
    }
    sources = parse_config(data, base_dir=tmp_path, environ={}).sources
    adonis = sources["adonis_verdun"]
    assert (adonis.adapter, adonis.banner, adonis.store_name) == ("manual", "Adonis", "Adonis")
    assert adonis.address == "4601 boul. des Sources"
    assert adonis.options == {}
    assert (sources["avril"].adapter, sources["avril"].banner) == ("avril", "avril")


def test_an_old_contact_is_ignored(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The owner decision of 2026-12-06: anonymous requests (docs/politeness.md 3.1)."""
    data = {"network": {"contact_url": "https://x.test/", "contact_email": "a@x.test"}}
    config = parse_config(data, base_dir=tmp_path, environ={})
    assert not hasattr(config.network, "contact_url")
    assert "network.contact_url is ignored" in caplog.text


def test_groups_and_browser(tmp_path: Path) -> None:
    data = {
        "browser": {"navigations_per_run": 10},
        "groups": {
            "metro": {"backend": "httpx", "run_on": "pi1"},
            "sobeys": {"backend": "curl_cffi", "impersonate": "chrome131", "run_on": "srv1"},
        },
    }
    config = parse_config(data, base_dir=tmp_path, environ={})
    assert config.browser.navigations_per_run == 10
    assert config.group("metro").run_on == "pi1"
    assert config.group("sobeys").impersonate == "chrome131"
    assert config.group("avril").backend == "httpx"  # no table: the defaults


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"browser": {"navigations_per_run": 31}}, "outside the hard limit"),
        ({"browser": {"min_delay_seconds": 20}}, "outside the hard limit"),
        ({"browser": {"dwell_min_seconds": 20, "dwell_max_seconds": 10}}, "dwell_max"),
        ({"groups": {"metro": {"backend": "selenium"}}}, "backend must be one of"),
        ({"groups": {"metro": {"backend": "browser"}}}, "not built yet"),
        ({"groups": {"metro": {"backend": "curl_cffi"}}}, "impersonate must name"),
        ({"groups": {"metro": {"backend": "curl_cffi", "impersonate": "safari17"}}}, "Chrome"),
        ({"groups": {"metro": {"impersonate": "chrome131"}}}, "only for the curl_cffi"),
        ({"groups": {"metro": {"proxy": "x"}}}, "unknown configuration key"),
    ],
)
def test_bad_groups_and_browser(tmp_path: Path, data: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config(data, base_dir=tmp_path, environ={})


def test_example_profiles_are_known_and_recent() -> None:
    """Section 3.4: the example names a profile that the installed curl_cffi knows."""
    requests = pytest.importorskip("curl_cffi.requests")
    config = load_config(REPO / "config.example.toml", environ={})
    known = {browser.value for browser in requests.BrowserType}
    profiles = [g.impersonate for g in config.groups.values() if g.backend == "curl_cffi"]
    assert profiles
    for profile in profiles:
        assert profile in known
        assert not profile.endswith("_macos")
        newest = max(int(p[6:]) for p in known if p[6:].isdigit() and p.startswith("chrome"))
        assert newest - int(profile[6:]) <= 2  # about 6 months of Chrome releases


def test_report_comparison_settings(tmp_path: Path) -> None:
    """Review testdrive S2 and S4."""
    path = tmp_path / "config.toml"
    path.write_text("[report]\nmin_lowest_stores = 4\ncompare_approx = true\n")
    report = load_config(path, environ={}).report
    assert (report.min_lowest_stores, report.compare_approx) == (4, True)
    assert load_config(environ={}).report.compare_approx is False
    path.write_text('[report]\ncompare_approx = "yes"\n')
    with pytest.raises(ConfigError, match="compare_approx"):
        load_config(path, environ={})
