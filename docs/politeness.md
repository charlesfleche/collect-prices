# Politeness specification

Owner of this file: the good-citizen agent. The developer implements it in the `http` and `scheduler` modules. The good-citizen agent uses the checklist in section 14 to review each commit that touches the network.

The words "must" and "must not" mark a rule. A rule is not optional. If a rule blocks a feature, the developer asks the good-citizen agent. The developer does not work around the rule.

## 1. Goals

1. The server's IP address never gets banned by a store website.
2. The collector obeys each site's robots.txt and the owner's decisions about each site's terms.
3. The collector sends the smallest number of requests that gives one price per product per week.
4. A person can see, after the fact, what the collector sent, what it got back, and why it stopped.

Why: the server is the owner's only server, with one static IP address. A ban hurts the owner's other uses of that address, and a ban is hard to undo. A slow collector costs nothing. The brief allows the work to take the whole week.

## 2. Default values

All values come from the `[network]` section of the configuration. The code has the defaults below. The code also has hard limits. The code must refuse a configuration value outside a hard limit, and stop with a clear error. The hard limits protect the owner from a typing mistake.

| Setting | Default | Hard limit | Reason |
|---|---|---|---|
| Connections per host at the same time | 1 | 1 | One visitor at a time looks like one person. It never adds load in parallel. |
| Connections in total at the same time | 1 | 1 | The collector is sequential. This makes the delays easy to reason about and to test. |
| Minimum delay between two requests to one host | 45 s | at least 10 s | Research recommends 30 s to 60 s. Avril asks 10 s to 30 s of its named bots. |
| Random jitter added to the delay | uniform 0 s to 30 s | at least 0 s | A fixed interval looks like a machine and can match a rate-limit window by chance. |
| Requests per host per run | 15 | at most 60 | About 6 products are due per run (section 6). 15 leaves room to catch up. |
| Requests per host per day | 40 | at most 200 | Catches up after one missed day, but never turns into a burst. |
| Requests per host per ISO week | 250 | at most 1000 | Avril needs about 150 a week. A higher count means a bug. |
| Connect timeout | 10 s | at most 30 s | A host that does not accept a connection in 10 s is in trouble. Do not add load. |
| Read timeout | 30 s | at most 60 s | Product pages are small. |
| Total time for one request | 60 s, measured from the start of the request and checked between body chunks. A stalled chunk can add one read timeout, so the worst case is about 90 s. | at most 120 s | Protects the run from a slow drip of bytes. |
| Maximum response body | 5 MiB. A source can set its own limit for its requests, within the hard limit (StatCan: 10 MiB). | at most 20 MiB | A product page is under 1 MiB. The StatCan zip is about 1.7 MB. |
| Redirects followed | 5 | at most 5 | RFC 9309 and common practice. |
| Retries after a transient error | 2 | at most 3 | Section 8. |
| robots.txt cache life | 24 h | at most 24 h | RFC 9309 section 2.4. |
| Raw response retention | 30 days, 200 MiB in total | at most 90 days, 1 GiB | Enough to debug a bad week. Bounded so the disk never fills. |
| Timer starts per day | 4 | at most 8 | Section 6. |

Every HTTP request counts against the budgets: robots.txt fetches, each redirect hop, each retry, and each 304 answer.

The delay starts at the end of the previous response from that host. It ends at the start of the next request. The delay also applies across runs. At the start of a run, the `http` module reads the time of the last request to each host from the database. Then it waits for the rest of the delay.

robots.txt can set a `Crawl-delay`. If this value is larger than the configured minimum delay, the `http` module must use it as the minimum delay for that host. Jitter is added on top. If `Crawl-delay` is smaller, the configured minimum delay stays in force.

## 3. Identification

### 3.1 User-Agent

The `http` module must send this User-Agent on every request:

```
collect-prices/<version> (+<contact_url>; <contact_email>)
```

Example: `collect-prices/0.1.0 (+https://github.com/example/collect-prices; prices@example.org)`.

Rules:

- The product token is `collect-prices`. It is the name that robots.txt rules match (section 4). It must not change between versions.
- `contact_url` and `contact_email` come from the configuration. The URL must point to a page that says what the collector does and how to ask the owner to stop it.
- The User-Agent must not start with `Mozilla/`. It must not contain the name of a browser or of a search engine bot. It must not contain the name of a library (`python-httpx`, `python-requests`, `Python-urllib`, `curl`, `Wget`). Avril's robots.txt blocks `curl`, `Wget`, `python-requests` and `Python-urllib` by name. An honest, named client is the expected way to be different from those tools. It is not a way to hide.
- If `contact_url` or `contact_email` is empty, or uses `example.com`, `example.org` or `localhost`, the `http` module must refuse to send any request. The error message must name the missing configuration key.

Why: a site operator can see unusual traffic. The operator must be able to find who sends it. Then the operator can contact the owner, instead of a ban of the IP address.

### 3.2 Other headers

The `http` module must send these headers, and only these, unless the good-citizen agent approves a change:

| Header | Value | Reason |
|---|---|---|
| `User-Agent` | as above | Identification. |
| `From` | `contact_email` | RFC 9110 section 10.1.2: the email of the person responsible for the client. |
| `Accept` | For pages, `text/html,application/xhtml+xml;q=0.9,*/*;q=0.5`. For other files, the exact type. | Honest about what the client reads. |
| `Accept-Encoding` | `gzip, deflate`. If the Brotli decoder is installed, also `br`. | Smaller transfers (section 10). |
| `Accept-Language` | `fr-CA,fr;q=0.9` by default. Each source can change it. | Selects the page language. It must match the URLs, so the collector reads one language only. |
| `If-None-Match`, `If-Modified-Since` | from the cache (section 10) | Conditional requests. |

The `http` module must not send `Referer`, `Origin`, `sec-ch-ua*`, `sec-fetch-*`, `X-Requested-With` or any header that a browser sends to describe itself.

## 4. robots.txt

The `http` module must follow RFC 9309 (Robots Exclusion Protocol).

### 4.1 Fetch and cache

- The `http` module must have a robots.txt for a host before the first request to that host in a run. The copy must be less than 24 hours old. If the copy is older or missing, the module fetches `https://<host>/robots.txt` first.
- The cache lives in the database, per host: body, status, fetch time, ETag and Last-Modified. The next fetch is a conditional request.
- The fetch obeys the same delays and budgets as any other request.
- The `http` module must follow up to 5 redirects for robots.txt, also to another host. The rules then apply to the original host (RFC 9309 section 2.3.1.2).
- The `http` module must parse at least the first 500 KiB of the file (RFC 9309 section 2.5). Above that size, it ignores the rest.

### 4.2 Matching

- The collector matches the product token `collect-prices`, without case. If a group names `collect-prices`, the collector obeys that group only. Otherwise it obeys the `*` group. This is the RFC rule.
- The most specific (longest) match wins. When an `Allow` and a `Disallow` rule have the same length, `Allow` wins.
- The parser must support the `*` and `$` wildcards. Python's `urllib.robotparser` does not support them, so it must not be used. Use an RFC 9309 parser such as `protego` (the parser of Scrapy), or write one with tests based on the RFC examples.
- The parser must read `Crawl-delay` for the matched group (section 2).
- The `http` module checks every URL, including each redirect target, before it sends the request. A disallowed URL raises an error. It is never sent.

### 4.3 When robots.txt is not available

| robots.txt answer | RFC 9309 says | The collector must |
|---|---|---|
| 2xx | Obey the rules. | Obey the rules. |
| 404 or 410 | "Unavailable": the crawler can access any resource. | Treat it as "allow all", but still apply every delay and budget. |
| 401, 403, 418, 429, or any 4xx with a challenge page (section 9) | "Unavailable" | Stricter than the RFC: treat it as "disallow all" and trip the circuit breaker (section 9). A site that refuses its own robots.txt to us refuses us. |
| Other 4xx | "Unavailable" | Treat as "allow all" and log a warning. |
| 5xx, timeout, DNS or TLS error | "Unreachable": assume complete disallow. | Disallow all for this host for this run. Try again in the next run. |
| Unreachable for more than 30 days | The crawler can use the cached copy or treat the file as unavailable. | Keep "disallow all" and record an incident. A person decides. |
| More than 5 redirects | The crawler can treat the file as unavailable. | Disallow all for this run, and record an incident. |

Sometimes the cached copy is older than 24 hours and the new fetch gets an "unreachable" result. In that case, the `http` module can use the cached copy for up to 7 more days (RFC 9309 section 2.4 allows it). After 7 days, disallow all.

## 5. Rate limits

- One database. All commands that send requests (`collect`, `probe`) must use the same database as the service. The delays, budgets, breakers and incidents live in it. A second database means a second, blind collector on the same IP address. So these commands must refuse to run without an explicit configuration file: the built-in defaults are for development and tests only. On the server, the configuration is `/etc/collect-prices/config.toml`. A person runs a manual command in the service's environment, for example `sudo systemd-run --pty --wait -p DynamicUser=yes -p StateDirectory=collect-prices collect-prices probe`.
- One process at a time. The collector must take an exclusive lock (`flock` on a file in the state directory) at start. If the lock is taken, the new run logs a message and exits with success. systemd never starts a second copy of a running service. But a person can start a manual run from the shell. Every command that writes network state (`collect`, `probe`, `source reset`) takes the lock.
- One connection at a time per host and in total (section 2). No thread pool, no `asyncio.gather` over requests.
- Before each request, the `http` module waits until `last_request_end + delay` where `delay = max(min_delay, crawl_delay) + uniform(0, jitter)`. The random value is new for each request.
- Inside one run, the `http` module measures the delay with the monotonic clock, from the end of the last request to the host. A change of the wall clock (an NTP step) must not shorten a delay. The stored wall time is used only for the first request to a host in a run.
- Clock skew. Sometimes the stored `last_request_end` of a host is more than 1 day after the current time. Or its `not_before` is more than 31 days after it: the 30-day `Retry-After` clamp of 8.3, plus 1 day. Then the clock was wrong in an earlier run, or it is wrong now. The `http` module must not sleep until that time. It logs an `ERROR` "clock skew", stops the host for this run, and records an incident.
- Before each request, the `http` module checks the run, day and week budgets for the host. If a budget is used up, the `http` module raises a "budget exhausted" error. The scheduler stops work for that host in this run. It does not wait for the next day inside the run.
- Day and week limits use the `America/Montreal` time zone and ISO weeks (Monday to Sunday).
- The request log in the database (section 11) is the source of truth for budgets. A counter in memory is not enough, because a run can stop at any moment.

## 6. Weekly spread

### 6.1 systemd timer

The deployment must use this timer, or one that is at least as spread:

```ini
[Unit]
Description=Collect grocery prices (spread over the week)

[Timer]
OnCalendar=*-*-* 01:23:00 America/Montreal
OnCalendar=*-*-* 06:47:00 America/Montreal
OnCalendar=*-*-* 11:11:00 America/Montreal
OnCalendar=*-*-* 14:37:00 America/Montreal
RandomizedDelaySec=50min
FixedRandomDelay=false
AccuracySec=1min
Persistent=true

[Install]
WantedBy=timers.target
```

Why:

- Four starts per day at odd minutes. Many cron jobs and bots start at a round hour or at `:00`, `:15`, `:30`. We avoid those minutes.
- `RandomizedDelaySec=50min` with `FixedRandomDelay=false` picks a new random delay for each start. The real start times move every day.
- The latest possible start is 15:27. With a run of about 20 minutes, the collector stays out of the evening peak of online grocery shopping (17:00 to 22:00). The night start (01:23 to 02:13) uses the quietest hours.
- `Persistent=true` starts one catch-up run after the server was off at a planned time. The scheduler (section 6.2) makes sure that this catch-up run does not do more than its share.

The service unit must be `Type=oneshot` and must have `RuntimeMaxSec=3h`, so a stuck run cannot overlap the next one forever.

### 6.2 How the scheduler splits the work

The scheduler keeps a task list per source and per ISO week in the database. A task is one unit of work, usually one product URL. Each task has a state: `pending`, `running`, `done`, `not_modified`, `gone` (404 or 410), `failed`, or `skipped` (breaker open).

At each run, for each enabled source:

1. If the current ISO week has no task list yet, create it from the accepted product matches. All tasks start as `pending`.
2. Reset each task that is still `running` from an earlier run to `pending`. A task becomes `running` just before its request. It becomes `done` only in the same database transaction that saves the observation. So a run that stops in the middle loses at most the one task in progress, and the next run does it again.
3. Compute `runs_left`. It is the number of planned timer starts from now to the end of the ISO week, with this run included. The planned starts come from the `OnCalendar` times in the configuration. The minimum value is 1.
4. Compute the quota: `quota = ceil(pending / runs_left)`. Then `quota = min(quota, run budget left, day budget left, week budget left)` for the host.
5. Pick `quota` tasks at random from the pending tasks. Random order means the site never sees the same sequence of pages.
6. Run them one by one through the `http` module. Stop early on a budget error or on a breaker trip.

Effects:

- The work spreads evenly over the week, whatever the size of the list.
- After a missed day, the quota grows a little in each of the next runs. The day budget caps it, so a long outage never ends in a burst.
- A run that finds no work for a source sends no request to that source, not even robots.txt.
- At the end of the ISO week, tasks that are still `pending` become `skipped` with the reason "week ended". They do not move to the next week. A new week starts a new list.
- If the task count for a source is larger than the week budget, the scheduler must log a warning at the start of the week. It must not raise the budget. The owner shortens the list or raises the budget in the configuration, within the hard limit.

A task in state `failed` (after the retries of section 8) goes back to `pending` once, for a later run in the same week. After a second failure it stays `failed` for the week.

### 6.3 Manual runs

A manual run uses `collect-prices collect`, the same command as the timer. It must use the same database (section 5), scheduler, quota and budgets. There must be no "collect everything now" option. A `--dry-run` option must print the plan (tasks, quotas, earliest request times) and send no request.

## 7. No evasion

These rules have no exception. A change to them needs a decision of the owner, written in `docs/owner-questions.md`, and the good-citizen agent's review.

- The collector must use the server's own public IP address only. No proxy, no proxy pool, no VPN, no Tor, no rotation between IPv4 and IPv6 or between several source addresses. The HTTP client must be created with `trust_env=False`, so a proxy variable in the environment cannot change the route.
- No headless or real browser (Playwright, Selenium, Puppeteer, undetected-chromedriver) to pass a challenge or to run a site's JavaScript.
- No CAPTCHA solving, by a service or by a person in the loop.
- No fake User-Agent, no rotation of User-Agents, no browser-like headers (section 3.2).
- No TLS or HTTP/2 fingerprint impersonation (`curl_cffi`, `tls-client` and similar libraries).
- No cookies copied from a browser. No cookie forged by hand. By default the HTTP client keeps no cookies. Some sources set a store-selection cookie through a normal response. After review, such a source can use an in-memory cookie jar for one run only. Cookies are never saved to disk.
- No private or undocumented API that robots.txt or the terms forbid. A public key does not change this rule.
- No change of request pattern to avoid detection after a block. A block means stop (section 9).
- TLS certificate checks must stay on.

## 8. Errors, retries and timeouts

### 8.1 What to retry

| Event | Retry? | Action |
|---|---|---|
| Connect timeout, read timeout, connection reset, DNS failure | Yes, up to 2 retries | Exponential backoff (8.2). |
| 502, 503, 504 without a challenge signature | Yes, up to 2 retries | Honor `Retry-After` (8.3), else backoff. |
| 408 | Yes, 1 retry | Backoff. |
| 500 and other 5xx | No | Task `failed`. It goes back to `pending` once (section 6.2). Counts in the failure streak below. |
| 304 | No | Success (section 10). |
| 404, 410 | No | Task `gone`. After two weeks in a row, record an incident so a person fixes the match. After 5 product pages `gone` in a row for one source in one run, stop the source for the run (section 8.4). |
| 401, 403, 407, 418, 429, 451 | Never | Trip the breaker (section 9). |
| Any response with a challenge or CAPTCHA signature | Never | Trip the breaker. |
| Disallowed by robots.txt | Never | Error before sending. Record an incident. |
| Body larger than the maximum | No | Stop reading, close the connection, task `failed`. |
| Other 4xx (400, 405, 406 and others) | No | Task `failed`. Counts in the failure streak below. |

Failure streak. The `http` module counts the failed requests in a row on each host. A failed request is a request without a usable answer. Examples: a network error, a timeout, any 5xx, a body too large, a body that does not decode. A 4xx that does not trip the breaker is also a failure, except 404 and 410. Each retry counts. After 3 failed requests in a row, the `http` module stops that host for the rest of the run. Any 2xx, 304, 404 or 410 answer resets the count to 0. This is not a breaker trip. The next run tries again.

Why: a host that answers 500 to every page is broken. More requests only add load to it. Without this rule, the collector sends its whole run budget to that host.

### 8.2 Backoff

Wait `uniform(0, min(900, 60 * 2 ** attempt))` seconds before retry number `attempt` (1, 2). This is "full jitter" with a 60 s base and a 15 min cap. The minimum delay of section 2 still applies, so the real wait is the larger of the two.

### 8.3 Retry-After

- The `http` module must read `Retry-After` in both forms (seconds and HTTP date). It must clamp the value to at most 30 days. A value that it cannot read, or a negative value, counts as "more than 15 minutes". A bad header must never cause an error that stops the other rules.
- If the value is 15 minutes or less, wait that long (plus jitter), then retry if retries are left.
- If the value is more than 15 minutes, stop the host for this run and store `not_before` for the host in the database. No run sends a request to that host before `not_before`.
- A `Retry-After` on a 429 or a 403 still trips the breaker. The `not_before` value is kept as well. The trip comes first: the `http` module records the trip before it reads `Retry-After`.

### 8.4 Many pages gone

A product page can disappear (404, 410), or move to another product. One such page is normal. Many in a row usually mean that the site changed its URL scheme, and the next requests will fail too.

- The adapter counts the product pages `gone` or moved in a row, per source, in one run. A page that the adapter reads normally resets the count to 0.
- After 5 in a row, the source stops for the rest of the run. The current task is finished as usual. The next tasks go back to `pending`.
- The collector records one incident of kind `many_gone`, so a person checks the matches.
- This is not a breaker trip. The next run tries again.

## 9. Circuit breaker

### 9.1 What trips it

The breaker works per source and per host. A trip opens the breaker of the source. It also blocks the host that answered, for all sources, because the site blocks the IP address, not our source name. The host block lasts as long as the source breaker (9.3). `source reset` clears the source breaker and the blocks of the hosts of that source.

It trips on the first of these events:

- Status 401, 403, 407, 418, 429 or 451, on any URL of the source, robots.txt included.
- A challenge page, with any status (also 200 and 503). See 9.2.
- A redirect to a challenge path, to a login page, or to a host that is not in the source's list of hosts.
- 3 responses in a row from the same source that the adapter cannot parse (for example a product page without a price). This often means a soft block that the signatures do not know yet.

### 9.2 Challenge signatures

The `http` module must check the status, the headers and the first 64 KiB of each HTML body. The list lives in one module with one test fixture per entry. Matching is without case.

| Vendor | Headers | Body or URL |
|---|---|---|
| Cloudflare | `cf-mitigated: challenge`, or `server: cloudflare` together with status 403 or 503 | `Just a moment...`, `/cdn-cgi/challenge-platform/`, `cf-chl-`, `challenges.cloudflare.com`, `Attention Required! \| Cloudflare`, `error code: 1005`, `error code: 1006`, `error code: 1020` |
| Akamai | `server: AkamaiGHost` together with status 403 or 418 | `Access Denied` with `Reference #`, `errors.edgesuite.net`, `sec-if-cpt-container`, `bm-verify`, `/_sec/cp_challenge/` |
| DataDome | `x-datadome`, `x-dd-b`, or `set-cookie: datadome=` together with status 403 | `captcha-delivery.com`, `geo.captcha-delivery.com` |
| PerimeterX / HUMAN | `set-cookie: _px` together with status 403 | `px-captcha`, `Press & Hold` |
| Imperva / Incapsula | `x-iinfo` together with status 403 | `_Incapsula_Resource`, `Incapsula incident ID` |
| Generic CAPTCHA | | Non-2xx only: `g-recaptcha`, `hcaptcha.com`, `cf-turnstile`. Any status: a `<title>` that contains `captcha`, `are you a robot`, `access blocked` or `you have been blocked` |

Do not trip on `server: cloudflare` or a `__cf_bm` cookie alone. Avril uses Cloudflare and answers normal pages through it.

Widgets. A normal page can contain a CAPTCHA widget in a form (newsletter, contact): Google reCAPTCHA, hCaptcha, or Cloudflare Turnstile from `challenges.cloudflare.com`. So on a 2xx answer, the widget needles (`g-recaptcha`, `hcaptcha.com`, `cf-turnstile`, `challenges.cloudflare.com`) must not trip the breaker. On a 2xx answer, only the challenge page needles count: `Just a moment...`, `/cdn-cgi/challenge-platform/`, `cf-chl-`, `cf-mitigated`, the Akamai, DataDome, PerimeterX and Imperva needles. If a widget really replaces the content of a 2xx page, the "3 unparsable pages" rule catches it. A bare word such as `robot` or `blocked` in a title must not trip the breaker: it can be a product name.

The test fixtures must include a real page of each enabled source, not only a hand-written one.

### 9.3 What happens when it trips

1. The `http` module raises a `Blocked` error at once. The current run sends no more request to any host of that source, and no request from any source to the host that answered. This includes robots.txt.
2. The breaker stays open until the end of the current ISO week. All pending tasks of the source become `skipped`.
3. The collector records an incident in the database: time, source, host, URL, status, the matched signature, the response headers, and the path of the saved raw body (section 10.3).
4. The collector logs the trip at level `ERROR` and sets the metric of section 11.3.
5. At the start of the next ISO week, the breaker closes by itself for one try. If the breaker also trips in that week (two weeks in a row), the source stays disabled until a person runs `collect-prices source reset <source>`. The reset command must show the open incidents. Then it asks the person for a "yes" before it closes the breaker.

Why: a 403 or a challenge means the site does not want this traffic, or suspects it. More requests make a permanent ban more likely. One week of missing data costs little. A ban costs the source forever.

## 10. Caching and minimal load

### 10.1 Fewer requests

- One request per product per week. No search pages to find a product again. The adapter uses the product URL saved in the accepted match.
- New product URLs come from a manual discovery step (the matching workflow), not from the weekly run. Discovery reads sitemaps or a page that robots.txt allows. If robots.txt disallows site search, discovery must not use it.
- Sitemaps. Discovery reads only a sitemap that robots.txt lists, on a host of the source. It goes through the `http` module like any request: robots.txt check, delays, budgets, breaker, `max_body_bytes` for the transfer. After decompression, a sitemap must not be larger than 50 MiB. Discovery does not follow a sitemap index automatically. Each sitemap file is one fetch. A sitemap request can use a body limit of up to 20 MiB (the hard limit), without a change of the global `max_body_bytes`.
- The 30-day rule. A sitemap fetch must not happen more than once per 30 days per source. Each attempt counts, also an attempt that fails (error, block, body too large, invalid XML). So the discovery step records the attempt before it sends the request. A failed attempt must never lead to a new attempt on the next command.
- The collector must not fetch images, CSS, JavaScript, fonts or any page resource. It reads the HTML or the data file only.
- `GET` only. No `HEAD` before a `GET`: it doubles the requests.

### 10.2 Conditional requests and compression

- The `http` module stores `ETag` and `Last-Modified` per URL. The next request for the URL sends `If-None-Match` and `If-Modified-Since`. Validators are kept only for a response that the adapter can read. A 304 for a page that did not parse gives nothing to copy, and costs a second request.
- On 304, the adapter records an observation with the last known price and a `not_modified` flag. The task is done.
- The client must ask for compressed responses (section 3.2) and must decode them.

### 10.3 Raw responses

- The collector saves the raw body (gzip) of each response that trips the breaker or fails to parse. When `network.keep_raw = true`, it also saves successful bodies, for adapter work and test fixtures. The default is false.
- Files go to `<StateDirectory>/raw/<source>/<iso-week>/`. At the end of each run, the collector deletes files older than 30 days, then the oldest files until the total is under 200 MiB.
- Raw files are for debugging. Reports and exports must never read them.

## 11. Logging and observability

### 11.1 journald

The collector writes to standard error. systemd sends it to journald under the identifier `collect-prices`. One line per event, `key=value` style, so `journalctl -u collect-prices` is easy to grep.

- `INFO`, one line per request. The line gives the method, host, path, status and bytes received. It also gives the time in ms, the attempt number, the time slept before the request and the cache result (`hit-304` or `miss`). The path must not show a query value that looks like a secret.
- `INFO`, at the start of a run: for each source, pending tasks, `runs_left`, quota, budgets left.
- `WARNING`: each retry, robots.txt unreachable, a budget used up, a week list larger than the week budget, a `gone` product.
- `ERROR`: each breaker trip, each robots.txt disallow hit, each incident.
- `INFO`, at the end: one summary line per run (same data as 11.2).

The logs must never contain a credential, a cookie value or a full response body.

### 11.2 Database

- `runs`: start, end, exit status, and the summary.
- `http_requests`: one row per request: run, time, host, URL, status or error kind, bytes, duration, attempt, sleep before. The budgets read this table. The `http` module writes the row, and the host's last request time, before the request goes out, and completes them after the answer. So a crash or a power loss can over-count by one request, never under-count. The command line installs a `SIGTERM` handler, so that a stop by systemd runs the normal end-of-run steps. The collector can delete rows older than 1 year.
- `host_state`: per host: robots.txt cache, last request end time, `not_before`, `Crawl-delay` in use.
- `source_state`: per source: breaker state (closed, open, disabled), reason, opened at, weeks in a row with a trip.
- `incidents`: time, source, host, URL, status, signature, raw file path, acknowledged (yes or no).
- Per run and per host, the summary holds: requests, counts by status class (2xx, 304, 3xx, 4xx, 5xx, network error), bytes, total time slept, tasks done, tasks left in the week.

### 11.3 Prometheus metrics (node_exporter textfile collector)

At the end of each run, the collector writes a file for the node_exporter textfile collector. The path comes from the configuration (`metrics.textfile_path`, empty by default, which means off). The collector writes a temporary file in the same directory, then renames it, so node_exporter never reads half a file.

| Metric | Labels | Meaning |
|---|---|---|
| `collect_prices_last_run_timestamp_seconds` | | End time of the last run. |
| `collect_prices_last_run_success` | | 1 if the last run ended without an unexpected error. |
| `collect_prices_last_run_duration_seconds` | | Length of the last run. |
| `collect_prices_week_requests` | `host`, `class` | Requests this ISO week, by status class. |
| `collect_prices_week_tasks` | `source`, `state` | Tasks this ISO week, by state. |
| `collect_prices_week_progress_ratio` | `source` | Done tasks divided by all tasks. |
| `collect_prices_breaker_open` | `source` | 1 if the breaker is open or the source is disabled. |
| `collect_prices_robots_age_seconds` | `host` | Age of the cached robots.txt. |
| `collect_prices_incidents_open` | | Incidents not acknowledged. |

Suggested alerts:

- `collect_prices_breaker_open == 1`
- `time() - collect_prices_last_run_timestamp_seconds > 36 * 3600`
- `collect_prices_incidents_open > 0`

## 12. Testability

The developer must be able to test every rule in this file without a network.

- The `http` module takes these objects in its constructor, with real defaults:
  - a clock (wall time in `America/Montreal` and monotonic time),
  - a sleep function,
  - a random number generator (`random.Random`),
  - an HTTP transport (`httpx.BaseTransport`, so tests use `httpx.MockTransport`).
- No code outside `http` creates an HTTP client, calls `time.sleep`, or reads the clock for network decisions. A test (for example an import check or a ruff rule) must enforce this.
- The fake sleep moves the fake clock forward. So a test of a full week runs in milliseconds, and the test can assert the exact time of each request.
- The scheduler takes the same clock and random generator, and the list of planned timer starts.
- Required tests, at least:
  - Identification. User-Agent and `From` on every request. With a missing or placeholder contact, no request goes out.
  - robots.txt. Allow, disallow, wildcards and `$`. Longest match, and `Allow` wins on a tie. `Crawl-delay`. The RFC 9309 examples. Each row of the table in 4.3. The 24 h cache, the conditional fetch, and the check of each redirect target.
  - Delays. No two requests to one host closer than `min_delay`. Jitter in range. Delay kept across two runs.
  - Budgets. Per run, per day and per week, counted from the database. robots.txt fetches, redirects and retries count.
  - Retries. Each row of the table in 8.1. Backoff range. `Retry-After` in seconds and as a date. A long `Retry-After` sets `not_before`.
  - Breaker. Each status that trips it. One fixture per signature in 9.2. No trip on a normal Cloudflare page from Avril. Three unparsable pages. A trip in two weeks in a row disables the source. The reset command.
  - Scheduler. A simulated week with 150 tasks and 28 starts spreads the work evenly. A missed day does not go over the day budget. An interrupted run loses at most one task. The week end marks tasks `skipped`.
  - Raw file retention by age and by total size.
  - Metrics file written atomically.

## 13. Sources

### 13.1 Avril (enabled)

- Host: `avril.ca`. Behind Cloudflare, no challenge seen during research.
- robots.txt (read on 2026-12-06): no group names `collect-prices`, so the `*` group applies. It disallows, among others: `/catalogsearch/*` (site search), `/catalog/`, `/checkout/`, `/customer/`, `/index.php/`, `/*.php$`, `/*SID=`, `/*.pdf`, `/pro/`, `/review/`, `/sendfriend/`, `/wp-content/`. It blocks `curl`, `Wget`, `python-requests` and `Python-urllib` completely. The `*` group has no `Crawl-delay`. The named search and AI bots get 10 s to 30 s, which our 45 s minimum respects.
- Allowed: product pages `https://avril.ca/fr/<slug>-<sku>.html` and the sitemaps `https://avril.ca/sitemaps/sitemap_ca_fr.xml` (and `_en`).
- Rules: read the French pages only (not both languages). Product URLs come from the sitemap during discovery, at most once per 30 days. Never use `/catalogsearch/`. Do not use `/graphql` without a new review. Expected load: about 150 requests a week, about 6 per run, under the defaults.

### 13.2 Statistics Canada (enabled)

- Host: `www150.statcan.gc.ca`. Open licence.
- Download the full table zip `https://www150.statcan.gc.ca/n1/tbl/csv/18100245-eng.zip` (about 1.7 MB). Never one request per product or per vector.
- One task per ISO week, as a conditional request. With robots.txt and the one retry of a failed task (section 6.2), that makes at most 4 requests a week. StatCan publishes new data about once a month. So a full download (200) happens about once a month. A 304 costs almost nothing.
- The zip has an `ETag` and a `Last-Modified` header (checked on 2026-12-06), so the conditional request works.
- Weekly is the right cadence. A check of the release date (Web Data Service `getCubeMetadata`) also costs one request, so it saves nothing. A monthly check can miss a release by up to a month.
- The Web Data Service API (`/t1/wds/rest/...`) is for manual checks only, not for the weekly run.
- Body limit: 10 MiB for this source (section 2).
- Same rules as any host: robots.txt, User-Agent, budgets. The `*` group of `www150.statcan.gc.ca/robots.txt` (read on 2026-12-06) has `Crawl-delay: 2` and does not disallow `/n1/tbl/csv/`.

### 13.3 Manual source (no network)

The manual CSV source sends no request.

### 13.4 Disabled until the owner decides

These sources must not have an enabled adapter. The configuration loader must refuse to enable them until the owner's decision is written in `docs/owner-questions.md` and the good-citizen agent updates this section.

| Source | Reason |
|---|---|
| Loblaw PC Express (Maxi, Provigo) | `api.pcexpress.ca/robots.txt` disallows all agents except Googlebot. `maxi.ca` and `provigo.ca` pages answered Akamai 403 during research. robots.txt of these two sites allows product pages. So a 200 from the server probe is the only result that can open the question again. |
| Metro | Cloudflare error 1005 (network ban) on every page, robots.txt included. Terms not read. |
| Super C | Cloudflare JavaScript challenge, robots.txt included. Passing it needs a browser, which section 7 forbids. |
| IGA (Sobeys) | Akamai 403 on every page, robots.txt included. Terms not read. |
| Walmart | Akamai 418 on the home page. robots.txt disallows search. Walmart is known for strong bot protection. |
| Flipp | robots.txt allows `/flipp/`, but the terms of use (section 2.2) forbid scraping and putting the content in a database. |

Costco and Adonis are not disabled for a rule reason, but they have no useful online shelf prices. They are not planned.

### 13.5 The probe command

The `probe` command sends a test request to a candidate site from the server. It is the only way to test a disabled source.

- A person runs it by hand, at a terminal. It must never run from the timer. The check is "standard input is a terminal", not the absence of systemd variables, so that `systemd-run --pty` works (section 5).
- It uses the service database (section 5). It obeys the breakers, the host blocks, the delays and the budgets in it.
- Without a site argument, it probes only the candidate sites that are not enabled sources. A person can still name an enabled source on purpose.
- It fetches robots.txt first. If robots.txt allows it, it then fetches at most one page per host. No retry.
- At least 10 s between two hosts, with the same User-Agent.
- It stops at the first block signature for a host and records it.
- At most once per 30 days per host (the command refuses earlier runs unless the person adds `--force`).

### 13.6 Google Sheets API (export)

The export to Google Sheets writes to the owner's own spreadsheet, with the owner's service account. It is an authenticated API with published quotas, not a site that the collector reads. So robots.txt, the per-host delay, the breaker and the challenge signatures do not apply. These rules apply:

- The code lives in the `http` package, like all network code. TLS checks stay on. Timeouts: 10 s to connect, 60 s to read.
- Few requests. One export is at most 4 requests (read the tab titles, add tabs, clear, write). An export runs by hand, or from its own timer at most once per day. It never runs once per `collect` run.
- Quotas. The Sheets API allows 60 requests per minute per user and 300 per minute per project. One export stays far below.
- Retries. Retry only 429, 500, 502, 503 and 504, and network errors. Use at most 3 retries with exponential backoff and jitter: `uniform(0, min(64, 2 ** attempt))` seconds, as Google recommends. If `Retry-After` is present, wait at least that long. If the wait is more than 64 s, stop the export.
- Never retry 400, 401, 403 or 404. These mean a wrong configuration, a wrong key or a missing share. A person must fix them.
- Secrets. The key file comes from `LoadCredential` or the configuration. The logs and error messages must never contain the key, the access token or an `Authorization` header.
- Observability. Log one line per call (method, API path, status, time in ms) and one summary line. Write `collect_prices_last_export_timestamp_seconds` and `collect_prices_last_export_success` to the metrics file.

## 14. Review checklist

The good-citizen agent applies this list to each commit that changes one of these: the network code, the scheduler, the `[network]` configuration, a source adapter, the deployment units.

- [ ] Only the `http` module creates an HTTP client. No `time.sleep`, `httpx.Client`, `requests`, `urllib.request` or `socket` use elsewhere.
- [ ] The client uses `trust_env=False`, TLS checks on, at most 5 redirects, and the timeouts of section 2.
- [ ] Every request carries the honest User-Agent and `From`. No browser-like header. The contact check is in place.
- [ ] robots.txt is checked for every URL and every redirect target, with an RFC 9309 parser that supports wildcards. The 4xx and 5xx behavior follows section 4.3.
- [ ] One connection at a time. The minimum delay, jitter and `Crawl-delay` apply, also across runs. Delays inside a run use the monotonic clock. Clock skew stops the host instead of a long sleep.
- [ ] Network commands refuse to run without an explicit configuration file, and use the service database.
- [ ] Run, day and week budgets are read from the database and count robots.txt, redirects and retries.
- [ ] Hard limits refuse unsafe configuration values.
- [ ] Retries only on the transient cases of 8.1. Backoff and `Retry-After` as in 8.2 and 8.3, with the 30-day clamp. No retry on 403 or 429. 3 failed requests in a row stop the host.
- [ ] A crash or `SIGTERM` never loses a sent request: the request row exists before the request goes out, and a `SIGTERM` handler lets the `finally` blocks run.
- [ ] The breaker trips on the statuses and signatures of section 9. It stops the source and blocks the host for the week, and records an incident. It does not trip on a normal Cloudflare page or on a CAPTCHA widget in a 2xx page.
- [ ] The scheduler uses the quota formula of 6.2, random task order, and safe recovery of `running` tasks. No "collect all now" path.
- [ ] Conditional requests, compression, one request per product, no page resources, no search where robots.txt forbids it.
- [ ] Raw files are bounded by age and size.
- [ ] Logs and metrics as in section 11. No secret or cookie in logs.
- [ ] Nothing from section 7 (proxy, browser, CAPTCHA, spoofing, fingerprinting, forbidden API).
- [ ] Google Sheets calls follow section 13.6: few requests, retries only on 429 and 5xx, no secret in logs.
- [ ] No disabled source of 13.4 becomes reachable.
- [ ] New behavior has tests with the fake clock, sleep, random generator and transport. No test uses the network.
- [ ] The timer and service units match section 6.1.
- [ ] If the commit changes a rule, it updates this file in the same commit.
