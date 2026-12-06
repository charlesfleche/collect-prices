"""The Google Sheets API, for ``export gsheet`` (milestone 5).

This is the owner's own spreadsheet, reached with the owner's service account: it
is not a site that the collector reads, so the rules of docs/politeness.md for
shops do not apply. It lives in the ``http`` package because only this package may
use the network. It needs the optional dependencies of the ``gsheet`` extra
(google-auth and requests): ``uv sync --extra gsheet``.

An export sends 3 or 4 requests: read the tab titles, add the missing tabs, write
the values, clear what is left of the old values. Retries, logs and secrets follow
section 13.6 of docs/politeness.md.
"""

import logging
import random
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from collect_prices.errors import CollectPricesError
from collect_prices.http.clock import Clock, SystemClock

log = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/spreadsheets"
API = "https://sheets.googleapis.com/v4/spreadsheets"
TIMEOUT = (10, 60)  # connect, read, in seconds


class SheetsError(CollectPricesError):
    """The Google Sheets API refused a request, or the extra is not installed."""


def tab_range(title: str) -> str:
    """The A1 range of a whole tab: 'Prix'."""
    return "'" + title.replace("'", "''") + "'"


# Section 13.6 of docs/politeness.md: retry these only, at most 3 times, with jitter.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRIES = 3
MAX_WAIT = 64.0


def column_name(number: int) -> str:
    """The letters of a column: 1 is A, 27 is AA.

    >>> column_name(28)
    'AB'
    """
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


class GoogleSheetsApi:
    """One spreadsheet, through a service account key file."""

    def __init__(
        self,
        spreadsheet_id: str,
        credentials_file: Path,
        *,
        clock: Clock | None = None,
        rng: random.Random | None = None,
    ) -> None:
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
        session = AuthorizedSession(credentials)
        session.trust_env = False  # no proxy from the environment (politeness review N1)
        self._setup(session, spreadsheet_id, clock or SystemClock(), rng or random.Random())

    def _setup(self, session: Any, spreadsheet_id: str, clock: Clock, rng: random.Random) -> None:
        self._session = session
        self._url = f"{API}/{quote(spreadsheet_id, safe='')}"
        self._clock = clock
        self._rng = rng
        self.calls = 0

    @classmethod
    def with_session(
        cls, session: Any, spreadsheet_id: str, clock: Clock, rng: random.Random
    ) -> "GoogleSheetsApi":
        """A client on a given session: for tests, with a fake session and clock."""
        api = object.__new__(cls)
        api._setup(session, spreadsheet_id, clock, rng)
        return api

    def _call(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        """One API call, with the retries of politeness 13.6 and one log line per try.

        The log and the errors show the API path without the spreadsheet id, and
        never a header: the token stays out of them.
        """
        for attempt in range(MAX_RETRIES + 1):
            start = self._clock.monotonic()
            self.calls += 1
            status: int | None = None
            retry_after: float | None = None
            try:
                response = self._session.request(
                    method, self._url + path, json=body, timeout=TIMEOUT
                )
            except Exception as error:  # requests and google-auth errors (network, token)
                problem = f"{type(error).__name__}"
            else:
                status = response.status_code
                problem = f"status {status}"
                retry_after = _seconds(response.headers.get("retry-after"))
            elapsed = round((self._clock.monotonic() - start) * 1000)
            log.info("gsheet %s %s status=%s ms=%d", method, path.split("?", 1)[0] or "/",
                     status, elapsed)  # fmt: skip
            if status is not None and status < 400:
                return response.json()
            if status is not None and status not in RETRY_STATUSES:
                raise SheetsError(f"Google Sheets answered {status} to {method} {path}:"
                                  f" {response.text[:300]}")  # fmt: skip
            wait = self._rng.uniform(0, min(MAX_WAIT, 2.0**attempt))
            if retry_after is not None:
                wait = max(wait, retry_after)
            if attempt == MAX_RETRIES or wait > MAX_WAIT:
                raise SheetsError(f"Google Sheets: {problem} to {method} {path}, gave up")
            log.warning("gsheet retry %s %s after %s in %.1f s", method, path, problem, wait)
            self._clock.sleep(wait)
        raise AssertionError("unreachable")

    def titles(self) -> list[str]:
        data = self._call("GET", "?fields=sheets.properties.title")
        return [sheet["properties"]["title"] for sheet in data.get("sheets", [])]

    def add_tabs(self, titles: Sequence[str]) -> None:
        requests = [{"addSheet": {"properties": {"title": title}}} for title in titles]
        self._call("POST", ":batchUpdate", {"requests": requests})

    def replace_values(self, tabs: Mapping[str, list[list[Any]]]) -> None:
        """Write the rows from A1, then clear what is left below and to the right.

        A failed write leaves the old data, not empty tabs (review m4-m5 S5).
        """
        data = [{"range": f"{tab_range(title)}!A1", "values": rows} for title, rows in tabs.items()]
        self._call("POST", "/values:batchUpdate", {"valueInputOption": "RAW", "data": data})
        ranges = []
        for title, rows in tabs.items():
            width = max((len(row) for row in rows), default=0)
            ranges.append(f"{tab_range(title)}!A{len(rows) + 1}:ZZ")
            ranges.append(f"{tab_range(title)}!{column_name(width + 1)}1:ZZ{max(len(rows), 1)}")
        self._call("POST", "/values:batchClear", {"ranges": ranges})


def _seconds(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None
