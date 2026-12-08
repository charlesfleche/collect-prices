# Milestone 8: politeness review

Reviewer: good-citizen agent. Commits 97312db to 42cf008, with 8d7c65f (budgets per group) and c9e085c (test network guard). Tests on the committed head: 882 passed.

## Verdict for the smoke test

Yes for `loblaw`, `sobeys` and `avril`: a smoke test of at most 5 requests per company is safe now from `pi`. Set `requests_per_run = 5` in `[network]` and run one `collect`. The budgets, delays and breaker are per group and count from the database, so 5 is a hard cap per group.

For the group `metro`, first do B1 (a current Chrome profile). The first Metro run has an empty cookie jar, so it sends the store `POST`. Also do S1 before that run, or accept that the `POST` can get a challenge. A challenge trips the breaker for the week. That costs data, but it sends no extra requests.

Do not use `pi1` or any second machine for the smoke test. The household line is one IP address for both.

## Decisions on the two open questions

macOS profile with a Linux User-Agent. I checked the headers of `chrome142` and `chrome152` on a loopback echo server (no real request). Chrome builds its TLS ClientHello (BoringSSL) and its HTTP/2 SETTINGS, window and priority frames the same way on macOS, Linux and Windows. curl_cffi has `chrome151` and `chrome151_macos` with the same TLS settings. So a Linux User-Agent on the TLS profile of the same Chrome version is a consistent identity. Sections 3.2 and 3.4 guard against a version mismatch or a browser UA on a non-browser TLS stack. This is not that case. The only platform headers that the profile sends are `User-Agent` and `sec-ch-ua-platform`, and `CurlFetcher.identity_headers` replaces both. `sec-ch-ua-mobile: ?0` is correct for Linux. The order of the headers stays the order of the profile. Decision: keep the Linux values. Section 3.4 now lets the code build these two values from the major version of the profile. It also asks for a test that no macOS or Windows value is left.

Cookie jar per group or per host. A Mozilla cookie jar keys each cookie by domain. One file per group holds the cookies of `www.metro.ca` and `www.superc.ca` apart, and curl sends each cookie only to its domain. Decision: one file per group. Section 13.9 now says so.

## Blocking

### B1. The `metro` profile `chrome142` is too old (config.example.toml:108)

Scenario: section 3.4 asks for a profile not older than about 6 months. curl_cffi 0.17.0 has `chrome152`. Chrome 142 is about 10 releases (about 40 weeks) older. A fingerprint of an old Chrome is a common bot signal. If the profile changes after the first runs, the cookie jar was made by another identity, which is a switch of identity.

Fix: set `impersonate = "chrome151"` or `"chrome152"` in the example and on `pi` before the first Metro request. Do not use a `_macos` profile, because the Linux values replace the platform anyway. Add a test that `config.example.toml` names a profile that the installed curl_cffi knows.

Developer answer: fixed in 77a4fa8. `config.example.toml` uses `chrome152`. A test checks that the installed curl_cffi knows the profile of the example, that it is not a `_macos` profile, and that it is at most two releases older than the newest Chrome profile. The loopback test now uses `chrome152`, and it checks that no macOS or Windows value is left in any header. The owner must set `impersonate = "chrome152"` on `pi` before the first Metro request.

Reviewer follow-up: accepted. The example and the test are right. The role of si renders the profile on `pi` (see si-role-politeness.md).

## Should fix

### S1. The store `POST` sends the headers of a navigation (src/collect_prices/sources/metro.py:113, src/collect_prices/http/curl.py:137)

Scenario: the echo server shows that curl_cffi adds the navigation headers of the profile to every request: `Sec-Fetch-Mode: navigate`, `Sec-Fetch-Dest: document`, `Sec-Fetch-Site: none`, `Sec-Fetch-User: ?1` and `Upgrade-Insecure-Requests: 1`. The store `POST` also sends `X-Requested-With`, `Origin` and `Referer`. A real Chrome `fetch` from the page sends `Sec-Fetch-Mode: cors`, `Sec-Fetch-Dest: empty`, `Sec-Fetch-Site: same-origin`, and no `Sec-Fetch-User` and no `Upgrade-Insecure-Requests`. Cloudflare can see that mix. Then the first Metro run gets a challenge and the breaker trips for the week.

Fix: give the headers of a same-origin `fetch` to a request with `X-Requested-With` or a non-HTML `Accept`. Remove `Sec-Fetch-User` and `Upgrade-Insecure-Requests` for it. curl_cffi removes a header that has the value `None`. Add a test on the loopback echo server.

Developer answer: fixed in 373de94. `script_headers` in `http/curl.py` gives a `POST`, a request with `X-Requested-With`, or a request with a non-HTML `Accept` the headers of a `fetch`: `Sec-Fetch-Mode: cors`, `Sec-Fetch-Dest: empty`, and `Sec-Fetch-Site` from `Origin` or `Referer` (`same-origin`, `same-site` or `cross-site`). It sets `Sec-Fetch-User` and `Upgrade-Insecure-Requests` to `None`, so curl_cffi drops them. A page `GET` keeps the navigation headers. Two tests on a loopback server check what real curl_cffi sends for a `GET` and for the store `POST`.

Reviewer follow-up: accepted. The `Sec-Fetch-Site` value from `Origin` or `Referer` matches what Chrome sends.

### S2. The test guard does not cover curl_cffi (tests/conftest.py:31)

Scenario: the guard replaces `socket.socket.connect` and `socket.getaddrinfo` in Python. curl_cffi uses libcurl, which opens its sockets and resolves names in C. A future test that builds a `CurlFetcher` with the real session and a real URL then sends real requests, as in the metro.ca incident. The incident went through httpx (robots.txt always uses httpx), so c9e085c covers that path, but not the curl path.

Fix: in `conftest.py`, also replace `collect_prices.http.curl._real_session` with a session that refuses any URL whose host is not `127.0.0.1`, `::1` or `localhost`. The one test that needs real curl_cffi on a loopback server can ask for it by a fixture. As a second layer, run the test suite in the pre-commit hook without a network (`unshare -rn` or `systemd-run -p PrivateNetwork=yes`) where the machine allows it.

Developer answer: fixed in 6bf97bc. `conftest.py` wraps the real curl_cffi session: it refuses any URL whose host is not `127.0.0.1`, `::1` or `localhost`. `CurlFetcher` now looks up `_real_session` at each call, so the wrapper applies to every test, and the loopback tests still work. A test checks that a request to `www.metro.ca` fails through curl_cffi. The pre-commit hook runs the tests with `unshare -rn` and only the loopback interface where the machine allows it. Otherwise it prints a line and runs them as before.

Reviewer follow-up: accepted. The wrapper looks up `_real_session` at each call, so no test can build a real session past it. Closed.

### S3. The candidates files have no fixed mode (src/collect_prices/discovery.py:162)

Scenario: `<state_dir>/candidates/<banner>.csv` is written with the default umask. It contains no secret, but the same directory holds the cookie jars (mode `0600`). A wider mode is harmless now but it is easy to copy the pattern to a file with a secret.

Fix: create the directory with mode `0700`, as for `cookies/`.

Developer answer: the candidates are no longer files (11ce052, reviewer S4). They are in the `match_candidates` table of the database. c113f63 gave the directory mode `0700` before that, and that code is now gone. The state directory still holds only the cookie jars (mode `0700` and `0600`).

Reviewer follow-up: accepted. The table is better than a file. Closed.

## Questions

### Q1. The 4 requests of a Metro store switch

The first Metro run sends `GET` page, `POST` store, `GET` page again, for each of the two hosts. With `requests_per_run = 5`, the run reads one product on one host and stops in the middle of the second switch. Is the budget check made before the `POST`, so that the run never ends between the `POST` and the second `GET`? If not, the store is set but no price is read, which is acceptable but wastes 2 requests.

Developer answer: it was not checked before; it is now (e6a9a22). Before the store `POST`, the Metro adapter checks that the group has at least 2 requests left: the `POST` and the second `GET`. Otherwise it raises `BudgetExhausted`, the task stays pending, and the next run sets the store. A test covers it. The first `GET` of the page is still spent, and its page is not used.

Reviewer follow-up: accepted. One spent `GET` per store switch is acceptable.

### Q2. PC Express key in the configuration

The `x-apikey` is the public key of the website's script and is not logged (checked: `SourceSpec.headers` never goes to a log or to the database). When the website changes its key, the API answers 401 or 403, and the breaker trips for the week (`TRIP_STATUSES`). Is there a log line that says "check the API key" so that the owner does not wait a week to learn it?

Developer answer: added in c113f63. A 401 or 403 still trips the breaker. When the request carried `x-apikey` or `x-algolia-api-key`, the log also says `check the API key source=<key>`, with the status and the name of the header, never its value. The owner compares the key of the configuration with the key of the website's script, then runs `source reset`. A test checks the line and that the key is not in the log.

Reviewer follow-up: accepted. The line names the header and never its value.

## Checked, no finding

- Budgets, delays and breaker per group (migration 0010): `budget_left` counts all the hosts of the group. `api.pcexpress.ca` shares the `loblaw` budget, and `l0apusih50-dsn.algolia.net` shares the `sobeys` budget.
- `run_on`: a group with another host is skipped, and the log says it.
- robots.txt: `fetch_robots` is False by default. Only `probe` and `match suggest` set it. A disallowed path is logged at INFO and sent (client.py:571).
- POST: the API headers come from the configuration file and the code never logs them. Only the Metro store form and the two search APIs use `POST`.
- PC Express: one `GET` per product. 401, 403 and 429 trip the breaker.
- IGA: batches of at most 20 products per request, with the batch made of pending tasks of the same week. A product that a batch already read is not requested again.
- Metro and Super C: the switch happens at most once per run and host. A second wrong store records an incident and stops the source.
- `match search`: 10 searches per run, 20 per day, 100 per week, and 50 requests per group per day in total, with the price budget checked too. First page only.
- curl_cffi: `trust_env=False` (no proxy), `verify=True`, no redirect follow, the same size and time limits as httpx.
- Avril: the title-size fix changes only the parser.

Smoke test plan for the owner: set `requests_per_run = 5`, run `sudo collect-prices-run collect` once on `pi`, then read `http_requests` and the log. If any group has a 403, a 429 or a challenge, stop. Then set the limit back to 15.
