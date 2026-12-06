"""Command line interface of ``collect-prices``.

Exit codes: 0 success, 1 error (configuration, data, database), 2 usage error
(argparse), 3 command not implemented yet.
"""

import argparse
import logging
import sqlite3
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from collect_prices import db
from collect_prices.basket import BasketError, load_basket
from collect_prices.config import Config, ConfigError, load_config

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NOT_IMPLEMENTED = 3

log = logging.getLogger("collect_prices")

# Commands of later milestones: name, help, milestone of docs/architecture.md.
_PLANNED = (
    ("collect", "collect the prices that are due this week", 2),
    ("probe", "send one polite request to each candidate site", 2),
    ("import-manual", "import shelf prices entered by a person in a CSV file", 3),
    ("import-statcan", "import the Statistics Canada benchmark prices", 4),
    ("export", "export the data to CSV, Excel or a Google Sheet", 5),
    ("report", "write the HTML reports", 6),
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="collect-prices",
        description="Collect and compare grocery basket prices.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="configuration file (default: $COLLECT_PRICES_CONFIG, else ./config.toml)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log debug messages")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    init_db = commands.add_parser("init-db", help="create or migrate the database")
    init_db.set_defaults(handler=_init_db)

    basket = commands.add_parser("load-basket", help="load the reference basket CSV")
    basket.add_argument("csv", nargs="?", type=Path, help="basket CSV (default: from config)")
    basket.set_defaults(handler=_load_basket)

    for name, help_text, milestone in _PLANNED:
        stub = commands.add_parser(name, help=f"{help_text} (not implemented yet)")
        stub.set_defaults(handler=_not_implemented(name, milestone))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    handler: Callable[[argparse.Namespace], int] = args.handler
    try:
        return handler(args)
    # Expected failures get one clear line, not a traceback.
    except (ConfigError, BasketError, db.DatabaseError, sqlite3.Error, OSError) as error:
        log.error("%s", error)
        return EXIT_ERROR


def _config(args: argparse.Namespace) -> Config:
    return load_config(args.config)


def _init_db(args: argparse.Namespace) -> int:
    config = _config(args)
    conn = db.connect(config.database)
    try:
        applied = db.migrate(conn)
        version = db.schema_version(conn)
    finally:
        conn.close()
    if applied:
        log.info("%s: applied migrations %s", config.database, applied)
    log.info("%s: schema version %d", config.database, version)
    return EXIT_OK


def _load_basket(args: argparse.Namespace) -> int:
    config = _config(args)
    path: Path = args.csv or config.basket_csv
    conn = db.open_database(config.database)
    try:
        result = load_basket(conn, path)
    finally:
        conn.close()
    log.info(
        "%s: %d inserted, %d updated, %d unchanged, %d deactivated",
        path,
        result.inserted,
        result.updated,
        result.unchanged,
        result.deactivated,
    )
    return EXIT_OK


def _not_implemented(name: str, milestone: int) -> Callable[[argparse.Namespace], int]:
    def handler(_args: argparse.Namespace) -> int:
        print(
            f"collect-prices: '{name}' is not implemented yet (milestone {milestone}"
            " of docs/architecture.md)",
            file=sys.stderr,
        )
        return EXIT_NOT_IMPLEMENTED

    return handler
