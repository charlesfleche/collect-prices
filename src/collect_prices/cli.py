"""Command line interface of ``collect-prices``.

Exit codes: 0 success, 1 error (configuration, data, database), 2 usage error
(argparse), 3 command not implemented yet.
"""

import argparse
import logging
import signal
import sqlite3
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn

from collect_prices import (
    dataset,
    db,
    export,
    manual,
    matching,
    operations,
    report,
    statcan,
    storecheck,
    suggest,
)  # fmt: skip
from collect_prices.basket import load_baskets
from collect_prices.config import Config, load_config, require_file
from collect_prices.errors import CollectPricesError, UsageError
from collect_prices.http import SystemClock
from collect_prices.probe import SITES, format_table
from collect_prices.report import demo
from collect_prices.runs import AlreadyRunning, process_lock

EXIT_OK = 0
EXIT_ERROR = 1
# A collect that ran, but a site blocked it or a source stopped (review si-role S2).
EXIT_ALARM = 3  # 2 is a usage error of argparse

log = logging.getLogger("collect_prices")

# Commands of later milestones: name, help, milestone of docs/architecture.md.


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="collect-prices",
        description="Collect and compare grocery basket prices.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="configuration file (default: $COLLECT_PRICES_CONFIG, else ./config.toml,"
        " else /etc/collect-prices/config.toml)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log debug messages")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    init_db = commands.add_parser("init-db", help="create or migrate the database")
    init_db.set_defaults(handler=_init_db)

    _add_database_commands(commands)

    basket = commands.add_parser(
        "load-basket", help="load the reference basket CSV files (NNFB and extra)"
    )
    basket.add_argument("csv", nargs="?", type=Path, help="NNFB basket CSV (default: from config)")
    basket.add_argument("--extra", type=Path, help="extra basket CSV (default: from config)")
    basket.add_argument(
        "--force",
        action="store_true",
        help="load even if the file deactivates more than a quarter of the items",
    )
    basket.set_defaults(handler=_load_basket)

    collect = commands.add_parser(
        "collect", help="collect this run's share of the prices due this week"
    )
    collect.add_argument(
        "--dry-run", action="store_true", help="print the plan and send no request"
    )
    collect.set_defaults(handler=_collect)

    probe_parser = commands.add_parser(
        "probe",
        help="send one polite request to each candidate site (run by hand only)",
    )
    probe_parser.add_argument(
        "sites", nargs="*", metavar="SITE",
        help=f"sites to probe (default: all except the enabled sources):"
        f" {', '.join(s.key for s in SITES)}",
    )  # fmt: skip
    probe_parser.add_argument(
        "--force", action="store_true", help="probe a host probed less than 30 days ago"
    )
    probe_parser.add_argument(
        "--check-store", metavar="SOURCE",
        help="instead of the sites, request one product of SOURCE (--product) and print the"
        " store that the answer names (review m8 B1)",
    )  # fmt: skip
    probe_parser.add_argument(
        "--product", metavar="ID",
        help="with --check-store: the product page URL (Metro, Super C, Maxi, Provigo) or the"
        " article number (IGA)",
    )  # fmt: skip
    probe_parser.add_argument(
        "--store", metavar="ID",
        help="with --check-store: ask for this store id instead of the configured one",
    )  # fmt: skip
    probe_parser.set_defaults(handler=_probe)

    manual_import = commands.add_parser(
        "import-manual", help="import shelf prices that a person entered in a CSV file"
    )
    manual_import.add_argument("file", type=Path, help="CSV file (see manual-template)")
    manual_import.add_argument(
        "--replace",
        action="store_true",
        help="replace the readings already recorded for the visits and items of the file",
    )
    manual_import.set_defaults(handler=_import_manual)

    template = commands.add_parser(
        "manual-template", help="write the CSV to fill in a store, one row per basket item"
    )
    template.add_argument("--source", required=True, help="a source with adapter = manual")
    template.add_argument("-o", "--output", type=Path, help="file to write (default: stdout)")
    template.set_defaults(handler=_manual_template)

    statcan_parser = commands.add_parser(
        "import-statcan",
        help="import the Statistics Canada benchmark (table 18-10-0245-01)",
    )
    statcan_parser.add_argument(
        "--file",
        type=Path,
        help="a local 18100245-eng.zip or 18100245.csv; without it, download the table"
        " (one conditional request per week, from [sources.statcan])",
    )
    statcan_parser.set_defaults(handler=_import_statcan)

    _add_match(commands)

    _add_export(commands)
    report_parser = commands.add_parser(
        "report", help="write the HTML report pages (basket, items, evolution, quality)"
    )
    report_parser.add_argument("directory", type=Path, metavar="OUTDIR")
    report_parser.set_defaults(handler=_report)
    demo_parser = commands.add_parser(
        "demo-report", help="write the report of a synthetic dataset (invented stores)"
    )
    demo_parser.add_argument("directory", type=Path, metavar="OUTDIR")
    demo_parser.set_defaults(handler=_demo_report)

    source = commands.add_parser("source", help="manage the sources")
    source_commands = source.add_subparsers(dest="source_command", required=True)
    reset = source_commands.add_parser(
        "reset", help="show the incidents of a source and close its breaker after a yes"
    )
    reset.add_argument("source", help="source key, as in the configuration")
    reset.set_defaults(handler=_source_reset)

    return parser


class Terminated(SystemExit):
    """SIGTERM from systemd (stop, shutdown, RuntimeMaxSec)."""


def _add_match(commands: argparse._SubParsersAction) -> None:
    """match suggest (sitemap) and match search (the site's search, politeness 10.4)."""
    match = commands.add_parser("match", help="find the products of a source")
    match_commands = match.add_subparsers(dest="match_command", required=True)
    suggest_parser = match_commands.add_parser(
        "suggest",
        help="propose product URLs from the sitemap of the site (one request per 30 days)",
    )
    suggest_parser.add_argument("--source", required=True, help="source key")
    suggest_parser.add_argument(
        "--limit", type=int, default=3, help="URLs per basket item (default: 3)"
    )
    suggest_parser.set_defaults(handler=_match_suggest)
    search_parser = match_commands.add_parser(
        "search",
        help="search the basket items with the site's own search, within the discovery"
        " budget (the collect timer also runs it after the price run)",
    )
    search_parser.add_argument("--source", required=True, help="source key")
    search_parser.add_argument(
        "--item", action="append", default=None,
        help="search only this item (repeatable); an item already searched is skipped",
    )  # fmt: skip
    search_parser.add_argument(
        "--again", action="store_true",
        help="with --item: search the item again, even if it was already searched",
    )  # fmt: skip
    search_parser.set_defaults(handler=_match_search)
    _add_match_decisions(match_commands)


def _add_match_decisions(match_commands: argparse._SubParsersAction) -> None:
    """list, accept, reject, remove and export: the matches in the database (m8 S4)."""
    list_parser = match_commands.add_parser(
        "list", help="print the accepted matches, or the open candidates of match search"
    )
    list_parser.add_argument("--source", help="only this source")
    list_parser.add_argument("--item", help="only this basket item")
    list_parser.add_argument(
        "--candidates", action="store_true", help="the open candidates, with their ids"
    )
    list_parser.set_defaults(handler=_match_list)
    accept = match_commands.add_parser(
        "accept",
        help="accept a candidate (CANDIDATE_ID), or a product page (ITEM SOURCE URL)",
    )
    accept.add_argument("what", nargs="+", metavar="CANDIDATE_ID | ITEM SOURCE URL")
    accept.add_argument("--source", help="with a candidate: another source of its banner")
    accept.add_argument("--product-id", help="with a URL: the product id (IGA article number)")
    accept.add_argument(
        "--approx", action="store_true", help="a close substitute, not the item itself"
    )
    accept.add_argument("--by", help="who accepts it (default: the user)")
    accept.add_argument(
        "--yes", action="store_true", help="accept without asking, after the check (scripts)"
    )
    accept.set_defaults(handler=_match_accept)
    reject = match_commands.add_parser("reject", help="reject open candidates")
    reject.add_argument("ids", nargs="+", type=int, metavar="CANDIDATE_ID")
    reject.add_argument("--by", help="who rejects them (default: the user)")
    reject.set_defaults(handler=_match_reject)
    remove = match_commands.add_parser(
        "remove", help="end the match of an item at a source; its past readings stay"
    )
    remove.add_argument("source", metavar="SOURCE")
    remove.add_argument("item", metavar="ITEM")
    remove.add_argument("product", nargs="?", metavar="PRODUCT", help="product id or URL")
    remove.set_defaults(handler=_match_remove)
    export = match_commands.add_parser(
        "export", help="write the accepted matches as one CSV per source, for version control"
    )
    export.add_argument("directory", type=Path, metavar="DIR")
    export.set_defaults(handler=_match_export)


def _add_database_commands(commands: argparse._SubParsersAction) -> None:
    """backup, restore and query: the database as the service user (review m7 B1, S2)."""
    backup = commands.add_parser(
        "backup",
        help="copy the database in one consistent step (default: <state_dir>/backup/)",
    )
    backup.add_argument("destination", type=Path, nargs="?", metavar="DEST")
    backup.set_defaults(handler=_backup)
    restore = commands.add_parser(
        "restore", help="replace the content of the database with a backup copy"
    )
    restore.add_argument("source", type=Path, metavar="FILE")
    restore.set_defaults(handler=_restore)
    query = commands.add_parser(
        "query", help="run one read-only SQL statement and print the rows, tab-separated"
    )
    query.add_argument("sql", metavar="SQL")
    query.set_defaults(handler=_query)


def _on_sigterm(signum: int, _frame: object) -> NoReturn:
    # An exception, so that the finally blocks run: the request row is completed,
    # the run is closed and the metrics are written (politeness 11.2).
    raise Terminated(128 + signum)


def main(argv: Sequence[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _on_sigterm)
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
    except AlreadyRunning as error:
        log.info("%s; nothing to do", error)  # section 5: exit with success
        return EXIT_OK
    # A locked or full database and a missing file are expected too. Anything else is
    # a bug and keeps its traceback (review of milestone 2, S5).
    except (CollectPricesError, sqlite3.OperationalError, OSError) as error:
        log.error("%s", error, exc_info=args.verbose)
        return EXIT_ERROR


def _config(args: argparse.Namespace) -> Config:
    return load_config(args.config)


@contextmanager
def _exclusive(state_dir: Path) -> Generator[None]:
    """The process lock, for a command that must fail, not succeed, while a run holds it."""
    try:
        lock = process_lock(state_dir)
        lock.__enter__()
    except AlreadyRunning as error:
        raise CollectPricesError(f"{error}: try again when the run ends") from error
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _init_db(args: argparse.Namespace) -> int:
    config = _config(args)
    # Under the lock: a deployment never migrates under a running collect (review m7 S1).
    with _exclusive(config.state_dir):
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


def _backup(args: argparse.Namespace) -> int:
    config = _config(args)
    target = args.destination or config.state_dir / "backup" / config.database.name
    conn = db.connect(config.database)
    try:
        db.backup(conn, target)
    finally:
        conn.close()
    log.info("%s: copied to %s", config.database, target)
    return EXIT_OK


def _restore(args: argparse.Namespace) -> int:
    config = _config(args)
    source = args.source
    if not source.is_file():
        raise UsageError(f"no backup file at {source}")
    with _exclusive(config.state_dir):
        conn = db.connect(config.database)
        try:
            db.restore(conn, source)
            db.migrate(conn)
        finally:
            conn.close()
    log.info("%s: restored from %s", config.database, source)
    return EXIT_OK


def _query(args: argparse.Namespace) -> int:
    """Read the database as the service user, so no file of the state directory changes
    owner (review m7 B1). The connection is read-only: a write fails."""
    config = _config(args)
    path = config.database
    if not path.is_file():
        raise UsageError(f"no database at {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=db.BUSY_TIMEOUT_MS / 1000)
    try:
        cursor = conn.execute(args.sql)
        if cursor.description is not None:
            print("\t".join(column[0] for column in cursor.description))
        for row in cursor:
            print("\t".join("" if value is None else str(value) for value in row))
    finally:
        conn.close()
    return EXIT_OK


def _load_basket(args: argparse.Namespace) -> int:
    config = _config(args)
    files = {
        "nnfb": args.csv or config.basket_csv,
        "extra": args.extra or config.extra_basket_csv,
    }
    path = ", ".join(str(p) for p in files.values())
    conn = db.open_database(config.database)
    try:
        result = load_baskets(conn, files, force=args.force)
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


def _collect(args: argparse.Namespace) -> int:
    config = _config(args)
    require_file(config, "collect")
    operations.collect(config, operations.Environment(), dry_run=args.dry_run)
    if args.dry_run:
        return EXIT_OK
    alarms = operations.last_collect_alarms(config)
    for line in alarms:
        log.error("needs a person: %s", line)
    return EXIT_ALARM if alarms else EXIT_OK


def _probe(args: argparse.Namespace) -> int:
    if not sys.stdin.isatty():
        # A timer has no terminal; `systemd-run --pty` has one (politeness 13.5).
        log.error("probe is for a person at a terminal, not for a timer or a script")
        return EXIT_ERROR
    config = _config(args)
    require_file(config, "probe")
    if args.check_store:
        if not args.product or args.sites:
            raise UsageError("--check-store needs --product and no SITE")
        env = operations.Environment()
        for line in operations.run_check_store(
            config, env, args.check_store, args.product, args.store
        ):
            print(line)
        return EXIT_OK
    if args.product or args.store:
        raise UsageError("--product and --store go with --check-store")
    results = operations.run_probe(config, operations.Environment(), args.sites, force=args.force)
    print(format_table(results))
    return EXIT_OK


def _import_manual(args: argparse.Namespace) -> int:
    config = _config(args)
    result = manual.import_file(config, args.file, SystemClock().now(), replace=args.replace)
    log.info(
        "%s: run %d, %d observations imported, %d already known, %d replaced,"
        " %d rows without a price",
        args.file,
        result.run_id,
        result.imported,
        result.already_known,
        result.replaced,
        result.skipped_empty,
    )
    return EXIT_OK


def _manual_template(args: argparse.Namespace) -> int:
    config = _config(args)
    if args.source not in manual.manual_sources(config):
        raise UsageError(
            f'{args.source} is not a source with adapter = "manual" in the configuration'
        )
    conn = db.open_database(config.database)
    try:
        if args.output is None:
            count = manual.write_template(conn, args.source, SystemClock().now(), sys.stdout)
        else:
            with args.output.open("w", encoding="utf-8", newline="") as out:
                count = manual.write_template(conn, args.source, SystemClock().now(), out)
    finally:
        conn.close()
    if count == 0:
        log.warning("the basket is empty: run `collect-prices load-basket` first")
    return EXIT_OK


def _import_statcan(args: argparse.Namespace) -> int:
    config = _config(args)
    if args.file is not None:
        conn = db.open_database(config.database)
        try:
            statcan.import_table(conn, args.file, SystemClock().now())
        finally:
            conn.close()
        return EXIT_OK
    require_file(config, "import-statcan")
    done = operations.collect_source(
        config, operations.Environment(), "statcan", command="import-statcan"
    )
    if done == 0:
        log.info("statcan: nothing to do (the table was already checked this week)")
    return EXIT_OK


def _add_export(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    exports = commands.add_parser(
        "export",
        help="export latest prices, history, weekly basket cost and the StatCan benchmark",
    )
    export_commands = exports.add_subparsers(dest="export_command", required=True)
    to_csv = export_commands.add_parser("csv", help="one CSV file per table in DIR")
    to_csv.add_argument("directory", type=Path, metavar="DIR")
    to_csv.add_argument(
        "--csv-dialect",
        choices=export.CSV_DIALECTS,
        default="en",
        help="en: commas and 6.49 (for programs); fr: semicolons and 6,49 (Excel in French)",
    )
    to_csv.set_defaults(handler=_export)
    to_xlsx = export_commands.add_parser(
        "xlsx", help="an Excel workbook, one sheet per table (extra xlsx)"
    )
    to_xlsx.add_argument("file", type=Path, metavar="FILE")
    to_xlsx.set_defaults(handler=_export)
    to_gsheet = export_commands.add_parser(
        "gsheet",
        help="replace the tabs of the Google Sheet of [gsheet] (extra gsheet)",
    )
    to_gsheet.set_defaults(handler=_export)


def _export(args: argparse.Namespace) -> int:
    config = _config(args)
    success = False
    try:
        api = export.google_api(config) if args.export_command == "gsheet" else None
        conn = db.open_database(config.database)
        try:
            tables = dataset.all_tables(conn, config.report)
        finally:
            conn.close()
        if args.export_command == "csv":
            for path in export.export_csv(tables, args.directory, args.csv_dialect):
                print(path)
        elif args.export_command == "xlsx":
            export.export_xlsx(dataset.for_people(tables), args.file)
            print(args.file)
        else:
            assert api is not None
            export.export_gsheet(dataset.for_people(tables), api)
            print(f"https://docs.google.com/spreadsheets/d/{config.gsheet.spreadsheet_id}")
        success = True
    finally:
        export.write_metrics(config, SystemClock().now(), success=success)
    log.info(
        "export %s: %s",
        args.export_command,
        ", ".join(f"{t.name}={len(t.rows)}" for t in tables),
    )
    return EXIT_OK


def _report(args: argparse.Namespace) -> int:
    config = _config(args)
    conn = db.open_database(config.database)
    try:
        data = dataset.report_data(conn, sold_by_the_piece=config.report.sold_by_the_piece)
    finally:
        conn.close()
    for path in report.write_report(data, args.directory, SystemClock().now(), config.report):
        print(path)
    return EXIT_OK


def _demo_report(args: argparse.Namespace) -> int:
    settings = _config(args).report
    conn = demo.demo_database()
    try:
        data = dataset.report_data(conn, sold_by_the_piece=settings.sold_by_the_piece)
    finally:
        conn.close()
    for path in report.write_report(data, args.directory, demo.DEMO_NOW, settings, demo=True):
        print(path)
    return EXIT_OK


def _match_search(args: argparse.Namespace) -> int:
    config = _config(args)
    if args.again and not args.item:
        raise UsageError("--again needs --item: name the items to search again")
    items = set(args.item) if args.item else None
    env = operations.Environment()
    for key, result in operations.run_search(config, env, args.source, items, again=args.again):
        print(
            f"{key}: {result.searched} searched, {result.failed} failed, {result.left} left"
            + (f", {result.reused} from a search of this week" if result.reused else "")
            + (f" (stopped: {result.stopped_by})" if result.stopped_by else "")
        )
        if result.kept:
            print(f"not searched again: {', '.join(result.kept)}: the same query was"
                  " searched this ISO week (docs/politeness.md 10.4)")  # fmt: skip
    print(f"Candidates: collect-prices match list --candidates --source {args.source}")
    return EXIT_OK


@contextmanager
def _database(args: argparse.Namespace) -> Generator[tuple[Config, sqlite3.Connection]]:
    config = _config(args)
    conn = db.open_database(config.database)
    try:
        yield config, conn
    finally:
        conn.close()


def _print_rows(rows: list[sqlite3.Row]) -> None:
    if not rows:
        print("(none)")
        return
    print("\t".join(rows[0].keys()))
    for row in rows:
        print("\t".join("" if value is None else str(value) for value in row))


def _match_list(args: argparse.Namespace) -> int:
    with _database(args) as (config, conn):
        if args.candidates:
            _print_rows(matching.list_candidates(conn, config, args.source, args.item))
            old = config.state_dir / "candidates"
            if old.is_dir() and any(old.glob("*.csv")):
                # Smoke test 1, B9: the files of before migration 0014 are not read.
                log.warning("the old candidate files in %s are ignored since migration 14:"
                            " run `match search --item ITEM --again` for an item", old)  # fmt: skip
        else:
            _print_rows(matching.list_matches(conn, args.source, args.item))
    return EXIT_OK


def _match_accept(args: argparse.Namespace) -> int:
    """One request reads the product at the store first (smoke test 1, B8)."""
    candidate = product = None
    if len(args.what) == 1 and args.what[0].isdigit():
        candidate = int(args.what[0])
    elif len(args.what) == 3 and args.source is None:
        product = (args.what[0], args.what[1], args.what[2])
    else:
        raise UsageError("give CANDIDATE_ID, or ITEM SOURCE URL")

    def confirm(checked: storecheck.Checked) -> bool:
        info, reading = checked.info, checked.reading
        size = info.size_text or "no size"
        if reading is None:  # a recent candidate: no request (politeness 10.4)
            print(
                f"product {info.source_product_id}: {info.name} ({size}),"
                f" {checked.price_text or 'no price'} in the search of {checked.found_at}"
            )
            print("not read again: the first collect reads the page at the store")
        else:
            store = reading.store_id or "(the only one)"
            print(f"product {info.source_product_id}: {info.name} ({size}),"
                  f" {reading.shelf_price} $ at store {store}")  # fmt: skip
            if reading.note:
                print(f"note: {reading.note}")
        print(f"page: {checked.url}")
        if args.yes:
            return True
        try:
            answer = input("Accept this product for the item? Type yes: ")
        except EOFError:
            answer = ""
        return answer.strip().lower() == "yes"

    done = operations.run_accept(
        _config(args), operations.Environment(), confirm=confirm, by=args.by,
        confidence="approx" if args.approx else "exact", candidate=candidate, product=product,
        product_id=args.product_id, source_key=args.source,
    )  # fmt: skip
    if done is None:
        print("not accepted")
        return EXIT_ERROR
    state = "accepted" if done.added else "already accepted, updated"
    print(f"{done.source}: {done.item_id} = {done.source_product_id} ({state})")
    return EXIT_OK


def _match_reject(args: argparse.Namespace) -> int:
    with _database(args) as (_, conn):
        count = matching.reject(conn, args.ids, SystemClock().now(), args.by)
    print(f"{count} candidates rejected")
    return EXIT_OK


def _match_remove(args: argparse.Namespace) -> int:
    with _database(args) as (_, conn):
        count = matching.remove(conn, args.source, args.item, SystemClock().now(), args.product)
    if count == 0:
        raise UsageError(f"no active match of {args.item} at {args.source}")
    print(f"{count} matches removed; their past readings keep the item")
    return EXIT_OK


def _match_export(args: argparse.Namespace) -> int:
    with _database(args) as (_, conn):
        for path in matching.export(conn, args.directory):
            print(path)
    return EXIT_OK


def _match_suggest(args: argparse.Namespace) -> int:
    found = suggest.match_suggest(
        _config(args), args.source, operations.Environment(), limit=args.limit
    )
    print(suggest.format_suggestions(found))
    log.info(
        "%d suggestions: check each page, then copy the accepted ones to the matches file"
        " with confidence, accepted_by and accepted_at",
        len(found),
    )
    return EXIT_OK


def _source_reset(args: argparse.Namespace) -> int:
    config = _config(args)
    # The lock keeps a reset from interleaving with a trip of a running collect.
    with process_lock(config.state_dir):
        conn = db.open_database(config.database)
        try:
            operations.reset_source(conn, args.source, _ask, print, db.utc_now())
        finally:
            conn.close()
    return EXIT_OK


def _ask(question: str) -> str:
    """input(), where the end of the input means "no" (review of milestone 2, N1)."""
    try:
        return input(question)
    except EOFError:
        print()
        return ""
