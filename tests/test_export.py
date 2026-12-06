"""export csv, xlsx and gsheet, with a fake Google client (no Google call)."""

import csv
import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from test_dataset import NOW, STATCAN_CSV, VISITS

from collect_prices import dataset, db, export, manual, statcan
from collect_prices.basket import load_basket
from collect_prices.cli import EXIT_OK, main
from collect_prices.config import (
    DEFAULT_BASKET_CSV,
    Config,
    ConfigError,
    GsheetConfig,
    SourceConfig,
    parse_config,
)
from collect_prices.errors import UsageError
from collect_prices.http.google_sheets import GoogleSheetsApi, SheetsError, tab_range

CONFIG = """\
[paths]
state_dir = "state"

[sources.adonis]
enabled = true
adapter = "manual"
banner = "Adonis"

[sources.fruiterie]
enabled = true
adapter = "manual"
banner = "Fruiterie"
"""


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(CONFIG, encoding="utf-8")
    config = Config(
        tmp_path / "state",
        tmp_path / "state" / "collect-prices.sqlite",
        DEFAULT_BASKET_CSV,
        sources={
            "adonis": SourceConfig("adonis", True, adapter="manual", banner="Adonis"),
            "fruiterie": SourceConfig("fruiterie", True, adapter="manual", banner="Fruiterie"),
        },
    )
    conn = db.open_database(config.database)
    load_basket(conn, DEFAULT_BASKET_CSV)
    statcan.import_table(conn, STATCAN_CSV, NOW)
    conn.close()
    visits = tmp_path / "visits.csv"
    visits.write_text(VISITS, encoding="utf-8")
    manual.import_file(config, visits, NOW)
    return path


@pytest.fixture
def tables(config_file: Path) -> list[dataset.Table]:
    conn = db.open_database(config_file.parent / "state" / "collect-prices.sqlite")
    return dataset.all_tables(conn)


NAMES = ["latest_prices", "observations", "basket_weekly", "benchmark", "benchmark_comparison"]


def test_csv(tables: list[dataset.Table], tmp_path: Path) -> None:
    paths = export.export_csv(tables, tmp_path / "out")
    assert [p.name for p in paths] == [f"{name}.csv" for name in NAMES]
    raw = (tmp_path / "out" / "latest_prices.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbfsource,banner,store,")
    with (tmp_path / "out" / "latest_prices.csv").open(encoding="utf-8-sig") as file:
        rows = list(csv.DictReader(file))
    milk = next(r for r in rows if r["source"] == "adonis" and r["item_id"] == "milk_2pct")
    assert (milk["shelf_price"], milk["on_sale"], milk["regular_price"]) == ("6.79", "false", "")
    assert milk["item"] == "Lait 2 % M.G."
    assert not list((tmp_path / "out").glob(".*.tmp"))


def test_xlsx(tables: list[dataset.Table], tmp_path: Path) -> None:
    path = tmp_path / "prices.xlsx"
    export.export_xlsx(tables, path)
    workbook = openpyxl.load_workbook(path)
    assert workbook.sheetnames == NAMES
    sheet = workbook["basket_weekly"]
    assert [c.value for c in sheet[1]][:3] == ["week", "source", "store"]
    assert sheet.freeze_panes == "A2"
    cost = sheet.cell(row=2, column=7)
    assert (cost.value, cost.number_format) == (8.69, "0.00")
    assert workbook["observations"].max_row == 7  # header and 6 readings


class FakeSheets:
    def __init__(self, titles: list[str]) -> None:
        self.tabs: dict[str, list[list[Any]]] = {t: [["old"]] for t in titles}
        self.calls: list[str] = []

    def titles(self) -> list[str]:
        self.calls.append("titles")
        return list(self.tabs)

    def add_tabs(self, titles: Sequence[str]) -> None:
        self.calls.append(f"add {','.join(titles)}")
        self.tabs.update({t: [] for t in titles})

    def replace_values(self, tabs: Mapping[str, list[list[Any]]]) -> None:
        self.calls.append("replace")
        json.dumps(tabs)  # what the API receives must be JSON
        self.tabs.update(tabs)


def test_gsheet_replaces_its_tabs_only(tables: list[dataset.Table]) -> None:
    sheets = FakeSheets(["Notes", "latest_prices"])
    export.export_gsheet(tables, sheets)
    assert sheets.calls == [
        "titles", "add observations,basket_weekly,benchmark,benchmark_comparison", "replace"
    ]  # fmt: skip
    assert sheets.tabs["Notes"] == [["old"]]
    header, *rows = sheets.tabs["latest_prices"]
    assert header[:2] == ["source", "banner"]
    milk = next(r for r in rows if r[0] == "adonis" and r[3] == "milk_2pct")
    assert milk[9] == 6.79
    assert "" in milk  # None becomes an empty cell


def test_credentials_path(tmp_path: Path) -> None:
    key = tmp_path / "key.json"
    assert export.credentials_path(GsheetConfig("x" * 44, key), {}) == key
    from_systemd = export.credentials_path(
        GsheetConfig("x" * 44), {"CREDENTIALS_DIRECTORY": "/run/c"}
    )
    assert from_systemd == Path("/run/c/google-service-account.json")
    with pytest.raises(UsageError, match="LoadCredential"):
        export.credentials_path(GsheetConfig("x" * 44), {})


def test_gsheet_config(tmp_path: Path) -> None:
    data = {"gsheet": {"spreadsheet_id": "1AbC_d-" + "x" * 30, "credentials_file": "k.json"}}
    gsheet = parse_config(data, base_dir=tmp_path, environ={}).gsheet
    assert gsheet == GsheetConfig("1AbC_d-" + "x" * 30, tmp_path / "k.json")
    with pytest.raises(ConfigError, match="not a Google Sheet id"):
        parse_config({"gsheet": {"spreadsheet_id": "https://docs.google.com/x"}},
                     base_dir=tmp_path, environ={})  # fmt: skip
    with pytest.raises(UsageError, match="spreadsheet_id"):
        export.google_api(parse_config({}, base_dir=tmp_path, environ={}))


class FakeResponse:
    def __init__(self, status: int, data: Any) -> None:
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self) -> Any:
        return self._data


class FakeSession:
    def __init__(self, answers: list[FakeResponse]) -> None:
        self.answers = answers
        self.sent: list[tuple[str, str, Any]] = []

    def request(self, method: str, url: str, json: Any = None, timeout: Any = None) -> Any:
        assert timeout is not None
        self.sent.append((method, url, json))
        return self.answers.pop(0)


def api_with(session: FakeSession) -> GoogleSheetsApi:
    api = object.__new__(GoogleSheetsApi)
    api._session = session  # ty: ignore[invalid-assignment]
    api._url = "https://sheets.googleapis.com/v4/spreadsheets/ID"
    return api


def test_google_requests() -> None:
    session = FakeSession([
        FakeResponse(200, {"sheets": [{"properties": {"title": "Notes"}}]}),
        FakeResponse(200, {}), FakeResponse(200, {}), FakeResponse(200, {}),
    ])  # fmt: skip
    api = api_with(session)
    assert api.titles() == ["Notes"]
    api.add_tabs(["benchmark"])
    api.replace_values({"it's": [["a", 1.5]]})
    methods = [(method, url.rsplit("/ID", 1)[1]) for method, url, _ in session.sent]
    assert methods == [
        ("GET", "?fields=sheets.properties.title"),
        ("POST", ":batchUpdate"),
        ("POST", "/values:batchClear"),
        ("POST", "/values:batchUpdate"),
    ]
    assert session.sent[2][2] == {"ranges": ["'it''s'"]}
    assert session.sent[3][2]["data"] == [{"range": "'it''s'!A1", "values": [["a", 1.5]]}]
    assert tab_range("Prix") == "'Prix'"


def test_google_error_is_reported() -> None:
    api = api_with(FakeSession([FakeResponse(403, {"error": "PERMISSION_DENIED"})]))
    with pytest.raises(SheetsError, match="403"):
        api.titles()


def test_bad_key_file(tmp_path: Path) -> None:
    key = tmp_path / "key.json"
    key.write_text("{}", encoding="utf-8")
    with pytest.raises(SheetsError, match="cannot read the service account key"):
        GoogleSheetsApi("ID", key)


def test_cli_export(config_file: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    out = tmp_path / "csv"
    assert main(["--config", str(config_file), "export", "csv", str(out)]) == EXIT_OK
    assert sorted(p.name for p in out.iterdir()) == sorted(f"{n}.csv" for n in NAMES)
    book = tmp_path / "x" / "prices.xlsx"
    assert main(["--config", str(config_file), "export", "xlsx", str(book)]) == EXIT_OK
    assert book.exists()
    assert main(["--config", str(config_file), "export", "gsheet"]) != EXIT_OK
    assert "spreadsheet_id" in caplog.text


def test_decimal_text() -> None:
    assert export.text_value(Decimal("6.50")) == "6.50"
    assert export.text_value(True) == "true"
    assert export.text_value(None) == ""
