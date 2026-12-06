"""Configuration: a TOML file, documented in ``config.example.toml``.

The file is found in this order: the ``--config`` option, the ``COLLECT_PRICES_CONFIG``
environment variable, then ``config.toml`` in the current directory. Without any of
them, the defaults apply, which suits a development checkout.

Unknown keys are errors: a typing mistake must not silently fall back to a default.
Later milestones add their sections (``[network]`` limits, ``[metrics]``, exports).
"""

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

CONFIG_ENV = "COLLECT_PRICES_CONFIG"
DEFAULT_CONFIG = Path("config.toml")
# systemd sets it from StateDirectory=collect-prices: /var/lib/collect-prices.
STATE_DIRECTORY_ENV = "STATE_DIRECTORY"
DEFAULT_STATE_DIR = Path("state")
DEFAULT_DATABASE = Path("collect-prices.sqlite")
DEFAULT_BASKET_CSV = Path("data/reference/nnfb_2019_basket.csv")


class ConfigError(Exception):
    """The configuration file is missing, is not valid TOML, or has a wrong value."""


@dataclass(frozen=True, slots=True)
class SourceConfig:
    """One entry of ``[sources.<key>]``. The adapter of the source checks ``options``."""

    key: str
    enabled: bool
    options: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class Config:
    state_dir: Path
    database: Path
    basket_csv: Path
    contact_url: str = ""
    contact_email: str = ""
    sources: Mapping[str, SourceConfig] = field(default_factory=lambda: MappingProxyType({}))


def find_config_file(option: Path | None, environ: Mapping[str, str]) -> Path | None:
    """Return the configuration file to read, or None to use the defaults."""
    if option is not None:
        return option
    if value := environ.get(CONFIG_ENV):
        return Path(value)
    return DEFAULT_CONFIG if DEFAULT_CONFIG.is_file() else None


def load_config(path: Path | None = None, environ: Mapping[str, str] | None = None) -> Config:
    """Read and check the configuration. ``path=None`` searches as the module says."""
    environ = os.environ if environ is None else environ
    path = find_config_file(path, environ)
    if path is None:
        return parse_config({}, base_dir=Path.cwd(), environ=environ)
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError as error:
        raise ConfigError(f"configuration file not found: {path}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: invalid TOML: {error}") from error
    try:
        return parse_config(data, base_dir=path.resolve().parent, environ=environ)
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from error


def parse_config(
    data: Mapping[str, Any], base_dir: Path, environ: Mapping[str, str] | None = None
) -> Config:
    """Build a ``Config`` from parsed TOML.

    Relative paths in ``[paths]`` are relative to ``base_dir``, the directory of the
    configuration file, except ``database``, which is relative to the state directory.
    """
    environ = os.environ if environ is None else environ
    _check_keys(data, {"paths", "network", "sources"}, "")
    paths = _table(data, "paths")
    _check_keys(paths, {"state_dir", "database", "basket_csv"}, "paths.")
    network = _table(data, "network")
    _check_keys(network, {"contact_url", "contact_email"}, "network.")

    if "state_dir" in paths:
        state_dir = base_dir / _string(paths, "state_dir", "paths.")
    elif value := environ.get(STATE_DIRECTORY_ENV):
        state_dir = Path(value)
    else:
        state_dir = base_dir / DEFAULT_STATE_DIR
    database = state_dir / _string(paths, "database", "paths.", default=str(DEFAULT_DATABASE))
    basket_csv = base_dir / _string(paths, "basket_csv", "paths.", default=str(DEFAULT_BASKET_CSV))

    sources: dict[str, SourceConfig] = {}
    for key, value in _table(data, "sources").items():
        if not isinstance(value, dict):
            raise ConfigError(f"sources.{key} must be a table")
        options = dict(value)
        enabled = options.pop("enabled", None)
        if not isinstance(enabled, bool):
            raise ConfigError(f"sources.{key}.enabled must be true or false")
        sources[key] = SourceConfig(key, enabled, MappingProxyType(options))

    return Config(
        state_dir=state_dir,
        database=database,
        basket_csv=basket_csv,
        contact_url=_string(network, "contact_url", "network.", default=""),
        contact_email=_string(network, "contact_email", "network.", default=""),
        sources=MappingProxyType(sources),
    )


def _check_keys(table: Mapping[str, Any], allowed: set[str], prefix: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        names = ", ".join(prefix + key for key in unknown)
        raise ConfigError(f"unknown configuration key: {names}")


def _table(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{key} must be a table")
    return value


def _string(table: Mapping[str, Any], key: str, prefix: str, default: str | None = None) -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"{prefix}{key} must be a string")
    return value
