"""The Google Sheets API, for ``export gsheet`` (milestone 5).

This is the owner's own spreadsheet, reached with the owner's service account: it
is not a site that the collector reads, so the rules of docs/politeness.md for
shops do not apply. It lives in the ``http`` package because only this package may
use the network. It needs the optional dependencies of the ``gsheet`` extra
(google-auth and requests): ``uv sync --extra gsheet``.

An export sends 3 or 4 requests: read the tab titles, add the missing tabs, clear
the tabs, write the values.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from collect_prices.errors import CollectPricesError

SCOPE = "https://www.googleapis.com/auth/spreadsheets"
API = "https://sheets.googleapis.com/v4/spreadsheets"
TIMEOUT = (10, 60)  # connect, read, in seconds


class SheetsError(CollectPricesError):
    """The Google Sheets API refused a request, or the extra is not installed."""


def tab_range(title: str) -> str:
    """The A1 range of a whole tab: 'Prix'."""
    return "'" + title.replace("'", "''") + "'"


class GoogleSheetsApi:
    """One spreadsheet, through a service account key file."""

    def __init__(self, spreadsheet_id: str, credentials_file: Path) -> None:
        try:
            # Optional dependencies: the base install stays light.
            from google.auth.transport.requests import AuthorizedSession  # noqa: PLC0415
            from google.oauth2.service_account import Credentials  # noqa: PLC0415
        except ImportError as error:
            raise SheetsError(
                "export gsheet needs the gsheet extra: uv sync --extra gsheet"
                " (or pip install 'collect-prices[gsheet]')"
            ) from error
        try:
            credentials = Credentials.from_service_account_file(
                str(credentials_file), scopes=[SCOPE]
            )
        except (OSError, ValueError) as error:
            raise SheetsError(
                f"cannot read the service account key {credentials_file}: {error}"
            ) from error
        self._session = AuthorizedSession(credentials)
        self._url = f"{API}/{quote(spreadsheet_id, safe='')}"

    def _call(self, method: str, url: str, body: Mapping[str, Any] | None = None) -> Any:
        try:
            response = self._session.request(method, url, json=body, timeout=TIMEOUT)
        except Exception as error:  # requests and google-auth errors (network, token)
            raise SheetsError(f"Google Sheets: {type(error).__name__}: {error}") from error
        if response.status_code >= 400:
            raise SheetsError(
                f"Google Sheets answered {response.status_code}: {response.text[:300]}"
            )
        return response.json()

    def titles(self) -> list[str]:
        data = self._call("GET", f"{self._url}?fields=sheets.properties.title")
        return [sheet["properties"]["title"] for sheet in data.get("sheets", [])]

    def add_tabs(self, titles: Sequence[str]) -> None:
        requests = [{"addSheet": {"properties": {"title": title}}} for title in titles]
        self._call("POST", f"{self._url}:batchUpdate", {"requests": requests})

    def replace_values(self, tabs: Mapping[str, list[list[Any]]]) -> None:
        """Clear the tabs, then write the rows from A1."""
        ranges = [tab_range(title) for title in tabs]
        self._call("POST", f"{self._url}/values:batchClear", {"ranges": ranges})
        data = [{"range": f"{tab_range(title)}!A1", "values": rows} for title, rows in tabs.items()]
        self._call(
            "POST", f"{self._url}/values:batchUpdate", {"valueInputOption": "RAW", "data": data}
        )
