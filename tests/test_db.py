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
        " on_sale, unit_price, unit_price_basis, size_amount, size_unit, size_pieces,"
        " multibuy_count, multibuy_total_cents) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    later = "2026-12-06T14:00:00Z"
    conn.execute(insert, (run_id, product_id, NOW, 649, 0, "1.6225", "L", "4000", "ml", 1, 2, 1100))
    # Another reading of the same product in the same run, at another time (review Q1).
    conn.execute(insert, (run_id, product_id, later, 599, 1, "0.006", "g", None, None, None,
                          None, None))  # fmt: skip
    with pytest.raises(sqlite3.IntegrityError):  # same product, same time
        conn.execute(insert, (run_id, product_id, NOW, 1, 0, *[None] * 7))
    # A valid row at a free time; each bad row breaks exactly one rule of it.
    ok = (run_id, product_id, "2026-12-06T15:00:00Z", 649, 0, *[None] * 7)
    bad_rows = [
        (run_id, 99, *ok[2:]),  # unknown product
        (run_id, product_id, "2026-12-06 15:00:00", *ok[3:]),  # timestamp format
        (*ok[:3], -1, *ok[4:]),  # negative price
        (*ok[:3], "6.49", *ok[4:]),  # STRICT: not an integer
        (*ok[:5], "1.62", None, *ok[7:]),  # unit price without basis
        (*ok[:7], "500", "g", None, None, None),  # size without pieces
        (*ok[:10], 1, 300),  # multi-buy of one item
        (*ok[:10], 2, None),  # multi-buy without total
    ]
    for text in ["1.6200", "01.5", "1.", "1,62", "1E+3", "-1", "1.2.3"]:
        bad_rows.append((*ok[:5], text, "L", *ok[7:]))  # not a normalized decimal (N2)
        bad_rows.append((*ok[:7], text, "g", 1, None, None))
    for row in bad_rows:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, row)
    conn.execute(insert, ok)


def test_migration_3_keeps_observations(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "old.sqlite")
    db.migrate(conn, db.load_migrations()[:2])
    _insert_observation_chain(conn)
    conn.execute("UPDATE products SET size_text = '4 L', size_amount = '4000', size_unit = 'ml',"
                 " size_pieces = 1")  # fmt: skip
    conn.execute(
        "INSERT INTO observations (run_id, product_id, observed_at, shelf_price_cents,"
        " on_sale, unit_price_cents, unit_price_basis) VALUES (1, 1, ?, 649, 0, 160, 'L')",
        (NOW,),
    )
    db.migrate(conn)
    row = conn.execute("SELECT * FROM observations").fetchone()
    assert (row["unit_price"], row["unit_price_basis"]) == ("1.6", "L")
    assert (row["size_text"], row["size_amount"], row["not_modified"]) == ("4 L", "4000", 0)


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


def test_nested_transaction_fails_loudly(conn: sqlite3.Connection) -> None:
    """Review of milestone 2, S2: an inner commit must not hide in an outer rollback."""
    with db.transaction(conn), pytest.raises(RuntimeError, match="inside an open"):  # noqa: SIM117
        with db.transaction(conn):
            pass


def test_rolled_back_changes_nothing(conn: sqlite3.Connection) -> None:
    with db.rolled_back(conn):
        conn.execute("INSERT INTO sources (key, banner, store_name) VALUES ('a', 'A', 'A')")
        assert conn.execute("SELECT count(*) FROM sources").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM sources").fetchone()[0] == 0
    assert not conn.in_transaction


def test_transaction_keeps_the_original_error(conn: sqlite3.Connection) -> None:
    # The block ends the transaction itself, as SQLite does on SQLITE_FULL.
    with pytest.raises(RuntimeError, match="original"), db.transaction(conn):
        conn.execute("ROLLBACK")
        raise RuntimeError("original")
    assert not conn.in_transaction


def _fill(conn: sqlite3.Connection, version: int, *, old_sizes: bool = True) -> None:
    """Rows that a database at ``version`` can hold, in the forms of that time."""
    _insert_observation_chain(conn)
    # Milestone 1 wrote str(Decimal): "4000.00", not "4000" (review of milestone 2, S1).
    amount = "4000.00" if old_sizes else "4000"
    conn.execute(
        "UPDATE products SET size_text = '4 L', size_amount = ?, size_unit = 'ml', size_pieces = 1",
        (amount,),
    )
    if old_sizes:
        conn.execute(
            "INSERT INTO products (id, source_id, source_product_id, name, size_text,"
            " size_amount, size_unit, size_pieces, first_seen_at, last_seen_at)"
            " VALUES (2, 1, 'p2', 'Odd', '1e3 g', '1E+3', 'g', 1, ?, ?)",
            (NOW, NOW),
        )
    conn.execute(
        "INSERT INTO basket_items (item_id, official_name, name_en, name_fr, category,"
        " reference_quantity, reference_unit, normalization_unit, size_basis, statcan_match,"
        " created_at, updated_at) VALUES ('milk', 'Milk', 'Milk', 'Lait', 'dairy', '4', 'L',"
        " 'L', 'proposed', 'none', ?, ?)",
        (NOW, NOW),
    )
    conn.execute(
        "INSERT INTO item_matches (item_id, product_id, confidence, accepted_by, accepted_at)"
        " VALUES ('milk', 1, 'exact', 'me', ?)",
        (NOW,),
    )
    if version == 1:
        conn.execute(
            "INSERT INTO observations (run_id, product_id, observed_at, shelf_price_cents,"
            " on_sale) VALUES (1, 1, ?, 649, 0)",
            (NOW,),
        )
    if version >= 2:
        conn.execute(
            "INSERT INTO tasks (source, iso_week, product_id, url, updated_at)"
            " VALUES ('s', '2026-W49', 1, 'https://s.test/1', ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO host_state (host, last_request_end_at) VALUES ('s.test', ?)", (NOW,)
        )
        conn.execute(
            "INSERT INTO source_state (source, breaker, opened_at, opened_week)"
            " VALUES ('s', 'open', ?, '2026-W49')",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO url_validators (url, etag, updated_at)"
            " VALUES ('https://s.test/1', 'x', ?)",
            (NOW,),
        )


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_upgrade_from_each_committed_version(tmp_path: Path, version: int) -> None:
    conn = db.connect(tmp_path / "old.sqlite")
    db.migrate(conn, db.load_migrations()[:version])
    _fill(conn, version)
    db.migrate(conn)
    assert db.schema_version(conn) == len(db.load_migrations())
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    sizes = conn.execute("SELECT id, size_text, size_amount, size_unit FROM products ORDER BY id")
    assert [tuple(row) for row in sizes] == [
        (1, "4 L", "4000", "ml"),
        (2, "1e3 g", None, None),  # cannot be normalized: the text stays, the parse goes
    ]
    assert conn.execute("SELECT count(*) FROM item_matches").fetchone()[0] == 1
    if version == 1:
        row = conn.execute("SELECT size_amount FROM observations").fetchone()
        assert row["size_amount"] == "4000"
    if version >= 2:
        assert conn.execute("SELECT product_id FROM tasks").fetchone()[0] == 1
        assert conn.execute("SELECT blocked_by FROM host_state").fetchone()[0] is None
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM products WHERE id = 1")  # still referenced


def test_upgrade_from_version_5_keeps_the_matches_active(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "old.sqlite")
    db.migrate(conn, db.load_migrations()[:5])
    _fill(conn, 5, old_sizes=False)
    db.migrate(conn)
    row = conn.execute("SELECT active_from, removed_at FROM item_matches").fetchone()
    assert tuple(row) == (None, None)  # active, since the start


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("host_state", "last_request_end_at"),
        ("host_state", "not_before"),
        ("tasks", "updated_at"),
        ("url_validators", "updated_at"),
        ("source_state", "opened_at"),
    ],
)
def test_network_timestamps_are_checked(conn: sqlite3.Connection, table: str, column: str) -> None:
    """Review of milestone 2, N3."""
    _fill(conn, 4, old_sizes=False)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(f"UPDATE {table} SET {column} = '2026-12-06 13:00:00'")


def test_product_size_amount_is_normalized(conn: sqlite3.Connection) -> None:
    _insert_observation_chain(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "UPDATE products SET size_amount = '4000.00', size_unit = 'ml', size_pieces = 1"
        )


def test_a_migration_applied_meanwhile_is_skipped(tmp_path: Path) -> None:
    """Two processes that read the same version apply each migration once (m7 S1)."""
    path = tmp_path / "db.sqlite"
    first, second = db.connect(path), db.connect(path)
    migrations = db.load_migrations()
    db.migrate(first, migrations)
    # The second process read version 0 before the first one migrated.
    assert not db._apply(second, migrations[0])
    assert db.schema_version(second) == migrations[-1].version
    first.close()
    second.close()
