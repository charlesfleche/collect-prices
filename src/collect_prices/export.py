"""``export csv``, ``export xlsx`` and ``export gsheet``: the tables of ``dataset``.

Each export holds the same four tables (``dataset.all_tables``): ``latest_prices``,
``observations``, ``basket_weekly`` and ``benchmark``. Prices are dollars with two
decimals, dates are ISO 8601, a sale flag is true or false, and an empty cell means
no value.

- CSV: one file per table in a directory, UTF-8 with a BOM (so Excel reads the
  accents), comma separated, a point as decimal mark.
- XLSX: one sheet per table (optional dependency ``openpyxl``, extra ``xlsx``).
- Google Sheet: one tab per table, replaced at each export; other tabs are kept
  (extra ``gsheet``, see ``http/google_sheets.py``).

Each file is written to a temporary name, then renamed, so a reader never sees half
a file.
"""

import csv
import os
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from collect_prices.config import Config, GsheetConfig
from collect_prices.dataset import Table
from collect_prices.errors import CollectPricesError, UsageError

CREDENTIALS_ENV = "CREDENTIALS_DIRECTORY"
CREDENTIAL_NAME = "google-service-account.json"


class ExportError(CollectPricesError):
    """The export cannot be written."""


def text_value(value: Any) -> str:
    """A cell of a CSV file."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _replace_atomically(path: Path, write: Callable[[Path], None]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        write(temporary)
        temporary.replace(path)
    finally:
        with suppress(FileNotFoundError):
            temporary.unlink()


def export_csv(tables: Sequence[Table], directory: Path) -> list[Path]:
    """One ``<table>.csv`` per table in ``directory`` (created if missing)."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for table in tables:
        path = directory / f"{table.name}.csv"

        def write(target: Path, table: Table = table) -> None:
            with target.open("w", encoding="utf-8-sig", newline="") as file:
                writer = csv.writer(file, lineterminator="\r\n")
                writer.writerow(table.columns)
                writer.writerows([text_value(v) for v in row] for row in table.rows)

        _replace_atomically(path, write)
        written.append(path)
    return written


def export_xlsx(tables: Sequence[Table], path: Path) -> None:
    """One sheet per table: a bold, frozen header row, filters, prices as numbers."""
    try:
        # Optional dependency: the base install stays light.
        from openpyxl import Workbook  # noqa: PLC0415
        from openpyxl.styles import Font  # noqa: PLC0415
        from openpyxl.utils import get_column_letter  # noqa: PLC0415
    except ImportError as error:
        raise ExportError(
            "export xlsx needs the xlsx extra: uv sync --extra xlsx"
            " (or pip install 'collect-prices[xlsx]')"
        ) from error
    workbook = Workbook()
    workbook.remove(workbook.active)
    for table in tables:
        sheet = workbook.create_sheet(table.name)
        sheet.append(list(table.columns))
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row in table.rows:
            sheet.append([float(v) if isinstance(v, Decimal) else v for v in row])
        for index, name in enumerate(table.columns, start=1):
            values = [row[index - 1] for row in table.rows]
            if any(isinstance(v, Decimal) for v in values):
                for (cell,) in sheet.iter_rows(min_row=2, min_col=index, max_col=index):
                    cell.number_format = "0.00"
            width = max([len(name), *(len(text_value(v)) for v in values[:500])])
            sheet.column_dimensions[get_column_letter(index)].width = min(width + 2, 60)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
    if path.parent != Path():
        path.parent.mkdir(parents=True, exist_ok=True)
    _replace_atomically(path, workbook.save)


class SheetsApi(Protocol):
    """What ``export_gsheet`` needs; ``http.google_sheets.GoogleSheetsApi`` in real use."""

    def titles(self) -> list[str]: ...

    def add_tabs(self, titles: Sequence[str]) -> None: ...

    def replace_values(self, tabs: Mapping[str, list[list[Any]]]) -> None: ...


def sheet_value(value: Any) -> Any:
    """A cell for the Sheets API (JSON): numbers stay numbers."""
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return float(value)
    return value


def export_gsheet(tables: Sequence[Table], api: SheetsApi) -> None:
    """Replace the content of one tab per table; add the tabs that are missing."""
    existing = set(api.titles())
    missing = [table.name for table in tables if table.name not in existing]
    if missing:
        api.add_tabs(missing)
    api.replace_values({
        table.name: [list(table.columns)]
        + [[sheet_value(v) for v in row] for row in table.rows]
        for table in tables
    })  # fmt: skip


def credentials_path(gsheet: GsheetConfig, environ: Mapping[str, str] | None = None) -> Path:
    """The configured key file, else the one of the systemd credentials directory."""
    environ = os.environ if environ is None else environ
    if gsheet.credentials_file is not None:
        return gsheet.credentials_file
    if directory := environ.get(CREDENTIALS_ENV):
        return Path(directory) / CREDENTIAL_NAME
    raise UsageError(
        "no Google service account key: set gsheet.credentials_file, or give the"
        f" credential {CREDENTIAL_NAME} to the service (LoadCredential=)"
    )


def google_api(config: Config) -> SheetsApi:
    if config.gsheet.spreadsheet_id is None:
        raise UsageError("export gsheet needs gsheet.spreadsheet_id in the configuration")
    from collect_prices.http.google_sheets import GoogleSheetsApi  # noqa: PLC0415

    return GoogleSheetsApi(config.gsheet.spreadsheet_id, credentials_path(config.gsheet))
