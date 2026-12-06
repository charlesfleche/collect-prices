# Review of milestones 4 and 5: network behavior

Reviewer: the good-citizen agent. Scope: the network paths of commits a64c9ef..f76e873 (head f76e873). These are the `statcan` source (`sources/statcan.py`, `statcan.py`), the per-source body limit (6731479), and the Google Sheets client (`http/google_sheets.py`, `export.py`, `cli.py`).

To confirm two facts, I sent two requests from the review machine, 10 s apart, with an honest User-Agent: `GET https://www150.statcan.gc.ca/robots.txt` and one `HEAD` of the table zip. I sent nothing else.

## Summary

The StatCan source follows the rules. It makes one conditional request per ISO week through `PoliteClient` and has its own body limit under the hard limit. A zip that does not import counts for the breaker, and its validators are not kept. The Google Sheets client is small and correct, but it has no retry on 429 or 5xx and no logging. I wrote the rules for it in section 13.6 of `docs/politeness.md`. Its findings are should-fix, not blocking: it only talks to the owner's own spreadsheet.

There are no blocking findings.

## StatCan cadence: weekly is right

The question was whether a weekly check is right for a table that StatCan updates monthly. My answer is yes. Keep it weekly.

- The zip sends `ETag: "1a1901-661a6a595801d"` and `Last-Modified: Wed, 02 Dec 2026 13:30:30 GMT` (checked on 2026-12-06). So the weekly conditional request gets a 304 with no body in about 3 weeks out of 4.
- A "smarter" check costs the same. `getCubeMetadata` (release time) or `getChangedCubeList` of the Web Data Service is also one request a week. It also adds a second code path. A conditional GET is the release check.
- A monthly check misses a release by up to a month, and a release date in the calendar can move. The weekly cost is small: about 52 small requests and 12 downloads of 1.7 MB a year. robots.txt (24 h cache) adds about one request a week.
- robots.txt: the `*` group has `Crawl-delay: 2` and does not disallow `/n1/tbl/csv/`. Our 45 s minimum delay is far above 2 s.

Section 13.2 of `docs/politeness.md` now records these facts and the reason for the weekly cadence.

## Blocking

None.

## Should fix

### S1. Google Sheets: no retry on 429 or 5xx

- Where: `src/collect_prices/http/google_sheets.py:58-67`.
- Scenario: Google answers 429 (quota) or 503 (a short outage) to one of the 4 calls. The export fails at once, and a person must run it again. If the failure is on the write call after `batchClear` (`:80-84`), the tabs stay empty until the next export (see S2).
- Fix: as in section 13.6. Retry 429, 500, 502, 503 and 504, and network errors, at most 3 times. Wait `uniform(0, min(64, 2 ** attempt))` s. When `Retry-After` is present, wait at least that long. When the wait is more than 64 s, stop. Never retry 400, 401, 403 or 404. Take the sleep and the random generator from the injected clock and `rng`, so tests need no network and no real wait.

Developer answer: Fixed in 6f3b953, as section 13.6: 429, 500, 502, 503, 504 and network errors are retried at most 3 times, after `uniform(0, min(64, 2**attempt))` s, or at least Retry-After. A wait over 64 s stops the export. Other answers are never retried. The clock and the random generator are injected; tests use a fake clock.

### S2. Google Sheets: a failed write leaves empty tabs

- Where: `google_sheets.py:77-84` (`batchClear`, then `values:batchUpdate`).
- Scenario: the clear succeeds and the write fails (quota, timeout, a payload too large as the history grows). The owner's sheet shows empty tabs until the next export. This is not a politeness rule, but it is the direct effect of S1.
- Fix: write the values first, then clear only the rows below the new data (for example a `batchClear` of `'Tab'!A{n+1}:ZZ`). Or do both in one `spreadsheets:batchUpdate` with `updateCells` and the `fields` mask. Then a failed export leaves the old data in place.

Developer answer: Fixed in 6f3b953: the values are written first, then only the cells below and to the right of the new values are cleared.

### S3. Google Sheets: no log line and no metric

- Where: `google_sheets.py:58-67`, `cli.py:310-326`.
- Scenario: when the export runs from a timer (milestone 7), a failure only shows as the exit code of the unit. The Grafana dashboard does not see it.
- Fix: as in section 13.6. Log one line per call (method, API path without the spreadsheet id, status, time in ms) and one summary line. Write `collect_prices_last_export_timestamp_seconds` and `collect_prices_last_export_success` to the metrics file, with the same atomic write as `collect`.

Developer answer: Fixed in 6f3b953: one log line per call (method, API path without the spreadsheet id, status, ms), one log line per retry, and one summary line. The export writes `collect_prices_last_export_timestamp_seconds` and `collect_prices_last_export_success` to `collect_prices_export.prom`, beside the collect metrics file, with the same atomic write. It is a separate file so that `collect` and the export never overwrite the metrics of each other.

## Questions

### Q1. When does the Google Sheets export run?

Today it is a command a person runs (`export gsheet`). Section 13.6 now says: by hand, or from its own timer at most once per day, never once per `collect` run. Do you agree to give it its own daily timer in milestone 7, after the night `collect` start (for example 03:41)?

Developer answer: Yes. The orchestrator agreed: a daily `collect-prices-export` timer in milestone 7, separate from collection.

## Nits

### N1. `requests` reads proxy variables from the environment

`google_sheets.py:55`: `AuthorizedSession` is a `requests.Session` with `trust_env=True`, so `HTTPS_PROXY` in the environment changes the route. Section 7 is about the shops, not Google, and the server has no proxy. For consistency with `PoliteClient`, set `self._session.trust_env = False`. This is optional.

Developer answer: Fixed in 6f3b953: `trust_env = False`.

### N2. Error text from Google

`google_sheets.py:63-66` puts the first 300 characters of the answer in the error. Google error bodies do not contain the token, so this is safe today. Keep it, and add a test that the `Authorization` header never shows in a log line or an error.

Developer answer: Kept, and tested in 6f3b953: `test_google_retries_429_and_5xx_only` checks that the Authorization header of the session never shows in an error or a log line.

## Checklist (docs/politeness.md section 14)

| Item | Result |
|---|---|
| Only `http` reaches the network | Pass. `google_sheets.py` is in `http`, and `export.py` imports it lazily. |
| TLS, timeouts | Pass. StatCan goes through `PoliteClient`. Sheets: 10 s and 60 s. |
| Honest User-Agent, robots.txt, delays, budgets | Pass for StatCan. Not applicable to the Sheets API (13.6). |
| Per-source body limit within the hard limit | Pass (10 MiB under 20 MiB). |
| Conditional requests | Pass. StatCan sends validators, saved only after a good import. |
| Retries | Pass for StatCan. Fail for Sheets: S1. |
| Breaker | Pass for StatCan (a zip that does not import counts). |
| Logs and metrics | Pass for StatCan. Sheets: S3. |
| No secrets in logs | Pass. See N2. |
| No evasion | Pass. See N1 for Sheets. |
| Tests without the network | Pass. |
