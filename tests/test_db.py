import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from collect_prices import db

NOW = "2026-12-06T13:00:00Z"


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    return db.open_database(tmp_path / "test.sqlite")


def test_new_database_is_at_latest_version(conn: sqlite3.Connection) -> None:
    assert db.schema_version(conn) == len(db.load_migrations())


def test_connection_settings(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.autocommit is True


def test_migrate_is_idempotent(conn: sqlite3.Connection) -> None:
    assert db.migrate(conn) == []
    rows = conn.execute("SELECT version, name FROM schema_version").fetchall()
    expected = [(m.version, m.name) for m in db.load_migrations()]
    assert [tuple(row) for row in rows] == expected
    assert expected[0] == (1, "0001_initial.sql")


def test_reopen_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "dir" / "db.sqlite"  # parent directories are created
    conn = db.open_database(path)
    conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('a', 'A', 'A store')")
    conn.close()
    conn = db.open_database(path)
    assert conn.execute("SELECT count(*) FROM sources").fetchone()[0] == 1


def test_migrations_are_numbered_without_gaps() -> None:
    migrations = db.load_migrations()
    assert [m.version for m in migrations] == list(range(1, len(migrations) + 1))
    for migration in migrations:
        assert "BEGIN" not in migration.sql.upper().split()
        assert "COMMIT" not in migration.sql.upper().replace(";", " ").split()


def test_failed_migration_is_rolled_back() -> None:
    conn = db.connect(":memory:")
    migrations = [
        db.Migration(1, "0001_a.sql", "CREATE TABLE a (x INTEGER) STRICT;"),
        db.Migration(2, "0002_b.sql", "CREATE TABLE b (x INTEGER); INSERT INTO nope VALUES (1);"),
    ]
    with pytest.raises(db.DatabaseError, match=r"0002_b\.sql failed"):
        db.migrate(conn, migrations)
    assert db.schema_version(conn) == 1
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema")}
    assert "a" in tables
    assert "b" not in tables
    assert not conn.in_transaction


def test_refuses_newer_schema() -> None:
    conn = db.connect(":memory:")
    db.migrate(conn, [db.Migration(1, "0001_a.sql", "CREATE TABLE a (x INTEGER);")])
    with pytest.raises(db.DatabaseError, match="newer than this program"):
        db.migrate(conn, [])


def test_transaction_commits_and_rolls_back(conn: sqlite3.Connection) -> None:
    with db.transaction(conn):
        conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('a', 'A', 'A')")
    with pytest.raises(sqlite3.IntegrityError), db.transaction(conn):
        conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('b', 'B', 'B')")
        conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('a', 'A', 'A')")
    keys = [row[0] for row in conn.execute("SELECT key FROM sources")]
    assert keys == ["a"]
    assert not conn.in_transaction


def test_timestamps() -> None:
    moment = datetime(2026, 12, 6, 8, 30, 0, tzinfo=timezone(timedelta(hours=-5)))
    assert db.format_timestamp(moment) == "2026-12-06T13:30:00Z"
    assert db.utc_now().endswith("Z")
    with pytest.raises(ValueError, match="naive"):
        db.format_timestamp(datetime(2026, 12, 6))  # noqa: DTZ001
    assert datetime.strptime(db.utc_now(), db.TIMESTAMP_FORMAT).replace(tzinfo=UTC)


def _insert_observation_chain(conn: sqlite3.Connection) -> tuple[int, int]:
    conn.execute("INSERT INTO sources (id, key, banner, store_name) VALUES (1, 's', 'S', 'S')")
    conn.execute(
        "INSERT INTO products (id, source_id, source_product_id, name, first_seen_at,"
        " last_seen_at) VALUES (1, 1, 'p1', 'Milk', ?, ?)",
        (NOW, NOW),
    )
    conn.execute("INSERT INTO runs (id, command, started_at) VALUES (1, 'collect', ?)", (NOW,))
    return 1, 1


def test_observation_constraints(conn: sqlite3.Connection) -> None:
    run_id, product_id = _insert_observation_chain(conn)
    insert = (
        "INSERT INTO observations (run_id, product_id, observed_at, shelf_price_cents,"
        " on_sale, unit_price_cents, unit_price_basis) VALUES (?, ?, ?, ?, ?, ?, ?)"
    )
    conn.execute(insert, (run_id, product_id, NOW, 649, 0, 162, "L"))
    bad_rows = [
        (run_id, product_id, NOW, 649, 0, None, None),  # second reading in the same run
        (run_id, 99, NOW, 649, 0, None, None),  # unknown product
        (run_id, product_id, "2026-12-06 13:00:00", 649, 0, None, None),  # timestamp format
        (run_id, product_id, NOW, -1, 0, None, None),  # negative price
        (run_id, product_id, NOW, "6.49", 0, None, None),  # STRICT: not an integer
        (run_id, product_id, NOW, 649, 0, 162, None),  # unit price without basis
    ]
    for row in bad_rows:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, row)


def test_referenced_rows_cannot_be_deleted(conn: sqlite3.Connection) -> None:
    _insert_observation_chain(conn)
    conn.execute(
        "INSERT INTO observations (run_id, product_id, observed_at, shelf_price_cents,"
        " on_sale) VALUES (1, 1, ?, 649, 0)",
        (NOW,),
    )
    for statement in ["DELETE FROM products", "DELETE FROM runs", "DELETE FROM sources"]:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(statement)


def test_run_status_and_finish_time_agree(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO runs (command, started_at, status) VALUES ('collect', ?, 'ok')", (NOW,)
        )
    conn.execute(
        "INSERT INTO runs (command, started_at, finished_at, status)"
        " VALUES ('collect', ?, ?, 'ok')",
        (NOW, NOW),
    )


def test_default_timestamp_matches_format(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('a', 'A', 'A')")
    created_at = conn.execute("SELECT created_at FROM sources").fetchone()[0]
    datetime.strptime(created_at, db.TIMESTAMP_FORMAT)  # noqa: DTZ007


def test_nested_transaction_is_a_savepoint(conn: sqlite3.Connection) -> None:
    conn.execute("SAVEPOINT outer")
    with db.transaction(conn):
        conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('a', 'A', 'A')")
    with pytest.raises(sqlite3.IntegrityError), db.transaction(conn):
        conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('b', 'B', 'B')")
        conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('a', 'A', 'A')")
    assert [row[0] for row in conn.execute("SELECT key FROM sources")] == ["a"]
    conn.execute("ROLLBACK TO outer")
    conn.execute("RELEASE outer")
    assert conn.execute("SELECT count(*) FROM sources").fetchone()[0] == 0


def test_transaction_keeps_the_original_error(conn: sqlite3.Connection) -> None:
    # The block ends the transaction itself, as SQLite does on SQLITE_FULL.
    with pytest.raises(RuntimeError, match="original"), db.transaction(conn):
        conn.execute("ROLLBACK")
        raise RuntimeError("original")
    assert not conn.in_transaction
