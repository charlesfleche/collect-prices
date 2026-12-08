"""Configuration: a TOML file, documented in ``config.example.toml``.

The file is found in this order: the ``--config`` option, the ``COLLECT_PRICES_CONFIG``
environment variable, ``config.toml`` in the current directory, then
``/etc/collect-prices/config.toml`` (the server). Without any of them, the defaults
apply, which suits a development checkout. The commands that send requests refuse the
defaults: they must share the database of the service (docs/politeness.md section 5).

Unknown keys are errors: a typing mistake must not silently fall back to a default.
Network values outside the hard limits of ``docs/politeness.md`` (section 2) are
errors too: the limits protect the owner from a typing mistake.
"""

import logging
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from decimal import Decimal
from importlib import resources
from pathlib import Path
from types import MappingProxyType
from typing import Any

from collect_prices.errors import CollectPricesError

log = logging.getLogger(__name__)

CONFIG_ENV = "COLLECT_PRICES_CONFIG"
DEFAULT_CONFIG = Path("config.toml")
SYSTEM_CONFIG = Path("/etc/collect-prices/config.toml")
# systemd sets it from StateDirectory=collect-prices: /var/lib/collect-prices.
STATE_DIRECTORY_ENV = "STATE_DIRECTORY"
DEFAULT_STATE_DIR = Path("state")
DEFAULT_DATABASE = Path("collect-prices.sqlite")


def packaged_file(name: str) -> Path:
    """A reference file shipped in the package (``collect_prices/data/reference``).

    The reference data is part of the program, so the deployed service needs no copy
    step (review of milestone 1, S5).
    """
    return Path(str(resources.files("collect_prices.data.reference").joinpath(name)))


DEFAULT_BASKET_CSV = packaged_file("nnfb_2019_basket.csv")
DEFAULT_EXTRA_BASKET_CSV = packaged_file("extra_basket.csv")
# The accepted matches, one CSV per source, under version control.
DEFAULT_MATCHES_DIR = Path(str(resources.files("collect_prices.data.matches")))
MIB = 1024 * 1024

# docs/politeness.md section 13.4: these sources stay disabled until the owner decides
# and the good-citizen agent updates that section.
DISABLED_SOURCES = MappingProxyType(
    {
        "walmart": "Akamai 418; robots.txt disallows search",
        "flipp": "terms of use forbid scraping and storing the content",
    }
)

# Default planned timer starts (docs/politeness.md section 6.1), America/Montreal.
DEFAULT_TIMER_STARTS = ("01:23", "06:47", "11:11", "14:37")
MAX_TIMER_STARTS = 8


class ConfigError(CollectPricesError):
    """The configuration file is missing, is not valid TOML, or has a wrong value."""


@dataclass(frozen=True, slots=True)
class SourceConfig:
    """One entry of ``[sources.<key>]``: one store.

    ``adapter`` names the code that reads the store (default: the key). ``banner``,
    ``store_name`` and ``address`` describe the store. ``store_id`` is the
    identifier of the store on the website of its banner, for an adapter that
    prices per store. The adapter checks ``options``.
    """

    key: str
    enabled: bool
    options: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    adapter: str = ""
    banner: str = ""
    store_name: str = ""
    address: str | None = None
    store_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "adapter", self.adapter or self.key)
        object.__setattr__(self, "banner", self.banner or self.key)
        object.__setattr__(self, "store_name", self.store_name or self.banner)


def _limit(default: float, low: float, high: float | None = None) -> Any:
    """A network setting with its default and its hard limits (inclusive)."""
    return field(default=default, metadata={"low": low, "high": high})


@dataclass(frozen=True, slots=True)
class NetworkConfig:
    """The ``[network]`` section. Defaults and hard limits: docs/politeness.md section 2.

    One connection per host and in total is not a setting: the client is sequential.
    """

    accept_language: str = "fr-CA,fr;q=0.9"
    keep_raw: bool = False
    min_delay_seconds: float = _limit(45, 10)
    jitter_seconds: float = _limit(30, 0, 600)
    requests_per_run: int = _limit(15, 1, 60)
    # Per rolling hour, all commands together (incident of 2026-12-08).
    requests_per_hour: int = _limit(10, 1, 20)
    requests_per_day: int = _limit(40, 1, 200)
    requests_per_week: int = _limit(250, 1, 1000)
    connect_timeout_seconds: float = _limit(10, 1, 30)
    read_timeout_seconds: float = _limit(30, 1, 60)
    total_timeout_seconds: float = _limit(60, 1, 120)
    max_body_bytes: int = _limit(5 * MIB, 1024, 20 * MIB)
    max_redirects: int = _limit(5, 0, 5)
    max_retries: int = _limit(2, 0, 3)
    robots_cache_hours: float = _limit(24, 1, 24)
    raw_retention_days: int = _limit(30, 1, 90)
    raw_max_bytes: int = _limit(200 * MIB, MIB, 1024 * MIB)


@dataclass(frozen=True, slots=True)
class BrowserConfig:
    """The ``[browser]`` section: the limits of the browser backend per site group.
    Defaults and hard limits: docs/politeness.md 2.3. A navigation is one page that
    the browser opens on purpose; it counts in the request budgets of the group."""

    min_delay_seconds: float = _limit(60, 30)
    jitter_seconds: float = _limit(60, 0, 600)
    dwell_min_seconds: float = _limit(8, 5, 120)
    dwell_max_seconds: float = _limit(25, 5, 120)
    navigations_per_run: int = _limit(12, 1, 30)
    navigations_per_day: int = _limit(30, 1, 60)
    navigations_per_week: int = _limit(200, 1, 400)
    navigation_timeout_seconds: float = _limit(45, 5, 90)
    challenge_wait_seconds: float = _limit(15, 1, 30)
    session_minutes: float = _limit(45, 1, 60)
    max_retries: int = _limit(1, 0, 1)

    def __post_init__(self) -> None:
        if self.dwell_max_seconds < self.dwell_min_seconds:
            raise ConfigError("browser.dwell_max_seconds is less than dwell_min_seconds")


@dataclass(frozen=True, slots=True)
class DiscoveryConfig:
    """``[discovery]``: the budget of the one-time keyword searches of ``match
    search``, per site group (docs/politeness.md 10.4). ``group_requests_per_day``
    caps all the requests of a group in a day: above it, discovery waits.
    ``enabled``: ``collect`` also searches after its price run. Off by default:
    turn it on only during the matching phase (smoke test 1, B1)."""

    enabled: bool = False
    searches_per_run: int = _limit(10, 1, 20)
    searches_per_day: int = _limit(20, 1, 40)
    searches_per_week: int = _limit(100, 1, 200)
    group_requests_per_day: int = _limit(50, 1, 50)


BACKENDS = ("httpx", "curl_cffi", "browser")


@dataclass(frozen=True, slots=True)
class GroupConfig:
    """``[groups.<site group>]``: how and where a company is read (politeness 2.1, 5).

    ``backend``: "httpx" (default), "curl_cffi" (3.4) or "browser" (14).
    ``impersonate``: the fixed Chrome profile of curl_cffi, for example "chrome152".
    ``run_on``: the host name of the only machine that reads the group; a collect
    on another machine skips it. Empty: any machine (development only).
    ``block_images``: the browser blocks images, media and fonts (14.4).
    """

    name: str
    backend: str = "httpx"
    impersonate: str = ""
    run_on: str = ""
    block_images: bool = True


@dataclass(frozen=True, slots=True)
class GsheetConfig:
    """``[gsheet]``: the Google Sheet that ``export gsheet`` updates.

    ``credentials_file`` is the JSON key of a service account. Without it, the file
    ``google-service-account.json`` of the systemd credentials directory
    (``$CREDENTIALS_DIRECTORY``, from ``LoadCredential=``) is used.
    """

    spreadsheet_id: str | None = None
    credentials_file: Path | None = None


NUMBER_FORMATS = ("fr-CA", "en-CA")
DEFAULT_MIN_COVERAGE = Decimal("0.7")
# The basket items priced per unit that Montreal stores sell by the piece
DEFAULT_SOLD_BY_THE_PIECE = frozenset({
    "romaine_lettuce_fresh", "iceberg_lettuce_fresh", "cucumber_fresh", "celery_fresh",
    "cantaloupe_fresh",
})  # fmt: skip
LANGUAGES = ("en",)


@dataclass(frozen=True, slots=True)
class ReportConfig:
    """``[report]``: how the reports and the exports compute and show prices.

    ``number_format`` "fr-CA" (2,99 $) or "en-CA" ($2.99); ``language`` of the page
    text (English only for now); ``min_coverage``, the share of the basket a store
    must price in a week to be compared; ``min_index_items``, the fewest items for a
    point of the price index; ``max_age_days``, the age after which a price never
    competes for "lowest"; ``sold_by_the_piece``, the items priced per unit that a
    store sells by the piece, so a product without a size is 1 unit.
    """

    number_format: str = "fr-CA"
    language: str = "en"
    # A store is compared in a week if it prices this share of the basket.
    min_coverage: Decimal = DEFAULT_MIN_COVERAGE
    min_index_items: int = 10
    max_age_days: int = 21
    sold_by_the_piece: frozenset[str] = DEFAULT_SOLD_BY_THE_PIECE
    # "lowest" only among at least this many banners with a current price (review
    # testdrive S2): two IGA stores and one other store made a "lowest" of 7 stores.
    min_lowest_stores: int = 3
    # Approximate matches (an organic product for an ordinary item) in the cross-store
    # comparisons: the ranking, "lowest" and the common items (review testdrive S4).
    compare_approx: bool = False


@dataclass(frozen=True, slots=True)
class Config:
    state_dir: Path
    database: Path
    basket_csv: Path
    network: NetworkConfig = field(default_factory=NetworkConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    discovery: DiscoveryConfig = field(default_factory=DiscoveryConfig)
    groups: Mapping[str, GroupConfig] = field(default_factory=lambda: MappingProxyType({}))
    # Planned timer starts, "HH:MM" in America/Montreal, sorted. The scheduler counts
    # the starts left in the week to split the work (docs/politeness.md section 6.2).
    timer_starts: tuple[str, ...] = DEFAULT_TIMER_STARTS
    # node_exporter textfile; None means no metrics file.
    metrics_textfile: Path | None = None
    sources: Mapping[str, SourceConfig] = field(default_factory=lambda: MappingProxyType({}))
    # The file the configuration came from; None for the built-in defaults.
    file: Path | None = None
    matches_dir: Path = DEFAULT_MATCHES_DIR
    # The extra basket (milestone 8): the items added to the NNFB.
    extra_basket_csv: Path = DEFAULT_EXTRA_BASKET_CSV
    gsheet: GsheetConfig = field(default_factory=GsheetConfig)
    report: ReportConfig = field(default_factory=ReportConfig)

    @property
    def raw_dir(self) -> Path:
        return self.state_dir / "raw"

    def group(self, name: str) -> GroupConfig:
        """The configuration of a site group; the defaults (httpx) if it has none."""
        return self.groups.get(name) or GroupConfig(name)


def require_file(config: Config, command: str) -> None:
    """Refuse the built-in defaults for a command that sends requests (politeness 5).

    A second database would be a second, blind collector on the same IP address: it
    would not see the breakers, the delays or the budgets of the service.
    """
    if config.file is None:
        raise ConfigError(
            f"{command} sends requests, so it needs the configuration file of the service"
            f" ({SYSTEM_CONFIG}, --config or ${CONFIG_ENV}), to share its database"
            " (docs/politeness.md section 5)"
        )


def find_config_file(
    option: Path | None, environ: Mapping[str, str], system: Path | None = None
) -> Path | None:
    """Return the configuration file to read, or None to use the defaults."""
    if option is not None:
        return option
    if value := environ.get(CONFIG_ENV):
        return Path(value)
    for candidate in (DEFAULT_CONFIG, system or SYSTEM_CONFIG):
        if candidate.is_file():
            return candidate
    return None


def load_config(
    path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    system: Path | None = None,
) -> Config:
    """Read and check the configuration. ``path=None`` searches as the module says."""
    environ = os.environ if environ is None else environ
    path = find_config_file(path, environ, system)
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
        config = parse_config(data, base_dir=path.resolve().parent, environ=environ)
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from error
    return replace(config, file=path)


def parse_config(
    data: Mapping[str, Any], base_dir: Path, environ: Mapping[str, str] | None = None
) -> Config:
    """Build a ``Config`` from parsed TOML.

    Relative paths in ``[paths]`` are relative to ``base_dir``, the directory of the
    configuration file, except ``database``, which is relative to the state directory.
    """
    environ = os.environ if environ is None else environ
    sections = {
        "paths", "network", "browser", "discovery", "groups", "schedule", "metrics",
        "sources", "gsheet", "report",
    }  # fmt: skip
    _check_keys(data, sections, "")
    paths = _table(data, "paths")
    _check_keys(
        paths,
        {"state_dir", "database", "basket_csv", "extra_basket_csv", "matches_dir"},
        "paths.",
    )

    if "state_dir" in paths:
        state_dir = base_dir / _string(paths, "state_dir", "paths.")
    elif value := environ.get(STATE_DIRECTORY_ENV):
        state_dir = Path(value)
    else:
        state_dir = base_dir / DEFAULT_STATE_DIR
    database = state_dir / _string(paths, "database", "paths.", default=str(DEFAULT_DATABASE))
    basket_csv = DEFAULT_BASKET_CSV
    if "basket_csv" in paths:
        basket_csv = base_dir / _string(paths, "basket_csv", "paths.")
    extra_basket_csv = DEFAULT_EXTRA_BASKET_CSV
    if "extra_basket_csv" in paths:
        extra_basket_csv = base_dir / _string(paths, "extra_basket_csv", "paths.")

    matches_dir = DEFAULT_MATCHES_DIR
    if "matches_dir" in paths:
        matches_dir = base_dir / _string(paths, "matches_dir", "paths.")

    metrics = _table(data, "metrics")
    _check_keys(metrics, {"textfile_path"}, "metrics.")
    textfile = _string(metrics, "textfile_path", "metrics.", default="")

    return Config(
        state_dir=state_dir,
        database=database,
        basket_csv=basket_csv,
        extra_basket_csv=extra_basket_csv,
        matches_dir=matches_dir,
        network=_parse_network(_table(data, "network")),
        browser=_parse_limits(BrowserConfig, _table(data, "browser"), "browser."),
        discovery=_parse_limits(DiscoveryConfig, _table(data, "discovery"), "discovery."),
        groups=_parse_groups(_table(data, "groups")),
        timer_starts=_parse_schedule(_table(data, "schedule")),
        metrics_textfile=base_dir / textfile if textfile else None,
        sources=_parse_sources(_table(data, "sources")),
        gsheet=_parse_gsheet(_table(data, "gsheet"), base_dir),
        report=_parse_report(_table(data, "report")),
    )


def _parse_report(table: Mapping[str, Any]) -> ReportConfig:
    _check_keys(
        table,
        {"number_format", "language", "min_coverage", "min_index_items", "max_age_days",
         "sold_by_the_piece", "min_lowest_stores", "compare_approx"},
        "report.",
    )  # fmt: skip
    number_format = _string(table, "number_format", "report.", default="fr-CA")
    if number_format not in NUMBER_FORMATS:
        raise ConfigError(f"report.number_format must be one of {', '.join(NUMBER_FORMATS)}")
    language = _string(table, "language", "report.", default="en")
    if language not in LANGUAGES:
        raise ConfigError(f"report.language must be one of {', '.join(LANGUAGES)}")
    coverage = table.get("min_coverage", 0.7)
    if (
        isinstance(coverage, bool)
        or not isinstance(coverage, (int, float))
        or not (0 <= coverage <= 1)
    ):
        raise ConfigError("report.min_coverage must be a number from 0 to 1")
    counts = {}
    for key, default in (("min_index_items", 10), ("max_age_days", 21), ("min_lowest_stores", 3)):
        value = table.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ConfigError(f"report.{key} must be a whole number of at least 1")
        counts[key] = value
    compare_approx = table.get("compare_approx", False)
    if not isinstance(compare_approx, bool):
        raise ConfigError("report.compare_approx must be true or false")
    pieces = table.get("sold_by_the_piece", sorted(DEFAULT_SOLD_BY_THE_PIECE))
    if not isinstance(pieces, list) or not all(isinstance(p, str) for p in pieces):
        raise ConfigError("report.sold_by_the_piece must be a list of basket item ids")
    return ReportConfig(
        number_format, language, Decimal(str(coverage)), counts["min_index_items"],
        counts["max_age_days"], frozenset(pieces), counts["min_lowest_stores"],
        compare_approx,
    )  # fmt: skip


def _parse_gsheet(table: Mapping[str, Any], base_dir: Path) -> GsheetConfig:
    _check_keys(table, {"spreadsheet_id", "credentials_file"}, "gsheet.")
    sheet = _string(table, "spreadsheet_id", "gsheet.", default="")
    if sheet and not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", sheet):
        raise ConfigError("gsheet.spreadsheet_id is not a Google Sheet id (the part of its URL"
                          " after /d/)")  # fmt: skip
    credentials = _string(table, "credentials_file", "gsheet.", default="")
    return GsheetConfig(sheet or None, base_dir / credentials if credentials else None)


# Removed by the owner decision of 2026-12-06 (docs/politeness.md 3.1): the requests
# are anonymous. An old configuration that still has them loads, and they are ignored.
IGNORED_NETWORK_KEYS = frozenset({"contact_url", "contact_email"})


def _parse_network(table: Mapping[str, Any]) -> NetworkConfig:
    for key in sorted(IGNORED_NETWORK_KEYS & set(table)):
        log.warning("network.%s is ignored: the requests carry no contact", key)
    table = {key: value for key, value in table.items() if key not in IGNORED_NETWORK_KEYS}
    return _parse_limits(NetworkConfig, table, "network.")


def _parse_groups(table: Mapping[str, Any]) -> Mapping[str, GroupConfig]:
    groups: dict[str, GroupConfig] = {}
    for name, value in table.items():
        prefix = f"groups.{name}."
        if not isinstance(value, dict):
            raise ConfigError(f"groups.{name} must be a table")
        _check_keys(value, {"backend", "impersonate", "run_on", "block_images"}, prefix)
        backend = _string(value, "backend", prefix, default="httpx")
        if backend not in BACKENDS:
            raise ConfigError(f"{prefix}backend must be one of {', '.join(BACKENDS)}")
        if backend == "browser":
            # The probe of 2026-12-07 found no banner that needs it (politeness 13.4).
            raise ConfigError(f"{prefix}backend: the browser backend is not built yet")
        impersonate = _string(value, "impersonate", prefix, default="")
        if backend == "curl_cffi" and not re.fullmatch(r"chrome[0-9]+", impersonate):
            # One fixed real Chrome profile per group (docs/politeness.md 3.4).
            raise ConfigError(f"{prefix}impersonate must name a Chrome profile, like chrome152")
        if backend != "curl_cffi" and impersonate:
            raise ConfigError(f"{prefix}impersonate is only for the curl_cffi backend")
        block_images = value.get("block_images", True)
        if not isinstance(block_images, bool):
            raise ConfigError(f"{prefix}block_images must be true or false")
        run_on = _string(value, "run_on", prefix, default="")
        groups[name] = GroupConfig(name, backend, impersonate, run_on, block_images)
    return MappingProxyType(groups)


def _parse_limits[T](cls: type[T], table: Mapping[str, Any], prefix: str) -> T:
    """A section of settings with defaults and hard limits (``_limit``)."""
    known = {f.name: f for f in fields(cls)}  # ty: ignore[invalid-argument-type]
    _check_keys(table, set(known), prefix)
    values: dict[str, Any] = {}
    for key, value in table.items():
        kind = known[key].type
        name = f"{prefix}{key}"
        if kind is bool:
            if not isinstance(value, bool):
                raise ConfigError(f"{name} must be true or false")
        elif kind is str:
            if not isinstance(value, str):
                raise ConfigError(f"{name} must be a string")
        else:
            expected = int if kind is int else (int, float)
            if isinstance(value, bool) or not isinstance(value, expected):
                raise ConfigError(f"{name} must be {'an integer' if kind is int else 'a number'}")
            low, high = known[key].metadata["low"], known[key].metadata["high"]
            if value < low or (high is not None and value > high):
                bounds = f"at least {low}" if high is None else f"between {low} and {high}"
                raise ConfigError(f"{name} = {value} is outside the hard limit: {bounds}")
        values[key] = value
    return cls(**values)


def _parse_schedule(table: Mapping[str, Any]) -> tuple[str, ...]:
    _check_keys(table, {"timer_starts"}, "schedule.")
    starts = table.get("timer_starts", list(DEFAULT_TIMER_STARTS))
    if not isinstance(starts, list) or not starts:
        raise ConfigError("schedule.timer_starts must be a non-empty list of 'HH:MM'")
    for start in starts:
        if not isinstance(start, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", start):
            raise ConfigError(f"schedule.timer_starts: {start!r} is not 'HH:MM'")
    if len(set(starts)) > MAX_TIMER_STARTS:
        raise ConfigError(f"schedule.timer_starts: at most {MAX_TIMER_STARTS} starts per day")
    return tuple(sorted(set(starts)))


def _parse_sources(table: Mapping[str, Any]) -> Mapping[str, SourceConfig]:
    sources: dict[str, SourceConfig] = {}
    for key, value in table.items():
        if not isinstance(value, dict):
            raise ConfigError(f"sources.{key} must be a table")
        options = dict(value)
        enabled = options.pop("enabled", None)
        if not isinstance(enabled, bool):
            raise ConfigError(f"sources.{key}.enabled must be true or false")
        if not re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)*", key):
            raise ConfigError(f"sources.{key}: a source key must be lower_snake_case")
        described = {}
        for name in ("adapter", "banner", "store_name", "address", "store_id"):
            if name in options:
                described[name] = _string(options, name, f"sources.{key}.")
                del options[name]
        adapter = described.get("adapter", key)
        for name in {key, adapter} & set(DISABLED_SOURCES):
            if enabled:
                raise ConfigError(
                    f"sources.{key} cannot be enabled: {DISABLED_SOURCES[name]}"
                    " (docs/politeness.md section 13.4)"
                )
        sources[key] = SourceConfig(key, enabled, MappingProxyType(options), **described)
    return MappingProxyType(sources)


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
