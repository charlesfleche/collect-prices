"""SQLite connection, transactions and schema migrations.

Migrations are the files ``migrations/NNNN_name.sql`` of this package, applied in
order. The ``schema_version`` table records each applied version. A migration runs in
one transaction with its ``schema_version`` row: it is applied completely or not at
all, so a migration file must not contain BEGIN or COMMIT. Never edit a migration
that is in a released commit; add a new one.
"""

import re
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from collect_prices.errors import CollectPricesError

# STRICT tables need SQLite 3.37. Debian 13 ships 3.46.
MIN_SQLITE_VERSION = (3, 37, 0)
BUSY_TIMEOUT_MS = 10_000
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_MIGRATION_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


class DatabaseError(CollectPricesError):
    """The database cannot be used: too old SQLite, newer schema, broken migration."""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str


def utc_now() -> str:
    """The current time in the timestamp format of the database."""
    return format_timestamp(datetime.now(UTC))


def format_timestamp(moment: datetime) -> str:
    """Format an aware datetime as UTC ``YYYY-MM-DDTHH:MM:SSZ``."""
    if moment.tzinfo is None:
        raise ValueError("naive datetime: give a timezone-aware datetime")
    return moment.astimezone(UTC).strftime(TIMESTAMP_FORMAT)


def parse_timestamp(text: str) -> datetime:
    """Read a timestamp of the database back into an aware UTC datetime."""
    return datetime.strptime(text, TIMESTAMP_FORMAT).replace(tzinfo=UTC)


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the database with the settings that every connection needs.

    The connection is in autocommit mode: write in ``transaction()`` blocks. Foreign keys
    are on (SQLite has them off by default, per connection). WAL lets a report read
    while the collector writes. ``path`` can be ``":memory:"`` in tests.
    """
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        raise DatabaseError(f"SQLite {sqlite3.sqlite_version} is too old, need 3.37 or later")
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, autocommit=True, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    # NORMAL is safe with WAL: a power loss can lose the last commits, never corrupt.
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Generator[sqlite3.Connection]:
    """Run a block in one write transaction: commit at the end, roll back on error.

    BEGIN IMMEDIATE takes the write lock at the start, so two writers wait for each
    other (busy timeout) instead of failing in the middle of the block. A transaction
    inside another one is a programming error: a rollback of the outer one would
    silently undo the inner commit (review of milestone 2, S2).
    """
    if conn.in_transaction:
        raise RuntimeError("transaction() inside an open transaction")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        # SQLite may have rolled back already (SQLITE_FULL, an interrupt): a second
        # ROLLBACK would raise and hide the original error.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


@contextmanager
def rolled_back(conn: sqlite3.Connection) -> Generator[sqlite3.Connection]:
    """Run a block in a transaction that is always rolled back (a dry run)."""
    if conn.in_transaction:
        raise RuntimeError("rolled_back() inside an open transaction")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


@contextmanager
def snapshot(conn: sqlite3.Connection) -> Generator[sqlite3.Connection]:
    """Read a consistent state with several queries, without taking the write lock.

    A collect that writes at the same time does not change what the block reads.
    """
    if conn.in_transaction:
        raise RuntimeError("snapshot() inside an open transaction")
    conn.execute("BEGIN DEFERRED")
    try:
        yield conn
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def load_migrations() -> list[Migration]:
    """Read the migration files of the package, sorted, and check their numbering."""
    migrations = []
    for entry in resources.files("collect_prices.migrations").iterdir():
        match = _MIGRATION_NAME.match(entry.name)
        if match is None:
            continue
        migrations.append(Migration(int(match[1]), entry.name, entry.read_text("utf-8")))
    migrations.sort(key=lambda migration: migration.version)
    versions = [migration.version for migration in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise DatabaseError(f"migration numbers must be 1, 2, 3... without gaps: {versions}")
    return migrations


def schema_version(conn: sqlite3.Connection) -> int:
    """The highest applied migration, 0 for an empty database."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if exists is None:
        return 0
    return conn.execute("SELECT coalesce(max(version), 0) FROM schema_version").fetchone()[0]


def migrate(conn: sqlite3.Connection, migrations: list[Migration] | None = None) -> list[int]:
    """Apply the missing migrations and return their versions."""
    migrations = load_migrations() if migrations is None else migrations
    with transaction(conn):
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            ) STRICT"""
        )
    current = schema_version(conn)
    latest = migrations[-1].version if migrations else 0
    if current > latest:
        raise DatabaseError(
            f"database schema version {current} is newer than this program ({latest})"
        )
    applied = []
    # A migration may rebuild a table that others reference (the SQLite "12 steps"):
    # foreign keys are off meanwhile, and foreign_key_check below guards the result.
    # The pragma has no effect inside a transaction, so it is set here.
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for migration in migrations[current:]:
            if _apply(conn, migration):
                applied.append(migration.version)
    finally:
        conn.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")
    return applied


def _apply(conn: sqlite3.Connection, migration: Migration) -> bool:
    """Apply one migration; False if another process applied it meanwhile."""
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Read the version again under the write lock: two processes that opened the
        # database at the same time must not both apply it (review m7 S1).
        done = conn.execute(
            "SELECT 1 FROM schema_version WHERE version = ?", (migration.version,)
        ).fetchone()
        if done is not None:
            conn.execute("ROLLBACK")
            return False
        # In autocommit mode executescript() adds no transaction control: the
        # file runs inside this BEGIN, and must not contain BEGIN or COMMIT.
        conn.executescript(migration.sql)
        # Foreign keys are off during migrations: check them all before COMMIT.
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise DatabaseError(f"migration {migration.name} breaks a foreign key")
        conn.execute(
            "INSERT INTO schema_version (version, name, applied_at) VALUES (?, ?, ?)",
            (migration.version, migration.name, utc_now()),
        )
        conn.execute("COMMIT")
        return True
    except BaseException as error:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        if isinstance(error, sqlite3.Error):
            raise DatabaseError(f"migration {migration.name} failed: {error}") from error
        raise


def backup(conn: sqlite3.Connection, target: Path) -> None:
    """Copy the database to ``target`` in one consistent step, then check the copy.

    The copy goes to a temporary file that replaces ``target`` at the end, so
    ``target`` is always a whole database (the latest one). ``Connection.backup``
    copies all the pages in one read transaction: a collect may write meanwhile.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.unlink(missing_ok=True)
    copy = sqlite3.connect(temporary)
    try:
        conn.backup(copy)
        check = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        copy.close()
    if check != "ok":
        temporary.unlink(missing_ok=True)
        raise DatabaseError(f"the backup copy fails its integrity check: {check}")
    temporary.replace(target)


def restore(conn: sqlite3.Connection, source: Path) -> None:
    """Replace the content of the database with the database ``source``.

    The caller holds the process lock, so no run writes meanwhile. The source is
    checked first; the live file keeps its owner, so the service can write it after.
    """
    old = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        check = old.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise DatabaseError(f"{source} fails its integrity check: {check}")
        old.backup(conn)
    except sqlite3.DatabaseError as error:
        raise DatabaseError(f"{source} is not a collect-prices database: {error}") from error
    finally:
        old.close()


def open_database(path: Path | str) -> sqlite3.Connection:
    """Connect and bring the schema up to date."""
    conn = connect(path)
    migrate(conn)
    return conn
