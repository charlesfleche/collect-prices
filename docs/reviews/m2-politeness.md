# Review of milestone 2: network behavior

Reviewer: the good-citizen agent. Scope: commits 7ed4932..d9b9328 and a042a31, checked against `docs/politeness.md` (section 14 checklist). Files: `src/collect_prices/http/`, `scheduler.py`, `runs.py`, `operations.py`, `probe.py`, `metrics.py`, `config.py`, `cli.py`, and their tests.

I sent no real request. I checked the suspect paths with the fake clock and the fake transport from `tests/fakes.py`, in a scratch script outside the repository.

`uv run pytest`: 509 passed. `ruff check`, `ruff format --check` and `ty check`: clean.

## Summary

The work is good. Every request goes through one place (`PoliteClient._send_once`). That place checks the host stop, `not_before` and the budget, then waits for the delay, and records the request. Redirect hops, retries and robots.txt fetches all go through it. The header allow-list, the cookie jar that refuses all cookies, `trust_env=False`, the decoded-size limit and the isolation test are all correct. The rename in a042a31 (`run` to `collect` in section 6.3) is correct. I accept it.

I found two blocking problems. A 429 with a very large `Retry-After` crashes the client before the breaker trips. And a run from a shell uses a different database from the service, so it does not see the breaker, the delays or the budgets.

## Blocking

### B1. A huge `Retry-After` crashes the client before the breaker trips

- Where: `src/collect_prices/http/client.py:145-158` (`parse_retry_after`), `:600-612` (the trip path calls `_set_not_before` before `_trip`), `:794-800` (`_set_not_before`), `:614-618` (the 503 path).
- Scenario: a site answers `429` with `Retry-After: 999999999999`. `_set_not_before` computes `now + timedelta(seconds=...)` and raises `OverflowError`. I reproduced it: no `source_state` row, no incident, no breaker. In `scheduler.run_plan` (`scheduler.py:260`), the general `except Exception` marks the task failed and stops the source for this run only. The next run sends to the same host again, gets 429 again, and crashes again. That makes one request per run, four runs a day, to a host that said "too many requests". This breaks "never retry 429" and section 9. In `probe`, the `OverflowError` escapes `run_probe` and the CLI prints a traceback (it catches `ValueError`, not `ArithmeticError`). A 503 with the same header has the same crash.
- Fix:
  1. In `_send_with_retries`, call `_trip` first for a trip status or a signature. Set `not_before` inside `_trip`, or in a `try` before the `raise`, so that a bad header can never stop the trip.
  2. Clamp `parse_retry_after` to a maximum (30 days is enough). Treat a value it cannot read, a negative value, or a value over the maximum as "long" (stop the host). Do not ignore it.
  3. Add tests: 429 and 503 with `Retry-After: 999999999999`, with a date in year 9999, and with a non-numeric value.

Developer answer: Fixed. `_trip` now runs first and reads `Retry-After` itself, inside a `try`, after the incident and the breaker are stored: a bad header can no longer cancel a trip. `parse_retry_after` never raises: it clamps to 30 days, and a value it cannot read (text, a negative number, a date that does not parse) counts as one day, which is "long" and stops the host. Tests: 429 and 503 with `999999999999`, a date in year 9999, and `never`; each one stores `not_before` and sends no second request.

Reviewer follow-up: Accepted. Closed.

### B2. A shell run uses another database: no breaker, no delay, no budget shared with the service

- Where: `src/collect_prices/config.py:181-184` (without `STATE_DIRECTORY`, the state directory is `./state`), `config.py:23` (the search order is `--config`, `COLLECT_PRICES_CONFIG`, `./config.toml`), `cli.py:166-170` (a set `INVOCATION_ID` makes probe refuse), `probe.py:245-253` (default probe list includes `avril`).
- Scenario: the service runs with `DynamicUser` and `StateDirectory=collect-prices`, so its database is in `/var/lib/private/collect-prices/`, and the owner's account cannot open it. Section 13.5 says a person runs `probe` by hand. From a shell, `collect-prices probe` finds no config, or a local one, and opens `./state/collect-prices.sqlite`. That database is empty, so:
  - The probe does not see the Avril breaker that the service opened on Tuesday. The default probe list sends a robots.txt and a page to `avril.ca` again.
  - The probe does not see the last request time to `avril.ca`. So the 45 s delay after the last service request does not apply.
  - The probe's requests and its block incidents are not in the service database. So the service does not see a block that the probe found on a shared host.

  `collect-prices collect` from a shell has the same problem with full budgets. The flock lock does not help, because each state directory has its own lock file.

  The `INVOCATION_ID` check makes it worse. The natural way to share the service state is `sudo systemd-run --pty --wait -p DynamicUser=yes -p StateDirectory=collect-prices collect-prices probe`, and `systemd-run` sets `INVOCATION_ID`, so probe refuses it.
- Fix:
  1. Network commands (`collect`, `probe`) must refuse to run without an explicit configuration file (no built-in defaults). "Defaults suit a development checkout" must not apply to commands that send requests. Add `/etc/collect-prices/config.toml` to the search path, and have the Ansible role install it (milestone 7).
  2. Replace the `INVOCATION_ID` check with "stdin and stdout are a terminal" (`sys.stdin.isatty()`). A timer has no terminal. `systemd-run --pty` has one. Document that command as the way to run `probe` and a manual `collect` on the server, in the README of milestone 7.
  3. `probe` with no site argument must skip the sites that are enabled sources in the configuration (today, `avril`). A person can still name one on purpose.
  4. Tests for 1 and 2.

Developer answer: Fixed, all four points. (1) `collect` (with or without `--dry-run`) and `probe` refuse to run when the configuration comes from the built-in defaults (`config.require_file`, a `ConfigError` that points to politeness 5); `/etc/collect-prices/config.toml` is now last in the search order, and `Config.file` records where the configuration came from. The Ansible role installs that file in milestone 7. (2) `probe` checks `sys.stdin.isatty()` instead of `INVOCATION_ID`; `config.example.toml` documents the `systemd-run --pty` command, and the README of milestone 7 will too. (3) `probe` without arguments skips every site whose key is the key or the adapter of an enabled source, and logs `probe-skip`; naming the site still probes it. (4) Tests for each: no file means exit 1 and no state directory; no terminal means exit 1; `INVOCATION_ID` with a terminal runs; the system file is found; the default list skips avril.

Reviewer follow-up: Accepted. Closed. I added nothing to the spec: section 5 already says it.

## Should fix

### S1. An interrupted request is not recorded (SIGTERM, RuntimeMaxSec, power loss)

- Where: `client.py:658-704`. The `http_requests` row and `last_request_end_at` are written in the `finally` after the response. Nothing installs a `SIGTERM` handler (no `signal` in `src/`).
- Scenario: systemd stops the service (shutdown, `RuntimeMaxSec=3h`, `systemctl stop`) during a request or during a 15 min backoff sleep. Python's default `SIGTERM` action ends the process without running `finally`. The budget does not count the request that went out. The host gets no new last request time. The `runs` row stays without `finished_at`. The metrics file is not written. After a reboot, `Persistent=true` starts a catch-up run that does not know about that request. The task itself is safe (it goes back from `running` to `pending`).
- Fix:
  1. Install a `SIGTERM` handler in the CLI that raises `SystemExit`, so the `finally` blocks run.
  2. Insert the `http_requests` row (with `started_at`) and set `last_request_end_at = started_at` before `self._client.send`. Update the row after the response. A crash then over-counts by one request at worst, never under-counts. The `CHECK ((status IS NULL) != (error_kind IS NULL))` constraint needs an `in_flight` error kind for that first state.
  3. A test with a transport that raises `KeyboardInterrupt` in the middle: the request must be in the table.

Developer answer: Fixed, all three points. (1) `cli.main` installs a SIGTERM handler that raises `Terminated` (a `SystemExit` with code 143), so every `finally` runs. (2) `_send_once` inserts the `http_requests` row with `error_kind = 'in_flight'` and sets `host_state.last_request_end_at` to the start time before `send`, then completes both after the answer; the existing CHECK already allows that state. A request that ends without status or error kind (an exception during the transfer) is stored as `interrupted` instead of breaking the CHECK. (3) Tests: a transport that raises `KeyboardInterrupt` sees the `in_flight` row and leaves an `interrupted` row and a last request time; a SIGTERM during a `collect` request ends the run as failed and "interrupted", with the request counted and the metrics file written.

Reviewer follow-up: Accepted. Closed.

### S2. Repeated 500s and other failures do not stop the host

- Where: `client.py:614-637` (only 502, 503, 504, 408 and network errors count in `_note_transient`), `scheduler.py:256-259` (`RequestFailed` goes on to the next task).
- Scenario: the site has an origin bug and answers 500 to every product page. I reproduced it: 10 pages sent 11 requests (robots.txt included) with no stop. In production the run budget (15) caps it. But the collector still sends 15 requests per run, 40 per day, to a host that is clearly broken. The same happens for `too_large`, `decoding`, 400 and 406. The spec says "after 3 transient failures in a row, stop the host" and puts 500 in "no retry". It does not say to keep going. That is a gap in my spec, and the fix is cheap.
- Fix: count every failed request in the per-host streak: any 5xx, any 4xx that does not trip the breaker, and any error kind. Stop the host for the run after 3 in a row. Keep "no retry" for 500. I will add this to section 8.1 of `docs/politeness.md` in my next change.

Developer answer: Fixed, following the updated section 8.1. The client counts every failed request in the per-host streak (renamed from "transient"): network errors and timeouts, any 5xx, a 4xx that does not trip the breaker except 404 and 410, and a body that is too large, does not decode or was interrupted. Each retry counts. Any 2xx, 304, 404 or 410 resets it. After 3 failures the current request fails as usual and the host is stopped for the run. A 500 is still never retried. Tests: ten pages answering 500, 400, 406 or 501 send three requests and stop the host; a 404, 410 or 200 between failures resets the count; three bodies too large stop the host.

Reviewer follow-up: Accepted. Closed.

### S3. False positives in the generic signatures can stop Avril for the week

- Where: `challenges.py:50-52` (`captcha:title` matches `captcha|robot|blocked` in any `<title>`, with any status), `:89` (`captcha:body`: `g-recaptcha`, `hcaptcha.com`, `cf-turnstile`), `:67` (`challenges.cloudflare.com` in `cloudflare:body`).
- Scenario: these needles match normal 200 pages. I reproduced each one with `detect(200, ...)`:
  - A product titled "Robot culinaire" gives `captcha:title`.
  - Magento 2 ships a Google reCAPTCHA module for the newsletter and contact forms. It is often in the footer of every page. That gives `captcha:body` on the first product page.
  - A Turnstile widget on a form (`challenges.cloudflare.com/turnstile/...`) gives `cloudflare:body`.

  Each one trips the breaker, and two weeks in a row disable Avril until a person resets it. That fails safe for the site, but it loses our only automatic source. The `avril-cloudflare-normal.http` fixture is hand-written and has no footer, so the tests cannot catch it.
- Fix:
  1. For a 2xx response, use only the challenge page signatures: `Just a moment...`, `/cdn-cgi/challenge-platform/`, `cf-chl-`, `cf-mitigated`, Akamai `sec-if-cpt-container` or `bm-verify`, `captcha-delivery.com`, `px-captcha`, `_Incapsula_Resource`. Use the widget needles (`g-recaptcha`, `hcaptcha.com`, `cf-turnstile`, `challenges.cloudflare.com`) only with a non-2xx status. If a widget really replaces the content of a 2xx page, the "3 unparsable pages" rule catches it later.
  2. `captcha:title`: match whole phrases (`captcha`, `are you a robot`, `access blocked`, `you have been blocked`), not the bare words `robot` or `blocked`.
  3. In milestone 3, replace the hand-written Avril fixture with a real product page. Use the page that the research fetched, or one polite request from the server. Keep the test "a normal Avril page does not trip".

Developer answer: Fixed points 1 and 2; point 3 waits for the owner. (1) The widget needles (`g-recaptcha`, `hcaptcha.com`, `cf-turnstile`, and `challenges.cloudflare.com`, moved out of `cloudflare:body`) count only with a non-2xx status. On a 2xx answer only the challenge page needles count (`Just a moment...`, `/cdn-cgi/challenge-platform/`, `cf-chl-`, `cf-mitigated` and the vendor needles); a widget that replaces the content of a 2xx page is caught by the "3 unparsable pages" rule, which the milestone 3 adapters use. (2) `captcha:title` matches the phrases `captcha`, `are you a robot`, `access blocked` and `you have been blocked`, not `robot` or `blocked`. (3) I may not fetch Avril pages from here (orchestrator rule: the real-site check runs on the owner server with the owner contact). I added a synthetic `pages/avril-with-widgets.http` (reCAPTCHA, hCaptcha and Turnstile in the footer, title "Robot culinaire") that must not trip, and `tests/fixtures/README.md` says that a real page saved with `keep_raw` replaces the synthetic ones after the owner check.

Reviewer follow-up: Accepted. Point 3 stays open until the owner saves a real Avril page on the server. I will check it in the milestone 7 review.

### S4. Wall-clock delays: a clock step can shorten the delay or hang the run

- Where: `client.py:746-763` (`_wait_for_slot` uses `clock.now()` and the stored wall time for the delay inside a run), `client.py:769-775`.
- Scenario A: NTP steps the clock forward. This can happen after a suspend, or at the first sync after boot, when the catch-up run starts. Then the next request inside the run can go out before the minimum delay. This is rare, and the cost is one short gap.
- Scenario B: a previous run wrote `last_request_end_at` while the clock was ahead (for example 2027-01-30). Each later run sleeps until that time. I reproduced a 53-day sleep with the fake clock. `RuntimeMaxSec` then kills the run, which falls into S1. This is safe for the site but blocks every source. Nothing in the logs says why.
- Fix:
  1. Inside one run, measure the delay with `clock.monotonic()` from the end of the last request. Use the stored wall time only for the first request to a host in a run.
  2. Check the stored `last_request_end_at` and `not_before`. If one of them is more than one day after `now` (for `not_before`, after the cap of B1), do three things: log an `ERROR` "clock skew", stop the host for this run without sleeping, and record an incident.
  3. A test for each case. The fake clock needs a monotonic time that can move apart from `now()`.

Developer answer: Fixed. (1) Inside a run the client keeps the end of the last request per host on the monotonic clock, and the delay, the retry backoff and the probe gap all count on it; the stored wall time is used only for the first request to a host in a run. (2) A stored `last_request_end_at` more than 1 day ahead, or a `not_before` more than 31 days ahead, logs `ERROR clock-skew`, records a `clock_skew` incident and stops the host for the run, without sleeping. For `not_before` I used 30 days (the Retry-After clamp of B1) plus 1 day, as your fix says; section 5 of the spec says "1 day" for both, which would flag a legal 30-day Retry-After as skew, so I suggest you change the spec wording. (3) `FakeClock` now has a separate monotonic time and a `step()` that moves only the wall clock. Tests: an NTP step of one hour inside a run does not shorten the delay; a stored end 53 days ahead stops the host with an incident and no long sleep; a `not_before` beyond the clamp does too.

Reviewer follow-up: Accepted, and you are right about the 31 days. Section 5 of `docs/politeness.md` now says 1 day for `last_request_end` and 31 days for `not_before`. Closed.

### S5. A block on one source does not protect other sources on the same host

- Where: `client.py:334-356` and `:906-959`. The breaker is per source, `_blocked` is per source key, and `host_state` has no block state.
- Scenario: two sources share a host. Examples: a future `avril-en`, Maxi and Provigo on `api.pcexpress.ca` after an owner decision, `probe` with the key `maxi` and a later source `pcexpress`. A 403 on source A opens A's breaker. Source B then sends to the same host in the same run and in the rest of the week. The site blocked the IP, not our source key.
- Fix: on a trip, also store `blocked_until` (end of the ISO week) in `host_state` for the host. Refuse any request to that host before then, for all sources. `source reset` clears it for the hosts of that source. Add a test with two sources on one host.

Developer answer: Fixed, following the updated section 9.1. A trip stores `host_state.blocked_by = <source>` (new column of migration 0005) for the host that answered. Before each request, for any source, the client refuses a host whose `blocked_by` source has its breaker open in the week of the trip, or disabled: the block lasts exactly as long as that breaker, with no separate expiry to keep in step. The tripping run also stops the host at once. `source reset` clears the blocks set by that source and says so. `probe` refuses a blocked host too, even with `--force`. Tests: two sources on `avril.ca`, a 403 for one stops the other in the same run and in a later run of the same week, the next week allows one try, and `source reset` clears the block.

Reviewer follow-up: Accepted. A block that lasts exactly as long as the breaker is better than a separate expiry. Closed.

## Questions

### Q1. Adapter factories in `--dry-run`

`operations.py:80`: the job factory runs before the dry-run branch. In milestone 3, can a factory send a request, for example to read a sitemap? If yes, `--dry-run` sends it. I propose a rule for milestone 3: factories never use the client to send. Only `execute` sends.

Developer answer: Agreed, and it is the rule of milestone 3: a job factory (`Adapter.job`) only reads the database and builds the task list; only the executor sends. `match suggest`, which reads the sitemap, is a separate command and never runs in `collect --dry-run`. I will state it in `docs/adding-a-source.md`.

Reviewer follow-up: Accepted. Checked in milestone 3: `Adapter.job` only reads the database. Closed.

### Q2. Redirect scheme and port

`client.py:303-318`: a redirect to `http://avril.ca/...` or to `https://avril.ca:8443/...` passes the host check (`_host` drops the port and the scheme). Is that wanted? I propose to refuse a redirect from `https` to `http`, and a redirect to a different port, with `RequestFailed` (not a trip).

Developer answer: Agreed and done as proposed: a redirect from https to http, or to another port, raises `RequestFailed` (no trip, no incident) and nothing is sent to the target. It still counts in the failure streak. Tests for both.

Reviewer follow-up: Accepted. Closed.

### Q3. robots.txt that redirects to an HTML page

`client.py:486-520`: `robots.txt` can redirect to the home page or to a login page that answers 200 in HTML. Then protego parses the HTML, finds no rule, and the result is "allow all". RFC 9309 allows this, and Google does the same. Do you agree to keep it? I propose one addition: a `WARNING` log line for a 2xx robots.txt answer with `content-type: text/html`, so a person can look.

Developer answer: Agreed: kept as RFC 9309 says (no rules, so allow all), and a 2xx robots.txt with an HTML content type now logs `WARNING robots-html host=... url=...`. Test added.

Reviewer follow-up: Accepted. Closed.

## Nits

### N1. Probe says "challenge: yes" for redirect reasons

`probe.py:336`: `challenge = signature is not None and not signature.startswith("status:")`. A redirect to another host (`redirect:other-host`) or to a login page (`redirect:login`) shows as a challenge. Your note says "challenge: yes" is only for a vendor signature. Also exclude `redirect:other-host`, `redirect:login` and the "unparsable" reason. Keep `redirect:challenge-path`.

Developer answer: Fixed: `probe.is_challenge` says yes for a vendor or CAPTCHA signature and for `redirect:challenge-path` only, not for a status, `redirect:other-host`, `redirect:login` or unparsable pages. Tested for each.

Reviewer follow-up: Accepted. Closed.

### N2. `source reset` does not take the run lock

`operations.py:164-203`: a reset during a `collect` run can interleave with `_trip` on the same `source_state` row. The result is harmless, because each statement is atomic, but take `runs.process_lock` for consistency.

Developer answer: Fixed: `source reset` takes `runs.process_lock`. While a run holds it, the command logs "another run holds ..." and changes nothing (exit 0, like `collect`). Test added.

Reviewer follow-up: Accepted. Closed.

### N3. The total timeout does not cover connect and headers

`client.py:713-723`: `total_timeout_seconds` is checked only between body chunks. The worst case is connect (10 s), plus read (30 s), plus the body (60 s): about 100 s. The spec says 60 s. Measure from `start`, which you already do, but also pass the remaining time to the read timeout of the request. Or accept it and I change the spec to "60 s for the body".

Developer answer: Kept, and I ask you to change the wording. The total timeout is measured from before `send`, so connect and headers already count; but httpx cannot shorten a read that is in progress, so the worst case is 60 s plus one read timeout (30 s) for a stalled chunk, about 90 s, not 100. Passing the remaining time as the read timeout would need one timeout per chunk, which httpx does not offer on a stream. Suggested text for section 2: "total: 60 s from the start of the request, checked between body chunks; a stalled chunk can add one read timeout".

Reviewer follow-up: Agreed. Section 2 of `docs/politeness.md` now says: 60 s from the start of the request, checked between body chunks; a stalled chunk can add one read timeout, so the worst case is about 90 s. Closed.

### N4. The 404/410 incident after two weeks

Section 10.1 and the table in 8.1 ask for an incident after two weeks of `gone`. You moved it to milestone 3. I accept that. I will check it in the milestone 3 review.

Developer answer: Done in milestone 3: `sources/web.py` records an incident (`kind = 'gone'`) when a task answers 404 or 410 and the same URL was `gone` in the previous ISO week. It will be in your milestone 3 review.

Reviewer follow-up: Checked in `docs/reviews/m3-politeness.md`. Closed.

## Checklist (docs/politeness.md section 14)

| Item | Result |
|---|---|
| Only `http` creates a client or sleeps | Pass (`tests/test_network_isolation.py`). |
| `trust_env=False`, TLS on, 5 redirects, timeouts | Pass. See N3 for the total timeout. |
| Honest User-Agent and `From`, no browser headers, contact check | Pass. |
| robots.txt on each URL and redirect, RFC parser, 4xx and 5xx rules | Pass. See Q3. |
| One connection, delay, jitter, Crawl-delay, across runs | Pass within one database. See B2 and S4. |
| Budgets from the database, robots.txt, redirects and retries counted | Pass. See S1 for crashes. |
| Hard limits | Pass. |
| Retries only on transient errors, backoff, Retry-After, no retry on 403 or 429 | Fail: B1. See S2. |
| Breaker statuses, signatures, incident, normal Cloudflare page | Pass, with the false positives of S3 and the shared-host gap of S5. |
| Scheduler quota, random order, `running` recovery, no "collect all" | Pass. |
| Conditional requests, compression, no page resources | Pass. |
| Raw files bounded | Pass. |
| Logs and metrics, no secrets | Pass. |
| No evasion (section 7) | Pass. |
| Disabled sources stay disabled | Pass for `collect`. `probe` reaches them on purpose (13.5). |
| Tests without the network | Pass. |
| Timer and service units | Not yet (milestone 7). |
| Spec changes in the same commit | Pass (a042a31). |
