"""``export csv``, ``export xlsx`` and ``export gsheet``: the tables of ``dataset``.

Each export holds the same tables (``dataset.all_tables``): ``latest_prices``,
``observations``, ``basket_weekly`` (the NNFB), ``basket_weekly_extended`` (the NNFB
and the extra items), ``benchmark`` and ``benchmark_comparison``. The xlsx file and
the Google Sheet get ``dataset.for_people``: a shorter ``benchmark`` (Quebec, from 12
months before the first observation). The CSV files keep the full table.

- XLSX, the format for people: one sheet per table with readable column names, real
  numbers and dates, and a ``read_me`` sheet that explains the columns (optional
  dependency ``openpyxl``, extra ``xlsx``).
- Google Sheet: the same, one tab per table; other tabs are kept (extra ``gsheet``,
  see ``http/google_sheets.py``). Dates stay ISO text there.
- CSV, the format for programs: one file per table, the column names of ``dataset``,
  UTF-8 with a BOM, ISO dates. The ``en`` dialect has commas and a decimal point;
  the ``fr`` dialect has semicolons and a decimal comma, for Excel in French (Canada).

A text cell that starts with ``=``, ``+``, ``-`` or ``@`` is never a formula: it is
an explicit string in the xlsx file and starts with ``'`` in a CSV file (review
m4-m5 S3). Each file is written to a temporary name, then renamed.
"""

import csv
import os
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from collect_prices import db
from collect_prices.config import Config, GsheetConfig
from collect_prices.dataset import Table
from collect_prices.errors import CollectPricesError, UsageError
from collect_prices.http.clock import local
from collect_prices.metrics import write_textfile

CREDENTIALS_ENV = "CREDENTIALS_DIRECTORY"
CREDENTIAL_NAME = "google-service-account.json"
CSV_DIALECTS = ("en", "fr")
FORMULA_START = ("=", "+", "-", "@")

# Readable column names for people (xlsx and Google Sheet), and what they mean.
COLUMNS: Mapping[str, tuple[str, str]] = {
    "source": ("Source", "The store key of the configuration."),
    "banner": ("Banner", "The chain of the store."),
    "store": ("Store", "The store."),
    "item_id": ("Item id", "The basket item, as in the reference basket."),
    "item": ("Item", "The French name of the basket item."),
    "category": ("Category", "The food guide category of the item."),
    "date": ("Date", "The day of the reading, Montreal time."),
    "observed_at": ("Observed at (Montreal time)", "When the price was read."),
    "week": ("ISO week", "Monday to Sunday, Montreal time."),
    "product": ("Product", "The product of the store, as the store names it."),
    "confidence": ("Match", "exact: the product is the item. approx: a close substitute."),
    "shelf_price": ("Shelf price ($)", "The price on the shelf, a sale price included."),
    "regular_price": ("Regular price ($)", "The price before the sale, if any."),
    "on_sale": ("On sale", "True if the shelf price is a sale price."),
    "multibuy": ("Multi-buy offer", "For example 2/5,00 $. Never used as the price."),
    "store_unit_price": ("Store unit price", "The unit price as the store shows it (text)."),
    "size": ("Size", "The package size."),
    "normalized_price": (
        "Price per normalization unit ($)",
        "The shelf price divided by the size, per kg, L, unit or dozen: see the next"
        " column. Filter on that column before you compare rows.",
    ),
    "normalization_unit": ("Normalization unit", "kg, L, unit or dozen."),
    "no_unit_price_reason": ("Why no unit price", "Empty when there is a unit price."),
    "url": ("Page", "The product page."),
    "not_modified": ("Copied (304)", "True if the page did not change since last week."),
    "items_priced": ("Items priced", "Basket items with a cost at the store that week."),
    "items_in_basket": ("Items in basket", "Active items of the reference basket."),
    "coverage": ("Coverage", "Items priced / items in basket."),
    "cost_of_priced_items": ("Cost of priced items ($)", "Sum of the item costs."),
    "compared": ("Compared", "True if the store prices enough of the basket to compare."),
    "stores_compared": ("Stores compared", "Stores compared that week."),
    "comparable_items": ("Comparable items", "Items priced at all the compared stores."),
    "comparable_cost": ("Comparable basket ($)", "Cost of the comparable items."),
    "statcan_product": ("StatCan product", "The product of table 18-10-0245-01."),
    "statcan_match": ("StatCan match", "exact or approx."),
    "geography": ("Geography", "Quebec or Canada."),
    "month": ("Month", "YYYY-MM."),
    "price": ("StatCan price ($)", "The monthly average price of the StatCan size."),
    "statcan_size": ("StatCan size", "The size of the StatCan price."),
    "item_cost": ("Item cost ($)", "The price of the reference quantity of the item."),
    "status": ("StatCan status", "E: use with caution. Empty: no flag."),
    "statcan_quebec": ("StatCan Quebec per unit ($)", "Empty: not published yet."),
    "statcan_status": ("StatCan status", "E: use with caution."),
    "weeks": ("Weeks", "Our weeks whose Thursday is in the month."),
    "store_average": ("Store average per unit ($)", "Mean of our weekly prices."),
    "ratio": ("Store / StatCan", "Above 1: the store is dearer than the average."),
    "basket": (
        "Basket",
        "nnfb: the Montreal Nutritious Food Basket. extra: an item added to it. The"
        " table basket_weekly compares the NNFB; basket_weekly_extended, both.",
    ),
}


class ExportError(CollectPricesError):
    """The export cannot be written."""


def human_name(column: str) -> str:
    return COLUMNS.get(column, (column.replace("_", " ").capitalize(), ""))[0]


def text_value(value: Any, dialect: str = "en") -> str:
    """A cell of a CSV file.

    >>> text_value("=HYPERLINK(1)")
    "'=HYPERLINK(1)"
    >>> text_value(Decimal("6.49"), "fr")
    '6,49'
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        text = format(value, "f")
        return text.replace(".", ",") if dialect == "fr" else text
    if isinstance(value, str) and value.startswith(FORMULA_START):
        return "'" + value
    return str(value)


def replace_atomically(path: Path, write: Callable[[Path], None]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        write(temporary)
        temporary.replace(path)
    finally:
        with suppress(FileNotFoundError):
            temporary.unlink()


def export_csv(tables: Sequence[Table], directory: Path, dialect: str = "en") -> list[Path]:
    """One ``<table>.csv`` per table in ``directory`` (created if missing)."""
    if dialect not in CSV_DIALECTS:
        raise UsageError(f"CSV dialect must be one of {', '.join(CSV_DIALECTS)}")
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for table in tables:
        path = directory / f"{table.name}.csv"

        def write(target: Path, table: Table = table) -> None:
            with target.open("w", encoding="utf-8-sig", newline="") as file:
                delimiter = ";" if dialect == "fr" else ","
                writer = csv.writer(file, delimiter=delimiter, lineterminator="\r\n")
                writer.writerow(table.columns)
                writer.writerows([text_value(v, dialect) for v in row] for row in table.rows)

        replace_atomically(path, write)
        written.append(path)
    return written


def _excel_value(column: str, value: Any) -> Any:
    """Numbers and dates as Excel values (review m4-m5 S4)."""
    if isinstance(value, Decimal):
        return float(value)
    if column == "date" and isinstance(value, str):
        return date.fromisoformat(value)
    if column == "observed_at" and isinstance(value, str):
        return local(db.parse_timestamp(value)).replace(tzinfo=None)
    return value


def read_me_rows(tables: Sequence[Table]) -> list[list[str]]:
    """The read_me sheet: the price rules, then each column of each table."""
    rows = [
        ["Table", "Column", "Meaning"],
        ["", "", "Prices are in dollars. One price per store, item and week: the lowest"
         " price per normalization unit among the products of the store (exact matches"
         " first). See docs/architecture.md, \u201cFrom observations to prices\u201d."],
    ]  # fmt: skip
    for table in tables:
        rows.extend([table.name, human_name(c), COLUMNS.get(c, ("", ""))[1]] for c in table.columns)
    return rows


def export_xlsx(tables: Sequence[Table], path: Path) -> None:
    """One sheet per table: readable names, a frozen header, filters, real values."""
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
    formats = {"date": "yyyy-mm-dd", "observed_at": "yyyy-mm-dd hh:mm"}
    sheets = [(t.name, t.columns, t.rows, True) for t in tables]
    read_me = read_me_rows(tables)
    sheets.append(("read_me", tuple(read_me[0]), [tuple(r) for r in read_me[1:]], False))
    for name, columns, rows, typed in sheets:
        sheet = workbook.create_sheet(name)
        sheet.append([human_name(c) if typed else c for c in columns])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row in rows:
            values = [_excel_value(c, v) if typed else v for c, v in zip(columns, row, strict=True)]
            sheet.append(values)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"  # never a formula (review m4-m5 S3)
        for index, column in enumerate(columns, start=1):
            values = [row[index - 1] for row in rows]
            number_format = formats.get(column) if typed else None
            if typed and any(isinstance(v, Decimal) for v in values):
                number_format = "0.00"
            if number_format:
                for (cell,) in sheet.iter_rows(min_row=2, min_col=index, max_col=index):
                    cell.number_format = number_format
            longest = max([len(human_name(column)), *(len(text_value(v)) for v in values[:500])])
            sheet.column_dimensions[get_column_letter(index)].width = min(longest + 2, 60)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
    if path.parent != Path():
        path.parent.mkdir(parents=True, exist_ok=True)
    replace_atomically(path, workbook.save)


class SheetsApi(Protocol):
    """What ``export_gsheet`` needs; ``http.google_sheets.GoogleSheetsApi`` in real use."""

    def titles(self) -> list[str]: ...

    def add_tabs(self, titles: Sequence[str]) -> None: ...

    def replace_values(self, tabs: Mapping[str, list[list[Any]]]) -> None: ...


def sheet_value(value: Any) -> Any:
    """A cell for the Sheets API (JSON): numbers stay numbers, dates stay ISO text."""
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return float(value)
    return value


def export_gsheet(tables: Sequence[Table], api: SheetsApi) -> None:
    """Replace the content of one tab per table, and the read_me tab.

    Missing tabs are added first. The values are written in one request, so a
    failure leaves the old values rather than empty tabs.
    """
    tabs = {
        table.name: [[human_name(c) for c in table.columns]]
        + [[sheet_value(v) for v in row] for row in table.rows]
        for table in tables
    }
    tabs["read_me"] = [list(row) for row in read_me_rows(tables)]
    existing = set(api.titles())
    missing = [name for name in tabs if name not in existing]
    if missing:
        api.add_tabs(missing)
    api.replace_values(tabs)


EXPORT_METRICS_FILE = "collect_prices_export.prom"


def write_metrics(config: Config, now: datetime, *, success: bool) -> None:
    """The export metrics of politeness 13.6, in their own file beside the collect
    metrics (node_exporter reads every .prom file of the directory)."""
    if config.metrics_textfile is None:
        return
    lines = [
        "# HELP collect_prices_last_export_timestamp_seconds End of the last export.",
        "# TYPE collect_prices_last_export_timestamp_seconds gauge",
        f"collect_prices_last_export_timestamp_seconds {int(now.timestamp())}",
        "# HELP collect_prices_last_export_success 1 if the last export succeeded.",
        "# TYPE collect_prices_last_export_success gauge",
        f"collect_prices_last_export_success {int(success)}",
    ]
    path = config.metrics_textfile.with_name(EXPORT_METRICS_FILE)
    write_textfile(path, "\n".join(lines) + "\n")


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
