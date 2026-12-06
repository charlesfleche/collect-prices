"""The StatCan benchmark, from a synthetic table in the real layout (no download)."""

import io
import random
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fakes import FakeClock, FakeWeb, robots

from collect_prices import db, operations, statcan
from collect_prices.cli import EXIT_OK, main
from collect_prices.config import Config, NetworkConfig, SourceConfig

CSV = Path(__file__).parent / "fixtures" / "statcan" / "18100245.csv"
NOW = datetime(2026, 12, 7, 15, tzinfo=UTC)


def zipped(csv_bytes: bytes | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("18100245.csv", csv_bytes or CSV.read_bytes())
        archive.writestr("18100245_MetaData.csv", "metadata")
    return buffer.getvalue()


def prices(conn) -> dict[tuple[str, str, str], int]:
    rows = conn.execute(
        "SELECT statcan_product, geography, ref_month, price_cents FROM benchmark_prices"
    )
    return {(r[0], r[1], r[2]): r[3] for r in rows}


def test_import_the_csv() -> None:
    conn = db.open_database(":memory:")
    counts = statcan.import_table(conn, CSV, NOW)
    assert (counts.inserted, counts.skipped_empty) == (5, 1)
    assert prices(conn) == {
        ("Eggs, 1 dozen", "Canada", "2026-09"): 471,
        ("Eggs, 1 dozen", "Canada", "2026-10"): 478,
        ("Eggs, 1 dozen", "Quebec", "2026-09"): 401,
        ("Eggs, 1 dozen", "Quebec", "2026-10"): 406,
        ("Milk, 4 litres", "Quebec", "2026-10"): 853,  # trailing spaces gone
    }
    # The name matches the basket, so the benchmark joins the items.
    again = statcan.import_table(conn, zipped(), NOW)
    assert (again.inserted, again.unchanged) == (0, 5)


def test_a_revision_updates_the_month() -> None:
    conn = db.open_database(":memory:")
    statcan.import_table(conn, CSV, NOW)
    revised = CSV.read_bytes().replace(b'"4.06"', b'"4.09"')
    counts = statcan.import_table(conn, zipped(revised), NOW)
    assert counts.updated == 1
    assert prices(conn)[("Eggs, 1 dozen", "Quebec", "2026-10")] == 409


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ((b'"Quebec","2016A000224","Eggs', b'"Ontario","2016A000224","Eggs'), "not Quebec"),
        ((b'"Dollars","81","units","0","v1159447154"', b'"Cents","81","units","0","v1159447154"'),
         "not in dollars"),
        ((b'"2026-10","Quebec","2016A000224","Eggs', b'"Oct 2026","Quebec","2016A000224","Eggs'),
         "not YYYY-MM"),
        ((b'"5.20","4.06"', b'"5.20","4,06"'), "not a number"),
        ((b'"VECTOR"', b'"VECTEUR"'), "missing columns: VECTOR"),
    ],
)  # fmt: skip
def test_a_strange_table_is_refused(change: tuple[bytes, bytes], message: str) -> None:
    conn = db.open_database(":memory:")
    with pytest.raises(statcan.StatcanError, match=message):
        statcan.import_table(conn, zipped(CSV.read_bytes().replace(*change)), NOW)
    assert prices(conn) == {}


def test_not_a_zip_of_the_table() -> None:
    conn = db.open_database(":memory:")
    with pytest.raises(statcan.StatcanError, match="not the zip"):
        statcan.import_table(conn, b"PK\x03\x04 broken", NOW)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("other.csv", "x")
    with pytest.raises(statcan.StatcanError, match="not the zip"):
        statcan.import_table(conn, buffer.getvalue(), NOW)


def test_cli_with_a_local_file(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[paths]\nstate_dir = "state"\n')
    archive = tmp_path / "18100245-eng.zip"
    archive.write_bytes(zipped())
    assert main(["--config", str(config), "import-statcan", "--file", str(archive)]) == EXIT_OK
    conn = db.open_database(tmp_path / "state" / "collect-prices.sqlite")
    assert len(prices(conn)) == 5


# ------------------------------------------------------------------- download


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def web(clock: FakeClock) -> FakeWeb:
    return FakeWeb(
        clock,
        {
            "https://www150.statcan.gc.ca/robots.txt": robots(),
            statcan.TABLE_URL: httpx.Response(
                200,
                content=zipped(),
                headers={"content-type": "application/zip", "etag": '"t1"'},
            ),
        },
    )


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        tmp_path / "state",
        tmp_path / "state" / "db.sqlite",
        tmp_path / "b.csv",
        NetworkConfig(
            contact_url="https://prices.owner.test/",
            contact_email="me@owner.test",
            max_body_bytes=1024,  # smaller than the zip: the source limit applies
        ),
        sources={"statcan": SourceConfig("statcan", True)},
    )


def test_one_conditional_download_per_week(config: Config, web: FakeWeb, clock: FakeClock) -> None:
    env = operations.Environment(clock, random.Random(2), web.transport)
    assert operations.collect_source(config, env, "statcan", command="import-statcan") == 1
    conn = db.open_database(config.database)
    assert len(prices(conn)) == 5
    # Again in the same week, and from the timer: no request.
    operations.collect_source(config, env, "statcan", command="import-statcan")
    clock.advance(3600)
    operations.collect(config, env)
    assert web.urls().count(statcan.TABLE_URL) == 1
    # Next week: one conditional request, answered 304.
    web.routes[statcan.TABLE_URL] = httpx.Response(304)
    clock.advance(7 * 86400)
    operations.collect(config, env)
    assert web.urls().count(statcan.TABLE_URL) == 2
    assert web.requests[-1].headers["if-none-match"] == '"t1"'
    state = conn.execute("SELECT state FROM tasks ORDER BY id DESC").fetchone()[0]
    assert state == "not_modified"


def test_a_broken_download_is_unparsable_and_asks_in_full_next_time(
    config: Config, web: FakeWeb, clock: FakeClock
) -> None:
    web.routes[statcan.TABLE_URL] = httpx.Response(
        200, content=b"<html>maintenance</html>", headers={"etag": '"m"'}
    )
    env = operations.Environment(clock, random.Random(2), web.transport)
    operations.collect_source(config, env, "statcan", command="import-statcan")
    conn = db.open_database(config.database)
    assert conn.execute("SELECT unparsable_in_row FROM source_state").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM url_validators").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM runs").fetchone()[0] == "partial"
