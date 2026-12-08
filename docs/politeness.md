# Politeness specification

Owner of this file: the good-citizen agent. The developer implements it in the `http`, `browser` and `scheduler` modules. The good-citizen agent uses the checklist in section 15 to review each commit that touches the network.

The words "must" and "must not" mark a rule. A rule is not optional. If a rule blocks a feature, the developer asks the good-citizen agent. The developer does not work around the rule.

## 0. Owner decision of 2026-12-06

On 2026-12-06 the owner changed the policy of the project:

1. Anonymous. The requests carry no contact URL and no email address.
2. robots.txt and the terms of use of the sites no longer bind the collector. robots.txt stays a hint of what a site watches (section 4).
3. The owner wants Maxi and Provigo (the PC Express API is allowed), Metro, Super C and IGA. Where plain HTTP is blocked, the collector uses a real browser (Playwright with Chromium) with a normal browser User-Agent.

The orchestrator added these limits on the same day. They are not open to change by an agent:

- No proxy, no VPN, no rotation of IP addresses.
- No CAPTCHA solving, paid or by a person.
- No aggressive rates.

On 2026-12-07 the orchestrator allowed a third backend under this policy: `curl_cffi` with a fixed Chrome impersonation profile (section 3.4). The reason: the owner wants the lightest method that works, and pi1 is a Raspberry Pi 4 with 1.8 GB of memory.

The owner accepts the risk of collecting against the terms of these sites. The research (`docs/research/stores-and-sources.md` section 8) noted that Canadian courts look badly on scraping that gets around a technical protection. The rule of section 9.4 keeps the collector on the safe side of that line: a challenge that the browser does not pass on its own means stop, never "try harder".

The mission of this file is unchanged, and it matters more now. Production runs on the host `pi` (section 5), which shares the household's Vidéotron line. A ban of its IP address can also block the people of the household on the banner's site. A ban is hard to undo. A slow collector costs nothing.

## 1. Goals

1. The IP address of the production host never gets banned by a store website.
2. The collector looks like one quiet visitor: one page at a time, slow, at varied times, with a stable browser identity.
3. The collector sends the smallest number of requests that gives one price per product per week.
4. At the first sign that a site suspects it, the collector stops: for the run, or for the week.
5. A person can see, after the fact, what the collector sent, what it got back, and why it stopped.

## 2. Default values

All values come from the configuration. The code has the defaults below, and hard limits. The code must refuse a value outside a hard limit, and stop with a clear error.

### 2.1 Site groups

Budgets, delays and breakers apply per site group, not per host. A site group is the set of hosts of one company. The bot protection of one company often shares its data between its banners, so the collector must count them together.

| Group | Hosts |
|---|---|
| `loblaw` | `www.maxi.ca`, `www.provigo.ca`, `api.pcexpress.ca` |
| `metro` | `www.metro.ca`, `www.superc.ca` |
| `sobeys` | `www.iga.net`, `www.iga.ca`, `l0apusih50-dsn.algolia.net` (the Algolia search service of iga.ca) |
| `avril` | `avril.ca` |
| `statcan` | `www150.statcan.gc.ca` |

A host that is not in the table is its own group. A new banner of a known company joins that company's group.

### 2.2 HTTP backends: httpx and curl_cffi (Avril, StatCan, PC Express API, and banners on curl_cffi)

| Setting | Default | Hard limit | Reason |
|---|---|---|---|
| Connections per group at the same time | 1 | 1 | One visitor at a time. |
| Connections in total at the same time | 1 | 1 | The collector is sequential. |
| Minimum delay between two requests to one group | 45 s | at least 10 s | Research recommends 30 s to 60 s. |
| Random jitter added to the delay | uniform 0 s to 30 s | at least 0 s | A fixed interval looks like a machine. |
| Requests per group per run | 15 | at most 60 | About 3 to 6 products are due per run (section 6). |
| Requests per group per rolling hour, all commands together | 10 | at most 20 | Incident of 2026-12-08: 25 requests in one hour from manual commands. |
| Requests per group per day | 40, per calendar day and per rolling 24 hours | at most 200 | Catches up after a missed day, never a burst. A burst across midnight counts once. |
| Requests per group per ISO week | 250 | at most 1000 | A higher count means a bug. |
| Connect timeout | 10 s | at most 30 s | A host that does not accept a connection in 10 s is in trouble. |
| Read timeout | 30 s | at most 60 s | Product pages and API answers are small. |
| Total time for one request | 60 s, measured from the start of the request and checked between body chunks. A stalled chunk can add one read timeout, so the worst case is about 90 s. | at most 120 s | Protects the run from a slow drip of bytes. |
| Maximum response body | 5 MiB. A source can set its own limit, within the hard limit (StatCan: 10 MiB). | at most 20 MiB | A product page is under 1 MiB. |
| Redirects followed | 5 | at most 5 | Common practice. |
| Retries after a transient error | 2 | at most 3 | Section 8. |
| Raw response retention | 30 days, 200 MiB in total | at most 90 days, 1 GiB | Enough to debug a bad week. |
| Timer starts per day | 4 | at most 8 | Section 6. |

### 2.3 Browser backend (Maxi, Provigo, Metro, Super C, IGA)

A "navigation" is one page that the browser opens on purpose (the home page, a store page, a product page). The scripts, styles and API calls that the page itself makes are not navigations. They are part of the page.

| Setting | Default | Hard limit | Reason |
|---|---|---|---|
| Browsers at the same time | 1 | 1 | One visitor, on one machine. |
| Tabs at the same time | 1 | 1 | A person reads one product at a time. |
| Minimum delay between two navigations in one group | 60 s | at least 30 s | A browser page load is many requests. It costs the site more than one HTTP request. |
| Random jitter added to the delay | uniform 0 s to 60 s | at least 0 s | Varied pacing. |
| Dwell time on a page after it loads | uniform 8 s to 25 s, inside the delay | at least 5 s | A person reads the page. It also lets the page's own scripts finish. |
| Navigations per group per run | 12 | at most 30 | About 5 products per run for Maxi plus Provigo. |
| Navigations per group per day | 30 | at most 60 | Catches up slowly after a missed day. |
| Navigations per group per ISO week | 200 | at most 400 | Two stores of 61 products, plus home and store pages. |
| Time for one navigation to load | 45 s | at most 90 s | A slow site is in trouble. Do not add load. |
| Wait for a challenge to clear on its own | 15 s | at most 30 s | Section 9.4. |
| Browser session per group per run | 45 min | at most 60 min | Section 14.6. |

Every request counts against the budgets: each navigation, each redirect hop, each retry, each 304 answer, and each API call of the PC Express backend.

The delay starts at the end of the previous request or navigation in the group. It also applies across runs: at the start of a run, the collector reads the time of the last request to each group from the database.

If a stored robots.txt (section 4) gives a `Crawl-delay` larger than the minimum delay, the collector uses the `Crawl-delay` as the minimum delay. It is a cheap way to stay under a limit that the site has written down.

## 3. Client identity

### 3.1 No contact

Requests must not carry a contact URL, an email address, a `From` header, or any other detail about the owner.

### 3.2 Plain HTTP backend (httpx)

- Avril and StatCan: `User-Agent: collect-prices/<version>`. It names the software, not the person. Both sites accept it. It must not contain the name of a library (`python-httpx`, `python-requests`, `Python-urllib`, `curl`, `Wget`). Avril's robots.txt blocks those names, and many bot filters do too.
- PC Express API over HTTP: the same User-Agent, plus the headers that the API needs (section 13.7).
- The httpx backend must never send a browser User-Agent. A Chrome User-Agent over a Python TLS connection is a lie that the bot filters see first. When a site needs a browser identity, use the curl_cffi backend (section 3.4) or the browser backend (section 14).
- Headers: `User-Agent`, `Accept`, `Accept-Encoding`, `Accept-Language` (`fr-CA,fr;q=0.9` by default), and `If-None-Match` and `If-Modified-Since` from the cache. `Accept-Encoding` is `gzip, deflate`, plus `br` when the Brotli decoder is installed. The PC Express and IGA sources add the API headers of sections 13.7 and 13.8. No other header.

### 3.3 Browser backend

The browser has one identity per machine, and it must stay the same from run to run (section 14.3).

### 3.4 Impersonating HTTP backend (curl_cffi)

Decision of the orchestrator, 2026-12-07 (`docs/owner-questions.md`). `curl_cffi` sends HTTP requests with the TLS and HTTP/2 fingerprint of a real Chrome version. It does not run JavaScript. It uses far less memory and CPU than a browser, so it is the backend between httpx and Playwright.

- One fixed impersonation profile per site group, for example `chrome131`. No rotation between profiles, runs or requests. The profile is in the configuration of the group, and only a person changes it (section 7).
- The identity must agree everywhere. The `User-Agent`, the client hints and the other default headers are the ones that this Chrome version sends. The client hints are `sec-ch-ua`, `sec-ch-ua-mobile` and `sec-ch-ua-platform`. Their version is the version of the TLS profile. Keep the headers and the header order that `curl_cffi` sets for the profile. A test checks that the major version in `User-Agent` and `sec-ch-ua` equals the profile's version.
- Platform: the Linux values (`X11; Linux x86_64`, `sec-ch-ua-platform: "Linux"`), the same on every host. Locale `fr-CA`, as in the browser. Chrome sends the same TLS ClientHello and HTTP/2 settings on macOS, Linux and Windows. So a Linux identity agrees with a macOS or Windows profile of the same version (review of milestone 8). The code replaces only `User-Agent` and `sec-ch-ua-platform`, and it builds the User-Agent from the profile's major version. A test checks that no macOS or Windows value is left in any header.
- A request that the site's script sends (`X-Requested-With`, a JSON `Accept`, a form `POST`) must carry the headers of a same-origin `fetch`: `Sec-Fetch-Mode: cors`, `Sec-Fetch-Dest: empty`, `Sec-Fetch-Site: same-origin`, and no `Sec-Fetch-User` and no `Upgrade-Insecure-Requests`. A page `GET` keeps the navigation headers of the profile.
- Cookies: one persistent cookie jar per group in `<StateDirectory>/cookies/<group>.txt`, mode `0600`. The code never deletes it, as for a browser profile (section 14.2).
- The profile must not be older than about 6 months of Chrome releases. Update it with the `curl_cffi` version, in a reviewed commit.
- All other rules apply as for the httpx backend: the budgets and delays of section 2.2, the breaker, the retries, the 304 handling. A JavaScript challenge cannot pass without JavaScript, so a challenge on this backend trips the breaker for the week (section 9). The collector must not then switch to the browser in the same week (section 7).

## 4. robots.txt as a hint

robots.txt no longer blocks a request. It still tells us what the site watches, and a site that watches a path often counts the visits to it.

- The weekly `collect` run does not fetch robots.txt. A real browser never fetches it, so a fetch from the browser's IP address is a bot signal.
- `probe` and `match suggest` can fetch robots.txt, at most once per 30 days per host, through the HTTP backend. The collector stores the copy in the database.
- From the stored copy, the collector takes two things:
  - `Crawl-delay` for the `*` group, as a floor for the delay (section 2).
  - The disallowed paths. If a task URL matches a disallowed path, the collector logs it at `INFO` (once per URL per week), and still sends the request.
- When there is a choice, prefer the paths that robots.txt allows. In particular, the weekly run never uses site search (section 10.1). Search pages are disallowed on most of these sites, and they are the most watched.
- The sitemaps that robots.txt lists stay the first source of product URLs for discovery (section 10.1).

## 5. Rate limits, one database, one machine

- One database. All commands that send requests (`collect`, `probe`, `match suggest`) must use the database of the service on that machine. The delays, budgets, breakers and incidents live in it. A second database means a second, blind collector on the same IP address. So these commands must refuse to run without an explicit configuration file. On a server, a person runs a manual command with the wrapper `sudo collect-prices-run <command>` (in `deploy/systemd/`). It runs the command as the service user, with the service's state directory and configuration.
- One machine per site group. A site group runs from exactly one machine, never two. Two machines that visit the same site look like one visitor that changes its IP address. They also double the load, and each database would be blind to the other. The configuration names the machine of each enabled source (`run_on`). A machine skips the sources that are not its own.
- Production host (owner correction, 2026-12-07). Production runs on srv1, on the EBOX line, deployed by the `collect_prices` role of the ansible-automation repository. Every site group has `run_on = "srv1"`, and the role refuses any other host. `pi` and pi1 (the household line) do not collect. A smoke test from pi1 on 2026-12-07 used the household line, which is a different IP address from srv1.
- When a second host is available. srv1 and the household line are two different internet connections (owner, 2026-12-06), so their IP addresses are unrelated. When the owner adds a second production host on another connection, spread the site groups across the two hosts. Then a ban of one IP address stops only the groups of that host. Put the group most at risk (the strongest bot protection: today `metro`, which needs curl_cffi) on a host of its own if possible. The configuration records the assignment in `run_on`, and a change needs the good-citizen agent's review. A group never moves to another host in reply to a block (section 7).
- A test from another machine (smoke test 1 ran on pi1) is not in the database of srv1. A test like that must stay under about 10 requests per group, and it must not overlap a run of srv1. The next runs of srv1 in that week keep the normal budgets and do not catch up.
- Until then, every group shares the one IP address of srv1. This is a reason to keep the defaults of section 2 and never raise a budget to catch up.
- One process at a time. The collector must take an exclusive lock (`flock` on a file in the state directory) at start. If the lock is taken, the new run logs a message and exits with success. Every command that writes network state (`collect`, `probe`, `match suggest`, `source reset`) takes the lock.
- One connection, one browser, one tab at a time (section 2). No thread pool, no `asyncio.gather` over requests, no second page.
- Before each request or navigation, the collector waits until `last_end + delay`, where `delay = max(min_delay, crawl_delay) + uniform(0, jitter)`. The random value is new each time.
- Inside one run, the collector measures the delay with the monotonic clock. A change of the wall clock must not shorten a delay. The stored wall time is used only for the first request to a group in a run.
- Clock skew. Sometimes the stored `last_end` of a group is more than 1 day after the current time. Or its `not_before` is more than 31 days after it: the 30-day `Retry-After` clamp of 8.3, plus 1 day. Then the collector must not sleep until that time. It logs an `ERROR` "clock skew", stops the group for this run, and records an incident.
- Before each request, the collector checks the run, day and week budgets of the group. If a budget is used up, it stops work for that group in this run. It does not wait for the next day inside the run.
- Day and week limits use the `America/Montreal` time zone and ISO weeks (Monday to Sunday).
- The hour cap and the 24-hour cap count every request of the group in the request log: timer runs and manual commands (`match search`, `match accept`, `probe`) together. Each manual command is a new run, so the per-run budget alone does not limit a series of commands.
- The request log in the database (section 11) is the source of truth for budgets.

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

- Four starts per day at odd minutes. Many bots start at a round hour or at `:00`, `:15`, `:30`.
- `RandomizedDelaySec=50min` with `FixedRandomDelay=false` picks a new random delay for each start.
- The latest possible start is 15:27. The collector stays out of the evening peak of online grocery shopping (17:00 to 22:00).
- The night start (01:23 to 02:13) is quiet for the site. But a "person" who shops at 2 a.m. every night is unusual. For the browser groups, the scheduler gives the night start at most a quarter of the day's quota.
- `Persistent=true` starts one catch-up run after the machine was off at a planned time. The scheduler makes sure that this run does not do more than its share.

The service unit must be `Type=oneshot` and must have `TimeoutStartSec=3h`, so a stuck run cannot overlap the next one forever. systemd ignores `RuntimeMaxSec` for a oneshot service, because a oneshot runs in its start phase (`docs/architecture.md` records this).

### 6.2 How the scheduler splits the work

The scheduler keeps a task list per source and per ISO week in the database. A task is one product, usually one URL or one API product code. Each task has a state: `pending`, `running`, `done`, `not_modified`, `gone`, `failed`, or `skipped`.

At each run, for each enabled source of this machine:

1. If the current ISO week has no task list yet, create it from the accepted product matches.
2. Reset each task that is still `running` from an earlier run to `pending`. A task becomes `done` only in the database transaction that saves the observation.
3. Compute `runs_left`: the planned timer starts from now to the end of the ISO week, this run included (minimum 1).
4. Compute the quota: `quota = ceil(pending / runs_left)`. Then `quota = min(quota, run budget left, day budget left, week budget left)` for the group. For a browser source, keep room for the home page (section 14.4).
5. Pick `quota` tasks at random. Random order means the site never sees the same sequence of pages.
6. Run them one by one. Stop early on a budget error, a stop of the group, or a breaker trip.

Site groups run one after the other in a run, in a random order, never in parallel. Each group's session ends (browser closed) before the next group starts.

Effects:

- The work spreads evenly over the week.
- After a missed day, the quota grows a little in each of the next runs. The day budget caps it.
- A run that finds no work for a source sends nothing to that source.
- At the end of the ISO week, tasks still `pending` become `skipped` ("week ended"). They do not move to the next week.
- The scheduler compares the tasks of a group (plus 7 home pages for a browser group) with the week budget. Above 80 %, it logs a warning. It must not raise the budget.

A `failed` task goes back to `pending` once, for a later run in the same week.

### 6.3 Manual runs

A manual run uses `collect-prices collect`, the same command as the timer, through `collect-prices-run`. It uses the same database, scheduler, quota and budgets. There must be no "collect everything now" option. `--dry-run` prints the plan and sends nothing.

### 6.4 Weekly load per group

The basket has 83 items. With one product per item and store, the weekly price run needs:

| Group | Work | Requests per week | Per run (28 starts) | Per day | Week budget used |
|---|---|---|---|---|---|
| `loblaw` | Maxi and Provigo, 83 products each, in batches of 20 (13.7) | 10 (166 without batches) | 1 (6) | 2 (24) | 4 % (66 %) |
| `sobeys` | IGA, 2 stores, 83 products, batches of 20 (13.8) | 10 | 1 | 2 | 4 % |
| `metro` | Metro and Super C, 83 product pages each (13.9) | about 170 (166 pages, a few store settings) | 6 | 24 | 68 % |
| `avril` | 83 product pages | about 83 | 3 | 12 | 33 % |
| `statcan` | one zip | 1 to 2 | | | 1 % |

All groups fit the defaults of section 2.2 (15 per run, 40 per day, 250 per week). `metro` is the tightest. It stays under the 80 % warning of 6.2, with room for the one retry of a few failed tasks. If the basket grows past about 95 products per store, `metro` passes 80 %: then shorten the basket, or raise the `metro` week budget within the hard limit, after review. Never lower the delays to make room.

## 7. What the collector never does

These rules have no exception. A change needs a decision of the owner and of the orchestrator, written in `docs/owner-questions.md`, and the good-citizen agent's review.

- One IP address per machine. No proxy, no proxy pool, no VPN, no Tor, no rotation between IPv4 and IPv6 or between source addresses. The HTTP client is created with `trust_env=False`, and the browser is started with no proxy setting.
- No CAPTCHA solving: no service, no person in the loop, no script that clicks a checkbox or holds a button.
- No stealth tools. No `playwright-stealth`, `puppeteer-extra-plugin-stealth`, `undetected-chromedriver`, Camoufox, patched browsers, or scripts that hide `navigator.webdriver` or fake the browser's properties. The only identity change is the User-Agent of section 14.3.
- No random fingerprints. No rotation of User-Agents, viewports, time zones, languages or fonts between runs.
- No TLS or HTTP/2 fingerprint impersonation, except `curl_cffi` under the conditions of section 3.4: one fixed real Chrome profile per group, with matching User-Agent and client hints. No other impersonation library (`tls-client` and similar), no custom or mixed fingerprints, no rotation.
- No cookies copied from another browser. No cookie forged by hand.
- No reset of a browser profile to look like a new visitor after a block (section 14.2).
- No change of backend, machine, pacing or identity in reply to a block. A block means stop (section 9). Only a person changes the setup, after the breaker period, and with the good-citizen agent's review.
- No faster rates than section 2. No parallel requests.
- No login with a customer account, unless the owner decides it for one banner.
- TLS certificate checks stay on. The Chromium sandbox stays on (section 14.6).

## 8. Errors, retries and timeouts

### 8.1 What to retry

The status is the status of the HTTP answer, or of the main document of a navigation.

| Event | Retry? | Action |
|---|---|---|
| Connect timeout, read timeout, connection reset, DNS failure, navigation timeout | Yes, up to 2 retries (browser: 1) | Exponential backoff (8.2). |
| 502, 503, 504 without a challenge signature | Yes, up to 2 retries (browser: 1) | Honor `Retry-After` (8.3), else backoff. |
| 408 | Yes, 1 retry | Backoff. |
| 500 and other 5xx | No | Task `failed`. Counts in the failure streak. |
| 304 | No | Success (section 10). |
| 404, 410 | No | Task `gone`. After two weeks in a row, record an incident. See 8.4. |
| 401, 403, 407, 418, 429, 451 | Never | Trip the breaker (section 9). |
| Any challenge or CAPTCHA signature | Never | Section 9. |
| Body larger than the maximum | No | Stop reading, task `failed`. |
| Other 4xx | No | Task `failed`. Counts in the failure streak. |

Failure streak. The collector counts the failed requests in a row in each group. A failed request is a request without a usable answer. Examples: a network error, a timeout, any 5xx, a body too large or that does not decode. A 4xx that does not trip the breaker is also a failure, except 404 and 410. Each retry counts. After 3 in a row, the group stops for the rest of the run. Any 2xx, 304, 404 or 410 answer resets the count.

Timeouts across commands. The collector stores the failure streak of each group in the database, so it continues from one command to the next. Two timeouts in a row in a group, within one hour, stop the group for 6 hours (`not_before`). Two connect timeouts in a row on a protected site are often the first sign of a block (incident of 2026-12-08).

### 8.2 Backoff

Wait `uniform(0, min(900, 60 * 2 ** attempt))` seconds before retry number `attempt`. The minimum delay of section 2 still applies, so the real wait is the larger of the two.

### 8.3 Retry-After

- Read `Retry-After` in both forms (seconds and HTTP date). Clamp it to at most 30 days. A value that cannot be read, or a negative value, counts as "more than 15 minutes". A bad header must never stop the other rules.
- If the value is 15 minutes or less, wait that long (plus jitter), then retry if retries are left.
- If the value is more than 15 minutes, stop the group for this run and store `not_before` for the group. No run sends anything to the group before `not_before`.
- A `Retry-After` on a 429 or a 403 still trips the breaker. The trip comes first.

### 8.4 Many pages gone

- The adapter counts the products `gone` or moved in a row, per source, in one run. A product read normally resets the count.
- After 5 in a row, the source stops for the rest of the run, and the collector records one incident of kind `many_gone`.
- This is not a breaker trip. The next run tries again.

### 8.5 Unparsable pages

- A product page that the adapter cannot parse makes an incident of kind `unparsable`, with the raw file. The quality page shows it.
- The task becomes `failed` for the rest of the ISO week. No later run of the week requests it again. Otherwise each run sends the same request, and the third run trips the breaker (9.1) on the first day (smoke test 1, B4 and B5).
- `source reset` or a new deployment does not bring the task back in the same week. A person can test a parser fix on the raw file, with no request.

## 9. Circuit breaker

### 9.1 What trips it

The breaker works per site group. A trip stops every source and every host of the group, because the company blocks the IP address, not our source name. `source reset` clears it.

It trips on the first of these events:

- Status 401, 403, 407, 418, 429 or 451 on any request of the group.
- A challenge page that does not clear on its own (9.4).
- Any interactive challenge: a checkbox, a "press and hold", a puzzle, an image CAPTCHA.
- A second challenge in one run. This applies also when both challenges cleared on their own (9.4).
- A redirect to a challenge path, to a login page, or to a host outside the group.
- 3 answers in a row that the adapter cannot parse. This often means a soft block that the signatures do not know yet.

### 9.2 Challenge signatures

The collector checks the status, the headers and the first 64 KiB of each HTML body. The browser backend also checks the page after it loads (section 14.5). The list lives in one module with one test fixture per entry. Matching is without case.

| Vendor | Headers | Body, page or URL |
|---|---|---|
| Cloudflare | `cf-mitigated: challenge`, or `server: cloudflare` together with status 403 or 503 | `Just a moment...`, `/cdn-cgi/challenge-platform/`, `cf-chl-`, `Attention Required! \| Cloudflare`, `error code: 1005`, `error code: 1006`, `error code: 1020` |
| Akamai | `server: AkamaiGHost` together with status 403 or 418 | `Access Denied` with `Reference #`, `errors.edgesuite.net`, `sec-if-cpt-container`, `bm-verify`, `/_sec/cp_challenge/` |
| DataDome | `x-datadome`, `x-dd-b`, or `set-cookie: datadome=` together with status 403 | `captcha-delivery.com` |
| PerimeterX / HUMAN | `set-cookie: _px` together with status 403 | `px-captcha`, `Press & Hold` |
| Imperva / Incapsula | `x-iinfo` together with status 403 | `_Incapsula_Resource`, `Incapsula incident ID` |
| Generic CAPTCHA | | Non-2xx only: `g-recaptcha`, `hcaptcha.com`, `cf-turnstile`, `challenges.cloudflare.com`. Any status: a `<title>` that contains `captcha`, `are you a robot`, `access blocked` or `you have been blocked` |

Do not trip on `server: cloudflare`, an Akamai server header or a vendor cookie alone. Many normal pages come through these services.

Widgets. A normal page can contain a CAPTCHA widget in a form (newsletter, contact). On a 2xx answer, the widget needles must not trip the breaker. If a widget really replaces the content, the "3 unparsable answers" rule catches it.

The test fixtures must include a real page of each enabled source.

### 9.3 What happens when it trips

1. The collector stops the group at once. The current run sends nothing more to any host of the group. A browser session closes its page and its browser.
2. The breaker stays open until the end of the current ISO week. All pending tasks of the group become `skipped`. Manual commands (`match search`, `match accept`, `probe`) also send nothing to the group while its breaker is open.
   The cookie jar and the impersonation profile stay as they are. A new jar or a new profile after a block is a new identity (section 7).
3. The collector records an incident: time, source, group, URL, status, the matched signature, the response headers (without cookie values), and the path of the saved page (section 10.3). The browser backend also saves a screenshot.
4. The collector logs the trip at level `ERROR` and sets the metric of section 11.3.
5. At the start of the next ISO week, the breaker closes by itself for one try. If it also trips in that week (two weeks in a row), the group stays disabled until a person runs `collect-prices source reset <source>`. The reset command shows the open incidents and asks for a "yes".

Why: a 403 or a challenge means the site does not want this traffic, or suspects it. More requests make a permanent ban more likely. One week of missing data costs little. A ban costs the source, and maybe the household's access, for a long time.

### 9.4 Challenges in the browser

Bot filters sometimes show an interstitial page ("Just a moment...", "Checking your browser") that a real browser passes by itself, with no click.

- Sometimes a page shows a challenge signature after a navigation. Then the collector waits up to 15 s, with no input of any kind.
- If the challenge clears on its own and the product page appears, the collector records a `challenge_passed` event, and continues.
- If the challenge does not clear in 15 s, or asks for any action, the breaker trips (9.3).
- A second challenge in the same run, even one that clears, trips the breaker. Two challenges in one run mean that the site's suspicion is rising.
- Three runs with a `challenge_passed` event in one ISO week stop the group for the rest of the week, like a trip.
- Never reload, never open the page again, never change anything to "try harder".

## 10. Minimal load

### 10.1 Fewer requests

- One request (HTTP) or one navigation (browser) per product per week. The adapter uses the product URL or the product code saved in the accepted match.
- The weekly run never uses site search, category pages, or "load more" lists to find a product.
- New product URLs or codes come from a discovery step (`match suggest`), not from the weekly price run. Discovery reads a sitemap first, when the site has one. Site search (or a search API) is allowed for discovery only, under the discovery budget of section 10.4.
- Sitemaps. Discovery reads a sitemap that robots.txt lists, on a host of the group. It goes through the HTTP backend: delays, budgets, breaker, body limit (up to 20 MiB for a sitemap request). After decompression, a sitemap must not be larger than 50 MiB.
- Sitemap index. Discovery follows one level of a sitemap index, in the same discovery. Each child sitemap is one more request. It counts in the budgets and has the same size limits. Discovery never follows an index inside a child sitemap. An index with more than 10 children is an error, so a person checks it first. Avril has 2 children (smoke test 1, B7).
- The 30-day rule. After a successful parse of the sitemap and all its children, the next fetch waits 30 days per source. After a failed attempt (a network error, a bad status, a body over the limit, or a file that does not parse), the next attempt waits 7 days. So a failure never downloads a big file again in each run. The discovery step records the attempt before it sends the first request, and records the result after the last one. `--force` does not exist for this rule. A person who fixed the parser runs `match suggest` again after the 7 days.
- Redirects of a match. A product page sometimes answers 301 or 308 to a URL with the same product code (a new slug). Then the adapter must store the new URL in the match without a warning. So each later read costs one request, not two (smoke test 1, B2).
- HTTP backend: no images, CSS, JavaScript or fonts. `GET` only (except the API calls that the PC Express API defines). No `HEAD` before a `GET`.
- Browser backend: see section 14.4.

### 10.2 Conditional requests and compression

- The HTTP backend stores `ETag` and `Last-Modified` per URL and sends `If-None-Match` and `If-Modified-Since`. Validators are kept only for a response that the adapter can read.
- On 304, the adapter records an observation with the last known price and a `not_modified` flag.
- The HTTP backend asks for compressed responses and decodes them.
- The browser keeps its own HTTP cache in its profile (section 14.2). So the site's scripts and styles come from the cache on most visits, as for a regular visitor.

### 10.3 Raw responses

- The collector saves the raw body (gzip) of each answer that trips the breaker or fails to parse. The browser backend saves the page HTML and, for a breaker trip, a screenshot. With `network.keep_raw = true`, it also saves successful bodies (default false).
- Files go to `<StateDirectory>/raw/<source>/<iso-week>/`. At the end of each run, the collector deletes files older than 30 days, then the oldest files until the total is under 200 MiB.
- Raw files are for debugging. Reports and exports must never read them.

### 10.4 Discovery budget

`match suggest` finds the product of each basket item once, with one keyword search per item. This one-time phase needs its own budget. Without one, it uses the weekly budget of the price run, and someone can be tempted to raise that budget.

- Searches per phase: one search per item and per banner, not per store (product codes are the same for all stores of a banner). With 83 items: about 166 for `loblaw` (Maxi and Provigo), 83 for `sobeys` (IGA), 166 for `metro` (Metro and Super C). Avril uses its sitemap, not search.
- Discovery is a list of tasks in the database, like the price run. Each search is done once, and its result is stored. A search is not repeated in later weeks, unless a person asks for one item again.
- Discovery budget per group: 10 searches per run, 20 per day, 100 per ISO week. Group `metro` (Cloudflare): 5 per day and 25 per ISO week. After 20 requests of the `metro` group in the last 24 hours, it does not search.
- A search is not repeated in the same ISO week for the same banner and query. The stored result answers a repeat. For a candidate from a search less than 7 days old, `match accept` uses the stored candidate and does not fetch the page. The first collect reads the page.
- Hard limits of the discovery budget: 20, 40, 200. Read only the first page of results. Use the largest page size that the site's own search uses: 24 for PC Express, 20 for Algolia, one page for Metro.
- The discovery requests and the price requests share the delays of section 2, and one cap: at most 50 requests per group per day in total. If the cap is reached, discovery waits for the next day. The price run comes first.
- Discovery runs from the timer runs (spread like the price run), or by hand through `collect-prices-run`. Both use the same budget and the same database.
- At 20 searches a day, `sobeys` needs about 5 days. `loblaw` and `metro` need 166 searches each, so the cap of 100 per ISO week splits them over two ISO weeks: about 11 days from a Monday start. The searches are a small part of normal traffic.
- Discovery is on only during the matching phase. When every item has a match, a person turns it off again.
- A block during discovery trips the group's breaker, as for the price run.
- Discovery is off unless the configuration says `[search] enabled = true` (b84bc29). A `collect` must never search when a person did not ask for it. `collect --dry-run` prints the searches that the run plans. In smoke test 1, `collect` searched by itself and spent up to 9 requests per company, not 5 (B1).

## 11. Logging and observability

### 11.1 journald

The collector writes to standard error. systemd sends it to journald under the identifier `collect-prices`. One line per event, `key=value` style.

- `INFO`, one line per request or navigation: backend, method, group, host, path, status, bytes, time in ms, attempt, time slept before, cache result. For a navigation, also the dwell time and the number of requests that the page made to the group's hosts.
- `INFO`, at the start of a run: for each source, pending tasks, `runs_left`, quota, budgets left.
- `WARNING`: each retry, a budget used up, a week list near the week budget, a `gone` product, a `challenge_passed` event, a robots.txt hint hit.
- `ERROR`: each breaker trip, each incident, a browser that runs out of time or memory.
- `INFO`, at the end: one summary line per group.

The logs must never contain a credential, a cookie value, the PC Express API key, or a full response body.

### 11.2 Database

- `runs`: start, end, exit status, machine, and the summary.
- `http_requests`: one row per request or navigation: run, time, backend, method, group, host, URL, status or error kind, bytes, duration, attempt, sleep before. The budgets read this table. The collector writes the row, and the group's last request time, before the request goes out, and completes them after the answer. A crash can over-count by one, never under-count. The command line installs a `SIGTERM` handler, so a stop by systemd runs the normal end-of-run steps.
- `host_state`: per host: stored robots.txt copy and its `Crawl-delay`, last request end time, `not_before`.
- `source_state` and group state: breaker state (closed, open, disabled), reason, opened at, weeks in a row with a trip, `challenge_passed` runs this week.
- `incidents`: time, source, group, URL, status, signature, raw file path, acknowledged.

### 11.3 Prometheus metrics (node_exporter textfile collector)

At the end of each run, the collector writes the metrics file atomically (temporary file, then rename). The path comes from `metrics.textfile_path`.

| Metric | Labels | Meaning |
|---|---|---|
| `collect_prices_last_run_timestamp_seconds` | | End time of the last run. |
| `collect_prices_last_run_success` | | 1 if the last run ended without an unexpected error. |
| `collect_prices_last_run_duration_seconds` | | Length of the last run. |
| `collect_prices_week_requests` | `group`, `class` | Requests and navigations this ISO week, by status class. |
| `collect_prices_week_tasks` | `source`, `state` | Tasks this ISO week, by state. |
| `collect_prices_week_progress_ratio` | `source` | Done tasks divided by all tasks. |
| `collect_prices_breaker_open` | `group` | 1 if the breaker is open or the group is disabled. |
| `collect_prices_week_challenges` | `group`, `result` | Challenges this week: `passed` or `stopped`. |
| `collect_prices_browser_session_seconds` | `group` | Length of the last browser session. |
| `collect_prices_browser_peak_memory_bytes` | | Peak memory of the service in the last run (from the cgroup). |
| `collect_prices_incidents_open` | | Incidents not acknowledged. |

Suggested alerts:

- `collect_prices_breaker_open == 1`
- `collect_prices_week_challenges{result="passed"} > 0` (a warning: the site is watching)
- `time() - collect_prices_last_run_timestamp_seconds > 36 * 3600`
- `collect_prices_incidents_open > 0`

## 12. Testability

The developer must be able to test every rule in this file without a network and without a real browser.

- The `http` and `browser` modules take these objects in their constructors, with real defaults: a clock (wall time and monotonic time), a sleep function, a random number generator, and a transport. For HTTP, the transport is an `httpx.BaseTransport` (tests use `httpx.MockTransport`). For the browser, it is a small driver interface (open page, read status, read DOM, close). Tests use a fake driver.
- No code outside `http` and `browser` sends a request, starts a browser, calls `time.sleep`, or reads the clock for network decisions. A test and a ruff rule enforce this.
- The test suite cannot reach the network. An autouse fixture in `tests/conftest.py` refuses every socket connection and every DNS lookup to an address that is not loopback, for the whole suite. A test that forgets its fake transport then fails at once, and sends nothing. (On 2026-12-07 a test without a fake transport sent real requests to `www.metro.ca`.)
- The Python guard does not see libcurl, which opens its sockets in C. So the same fixture replaces the real curl_cffi session with one that refuses any host outside the loopback network.
- The fake sleep moves the fake clock forward, so a test of a full week runs in milliseconds.
- Integration tests of the browser module can start Chromium, but only against a local test server on `127.0.0.1`. They are marked, and they never reach a real site.
- Required tests, at least:
  - Identity. No contact and no `From` header. httpx: the neutral User-Agent, never a browser User-Agent. curl_cffi: one fixed profile per group, and the User-Agent and client hints match its version. Browser: the fixed User-Agent matches the Chromium major version, and `navigator.userAgent` agrees with the client hints (local test page).
  - robots.txt hint. The weekly run never fetches robots.txt. A disallowed path is logged and still sent. `Crawl-delay` is a floor.
  - Delays and budgets per group, across hosts of the group and across runs. Dwell inside the delay. No second tab.
  - Retries, backoff, `Retry-After`, failure streak.
  - Breaker: each status, each signature, the 15 s wait for a challenge, the second challenge in a run, three `challenge_passed` runs in a week, a trip that stops all hosts of the group, two weeks in a row, the reset command.
  - Scheduler: a week spread evenly, a missed day, an interrupted run, groups in sequence, the night quota of browser groups, `run_on`.
  - Resource blocking (section 14.4) and the session time limit (14.6).
  - Raw file retention, metrics file written atomically.

### 12.1 Incident log

Each real request that the project sent by mistake, and each block by a site, gets one entry here. It stays here, also after the fix. A block also gets a report in `docs/incidents/`.

- 2026-12-07, metro.ca robots.txt. A test of the curl_cffi backend, not committed, built a client without its fake transport. It sent 3 to 6 real `GET https://www.metro.ca/robots.txt` requests from the workstation of the developer, over a VPN. No product page was requested. The breaker tripped in the test database only. Fixes: c9e085c (the Python socket and DNS guard), 6bf97bc (the guard on the curl_cffi session, and the tests without a network in the pre-commit hook). Review: `docs/reviews/m8-politeness.md`, S2.
- 2026-12-08, www.superc.ca, Cloudflare managed challenge (403, `cf-mitigated: challenge`) on a timer collect from srv1. The breaker opened the `metro` group for 2026-W50. Likely cause: 55 requests of the group in 3 hours, mostly manual `match search` and `match accept` commands, across local midnight. Rule changes: the hour cap and the 24-hour cap (2.2), timeouts across commands (8.1), the smaller discovery budget of `metro` and no repeated search (10.4). Report: `docs/incidents/2026-12-08-superc-challenge.md`.

## 13. Sources

### 13.1 Avril (HTTP)

- Group `avril`, host `avril.ca`. Behind Cloudflare, no challenge seen during research.
- Product pages `https://avril.ca/fr/<slug>-<sku>.html`, French only. Product URLs come from the sitemap `https://avril.ca/sitemaps/sitemap_ca_fr.xml`, at most once per 30 days.
- Never `/catalogsearch/`, even for discovery: the sitemap is enough.
- The robots.txt copy of 2026-12-06 gives no `Crawl-delay` for `*`. It gives 10 s to 30 s to named bots. The 45 s minimum is above that.
- Expected load: about 61 requests a week.

### 13.2 Statistics Canada (HTTP)

- Group `statcan`. Download the full table zip `https://www150.statcan.gc.ca/n1/tbl/csv/18100245-eng.zip` (about 1.7 MB), never one request per product or per vector.
- One task per ISO week, as a conditional request. The zip has an `ETag` and a `Last-Modified` (checked on 2026-12-06). So a full download happens about once a month, and a 304 the other weeks.
- Weekly is the right cadence: a release-date check costs the same request.
- Body limit: 10 MiB. robots.txt (2026-12-06) has `Crawl-delay: 2` for `*`.

### 13.3 Manual source (no network)

The manual CSV source sends no request.

### 13.4 Banners

Each banner source is enabled only after `probe` from its machine, with the results in `docs/research/server-probe.md`. The probe result chooses the backend: the lightest one that works, in this order: httpx, curl_cffi (3.4), browser (14). The probe of 2026-12-07 found that no banner needs a browser.

| Banner | Group | Backend | Notes |
|---|---|---|---|
| Maxi | `loblaw` | httpx, PC Express API (13.7) | Store 8662. |
| Provigo | `loblaw` | httpx, PC Express API (13.7) | Store 8807. Shares the `loblaw` budget with Maxi. |
| IGA | `sobeys` | httpx, Algolia API of iga.ca (13.8) | Two stores (from 8639, 8253, 8366). |
| Metro | `metro` | curl_cffi, HTML product pages (13.9) | Store 51. httpx gets a Cloudflare challenge. |
| Super C | `metro` | curl_cffi, HTML product pages (13.9) | Store 572. Shares the `metro` budget with Metro. |

The store of each banner is chosen in the configuration: the API `storeId`, the Algolia `storeId` filter, or the Metro store cookie (13.9). The collector must not change the store between runs.

The PC Express and Algolia keys are public keys from the sites' JavaScript, and they can change. A 401 or 403 trips the breaker (section 9). A person then reads the new key from the site and resets the breaker.

Not planned: Walmart and Flipp (the owner did not ask for them, and Walmart has strong bot protection). Costco and Adonis have no useful online shelf prices. Adding one of them needs an owner decision and an update of this section.

### 13.5 The probe command

`probe` checks, once, how a candidate site answers the machine.

- A person runs it by hand, at a terminal, with `sudo collect-prices-run probe`. It never runs from the timer.
- It uses the service database and obeys its breakers, delays and budgets.
- Without a site argument, it probes only the candidate sites that are not enabled sources.
- For each site: robots.txt (HTTP, stored as a hint), then one page. With `--browser`, the page is one browser navigation with the profile of the group. No retry.
- At least 60 s between two sites of the same group, and 10 s between groups.
- It stops at the first block signature for a group and records it. A challenge that does not clear on its own trips the breaker, as in the weekly run.
- At most once per 30 days per host (`--force` asks for a "yes").

### 13.6 Google Sheets API (export)

The export writes to the owner's own spreadsheet, with the owner's service account. It is an authenticated API with published quotas, so the site rules (delays, breaker, signatures) do not apply. These rules apply:

- The code lives in the `http` package. TLS checks stay on. Timeouts: 10 s to connect, 60 s to read.
- One export is at most 4 requests. It runs by hand, or from its own timer at most once per day.
- Quotas: 60 requests per minute per user, 300 per project. One export stays far below.
- Retry only 429, 500, 502, 503, 504 and network errors, at most 3 times, with `uniform(0, min(64, 2 ** attempt))` s of backoff, or at least `Retry-After`. When the wait is more than 64 s, stop the export. Never retry 400, 401, 403 or 404.
- The logs and errors never contain the key, the access token or an `Authorization` header.
- Log one line per call and one summary line. Write `collect_prices_last_export_timestamp_seconds` and `collect_prices_last_export_success`.

### 13.7 PC Express API (Maxi, Provigo)

The Maxi and Provigo websites read their prices from `api.pcexpress.ca`. The owner allows the collector to use this API. It is lighter for Loblaw than a browser: one small JSON answer instead of a full page.

- Base URL `https://api.pcexpress.ca/pcx-bff/api/v1`. Group `loblaw`.
- The API key (`x-apikey`) is the public key that the website's JavaScript sends. It goes in the configuration, not in the code, so a change of key is a configuration change. The logs never show it.
- Headers: the ones the website sends to the API (`x-apikey`, `Site-Banner`, `x-application-type: Web`, `x-loblaw-tenant-id`, `Business-User-Agent: PCXWEB`, `Accept-Language: fr`), plus the HTTP headers of section 3.2. Take the exact list from the website once, and keep it fixed.
- No `Authorization` header and no customer login. If the API asks for a login, the source uses the browser backend instead (after a person decides).
- One request per product per week: the product detail endpoint (`GET /products/{code}?lang=fr&date=<DDMMYYYY>&pickupType=STORE&storeId=<id>&banner=<banner>`). If an endpoint returns several product codes in one request, use it, with at most 20 products per request and the same delays. Each request counts as one in the budget.
- Never use the search endpoint in the weekly run. Search is for discovery only (10.1).
- Backend choice. The probe tries httpx with the neutral User-Agent, then curl_cffi (3.4). If the API refuses the server in the weekly run (403, a challenge), the breaker trips for the week. After that week, a person can switch the source to a heavier backend: curl_cffi, or "API through the browser" (the same API call made by `fetch()` inside a page of the banner's site, in the group's browser profile). The httpx backend must never send a browser User-Agent to the API (section 3.2).
- Expected load: see section 6.4.

### 13.8 IGA: the Algolia API of iga.ca

- `POST https://l0apusih50-dsn.algolia.net/1/indexes/*/queries`, group `sobeys`, httpx. The headers are the ones the page sends: `x-algolia-api-key`, `x-algolia-application-id`, `Origin: https://www.iga.ca`, `Referer: https://www.iga.ca/`, plus the headers of section 3.2. The key goes in the configuration.
- Weekly prices: one request per store per batch of at most 20 products, with a filter on the product numbers (`storeId:<n> AND (articleNumber:<a> OR ...)`) and `hitsPerPage` equal to the batch size. One request can hold several queries. It still counts as one request.
- The www.iga.ca pages and `/api/...` routes are behind Akamai. The weekly run never calls them. Listing the store ids was a one-time research step.
- Product numbers (`articleNumber`) are the same for all IGA stores. So discovery searches once per banner, not once per store.

### 13.9 Metro and Super C (curl_cffi)

- Group `metro`, hosts `www.metro.ca` and `www.superc.ca`, backend curl_cffi with one fixed profile for the group (3.4), and one persistent cookie jar file per group. The jar keys each cookie by domain, so curl sends each cookie only to its own host.
- One `GET` of the product page per product per week. The price is in the initial HTML. No search page in the weekly run.
- Store. The store lives in the session cookies. Each product page shows `var userStoreId`. If it is the configured store, go on. If not, the collector sets the store once: one page `GET` for the CSRF values, then `POST /stores/my-store/<id>` (form `userConfirmation=true&lang=fr`, with `X-Requested-With`, `Origin`, `Referer` and the CSRF header, as the site's own script sends them). Then it reads the product page again. If the store is still wrong, stop the source for the run and record an incident. Do not set the store at every run: the cookie jar keeps it.
- The curl_cffi backend sends `Origin`, `Referer` and `X-Requested-With` only on this store `POST`.
- httpx gets a Cloudflare challenge on these sites. A challenge on curl_cffi trips the breaker for the week (3.4, 9.4).

## 14. Browser backend

The browser backend drives Chromium through Playwright. It reads the pages of the banners that block a plain HTTP client. It must look like one person on one computer: the same browser every week, one page at a time, slowly.

### 14.1 Browser and mode

- Chromium from the Playwright version pinned in `uv.lock`. The same version on every host.
- Headless mode: the "new" headless mode of Chromium (the full browser, `channel="chromium"`), not the old headless shell. The mode is fixed per group in the configuration. Only a person changes it, never the code in reply to a block (section 7).
- Update Playwright (and so Chromium) at least every 3 months. A Chrome version more than about 6 months old is itself a bot signal. Each update is a commit that the good-citizen agent reviews.

### 14.2 One persistent profile per group

- Each site group has its own persistent browser profile: `<StateDirectory>/browser/<group>/`, mode `0700`, owned by the service user. Use `launch_persistent_context`.
- The profile keeps cookies, local storage and the HTTP cache from run to run, like a regular visitor's browser. The store choice and the cookie-consent answer live there.
- Two groups never share a profile. A profile never moves between machines.
- The collector must not delete or reset a profile, and must not delete its cookies. A new, empty profile looks like a new visitor. After a block that is evasion (section 7). Only a person resets a profile, with `collect-prices browser reset <group>`, after the breaker period. The command asks for a "yes" and records an incident.
- The HTTP cache of a profile is limited to 200 MiB (`--disk-cache-size`). If a profile grows over 500 MiB, the collector logs a warning. A person can then clear the cache, never the cookies.

### 14.3 A stable, realistic identity

- One User-Agent per machine, fixed: the reduced Chrome User-Agent of the installed Chromium version, `Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/<major>.0.0.0 Safari/537.36`. Chrome sends `X11; Linux x86_64` on all Linux machines, so this string is right on pi1 too. The only change from the default is that it says `Chrome`, not `HeadlessChrome`.
- The User-Agent and the client hints (`sec-ch-ua`, `navigator.userAgentData`) must agree, and must name the same major version as the running browser. A test checks it at startup against a local page. If they do not agree, the browser backend refuses to run.
- Fixed values, the same every run: viewport 1366 x 768, locale `fr-CA`, time zone `America/Montreal` (it matches the IP address), `Accept-Language: fr-CA,fr;q=0.9`.
- Nothing else changes: no random fonts, canvas, WebGL, screen sizes or plugins. A browser that changes every week looks stranger than one that never changes.

### 14.4 Human-like pacing and load

- One tab. The collector opens one page, waits for it, reads it, then waits before the next one. It never opens a second page or a popup on purpose. If the site opens one, the collector closes it.
- A session starts with the home page of the banner, once per run. A person does not jump straight to a product page from nowhere every time. The home page counts in the budget.
- Then each product page by its URL, like a bookmark. No clicks through categories and no search.
- After each page loads, the collector waits for the price element (at most the navigation time). Then it dwells 8 s to 25 s. Then it waits for the rest of the delay (section 2.3). When the price only loads on scroll, the collector can scroll once. There are no fake mouse movements or key presses.
- A cookie-consent or store-choice dialog can be answered once, by a click, like a person. The answer stays in the profile.
- Resource blocking. To reduce the load on the site, the browser blocks images, media (audio, video) and web fonts with `page.route`. It never blocks the site's HTML, scripts, styles or API calls. The bot filters run in those scripts, and blocking them is evasion. If the probe of a group shows that image blocking causes challenges, the group's configuration turns image blocking off.
- No prefetch of other pages, no service worker tricks, no downloads.

### 14.5 Reading the answer

- The status of the main document follows section 8.1.
- After the load, the collector checks the page against section 9.2: title, URL, and the vendor elements. Examples: `#challenge-form`, `#sec-if-cpt-container`, an iframe from `captcha-delivery.com` or `challenges.cloudflare.com` without product content.
- A challenge follows section 9.4.
- A page without the expected price element counts as "unparsable" (section 9.1).

### 14.6 Resource and time limits

The machines are small (`pi` and pi1 are Raspberry Pi 4 computers, 1.8 GB of memory). Today no banner uses the browser (13.4). If one ever does, the browser must never make the host slow for its other work.

- The collect service has these limits (set by the Ansible role, per machine):

| Limit | `pi` and pi1 | srv1 |
|---|---|---|
| `MemoryHigh` / `MemoryMax` | 1.2 GiB / 1.5 GiB | 2 GiB / 2.5 GiB |
| `CPUQuota` | 100 % (one core) | 100 % |
| `TasksMax` | 1024 | 1024 |
| `Nice` | 10 | 10 |
| `IOSchedulingClass` | idle | idle |

- One browser session per group per run, at most 45 min. At the limit, the collector closes the browser, leaves the remaining tasks `pending`, and logs an `ERROR`.
- The browser always closes at the end of a group's session, also after an error (a `finally` block). systemd stops the whole control group at the end of the run (`KillMode=control-group`), so no Chromium process survives.
- The Chromium sandbox stays on. Never `--no-sandbox`. The service unit must allow the user namespaces that the sandbox needs.
- Disk: the profiles (section 14.2) and the raw files (section 10.3) are the only browser files. Both are bounded.

## 15. Review checklist

The good-citizen agent applies this list to each commit that changes the network code, the browser code, the scheduler, the network configuration, a source adapter, or the deployment units.

- [ ] Only the `http` and `browser` modules send requests or start a browser. No `time.sleep` or clock reads for network decisions elsewhere.
- [ ] HTTP client: `trust_env=False`, TLS checks on, at most 5 redirects, the timeouts of section 2.
- [ ] No contact, no `From`. httpx: the neutral User-Agent only. curl_cffi: one fixed Chrome profile per group, its own headers, User-Agent and client hints of the same version, a persistent cookie jar. Browser: the fixed Chrome User-Agent of the installed version, in agreement with the client hints.
- [ ] The weekly run never fetches robots.txt. robots.txt hints are logged, `Crawl-delay` is a floor.
- [ ] Budgets, delays and breakers are per site group, read from the database, across runs. Retries, redirects and the home page count.
- [ ] One request, one browser, one tab at a time. Groups run one after the other. Dwell time inside the delay.
- [ ] Each group runs on one machine (`run_on`). Network commands use the service database through `collect-prices-run`.
- [ ] Hard limits refuse unsafe configuration values.
- [ ] Retries only on the transient cases of 8.1. Backoff and `Retry-After` as in 8.2 and 8.3. No retry on 403 or 429. 3 failures in a row stop the group.
- [ ] A crash or `SIGTERM` never loses a request, and never leaves a browser running.
- [ ] The breaker trips as in section 9, stops the whole group for the week, and records an incident. Challenges follow 9.4: a 15 s wait without input, then stop. A second challenge in a run stops.
- [ ] Nothing from section 7: no proxy, no CAPTCHA solving, no stealth plugin, no random fingerprint, no TLS impersonation, no profile reset after a block, no change of setup in reply to a block.
- [ ] One persistent profile per group, `0700`, never reset by the code.
- [ ] The browser blocks images, media and fonts only. Scripts and API calls of the site are never blocked.
- [ ] The scheduler uses the quota formula of 6.2, random task order, safe recovery, the night limit for browser groups. No "collect all now" path.
- [ ] One request or navigation per product per week (or one per batch of 20 for the APIs). No search in the weekly run. Discovery searches stay inside the discovery budget of 10.4 and the daily cap per group. Conditional requests on the HTTP backend.
- [ ] PC Express: API key from the configuration and never in logs, no login, one request per product (or a batch of at most 20), no search in the weekly run.
- [ ] Browser resource limits and the 45 min session limit are in the units and the code. The Chromium sandbox is on.
- [ ] Raw files and profiles are bounded.
- [ ] Logs and metrics as in section 11. No secret, cookie or API key in logs.
- [ ] Google Sheets calls follow section 13.6.
- [ ] A banner is enabled only after its probe, with the backend that the probe chose.
- [ ] New behavior has tests with the fake clock, sleep, random generator, transport and browser driver. No test reaches a real site, and the conftest guard of section 12 is in place.
- [ ] The timer and service units match sections 6.1 and 14.6 (`TimeoutStartSec=3h`).
- [ ] If the commit changes a rule, it updates this file in the same commit.
