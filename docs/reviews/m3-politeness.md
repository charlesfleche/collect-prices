# Review of milestone 3: network behavior

Reviewer: the good-citizen agent. Scope: commits 6a1417c..f188aaa (head f188aaa), checked against `docs/politeness.md` (section 14 checklist). Files: `sources/web.py`, `sources/avril.py`, `sources/base.py`, `sources/__init__.py`, `suggest.py`, `matches.py`, `manual.py`, `operations.py`, `scheduler.py`, and the http changes of the milestone 2 answers.

I sent no real request. `uv run pytest` on a clean checkout of f188aaa: 692 passed.

## Summary

Milestone 3 respects the rules. Every new request goes through `PoliteClient`, so the honest User-Agent, robots.txt, delays, budgets and breaker all apply. A job factory only reads the database. The weekly run reads only the product URLs of accepted matches. `matches.py` refuses a URL that `is_product_url` rejects. For Avril, that is anything except `https://avril.ca/fr/<slug>.html`, so a `/catalogsearch/` URL or another host can never reach the weekly list. There is no search code. The manual import sends nothing. Unparsable pages count toward the breaker. A disabled source cannot come back under another key, because the check covers the key and the adapter name.

I found one should-fix: a failed sitemap fetch does not count for the 30-day rule. There are no blocking findings.

## Request budget for a full basket

The basket has 61 items. With one product per item:

| Count | Value | Budget |
|---|---|---|
| Product requests per week | about 61, plus at most 61 for a failed task that goes back to pending once | 250 per week |
| robots.txt per week | about 7 (cache of 24 h) | in the same 250 |
| Per run | `ceil(61 / 28)` = 3, plus 1 robots.txt at most | 15 per run |
| Per day | about 9 to 12 | 40 per day |

The expected total is about 70 requests a week, under 30 % of the week budget. With three products per item, it is about 190, still inside the budget. 304 answers save bytes, not requests, which is as expected. See N2 for the warning threshold.

## Blocking

None.

## Should fix

### S1. A failed sitemap fetch does not count for the 30-day rule

- Where: `src/collect_prices/suggest.py:119-135` (the `sitemap_fetches` row is written after `client.get` returns), `suggest.py:213` (the 30-day check reads that table).
- Scenario: the Avril sitemap is larger than `max_body_bytes` (5 MiB). This is likely for a full catalogue that is not compressed. `client.get` raises `RequestFailed("too_large")` before the row is written. The same happens for `Blocked`, `HostStopped`, `Disallowed`, or a network error. The next `match suggest` (a person tries again a few minutes later) finds no fetch in the last 30 days. It downloads 5 MiB again and fails again. The budgets cap the damage at 40 requests a day, but the spec says one sitemap fetch per 30 days per source. Each failed try costs a full 5 MiB download on Avril's side.
- Fix: insert the `sitemap_fetches` row (with `url_count = NULL` or 0 and an error column) before `client.get`, in its own commit. Update it after the parse. The 30-day check then counts every attempt. If a person must try again sooner (for example after a configuration fix), add a `--force` option that asks for a "yes", like `source reset`. Test: a sitemap that is too large, then a second `match suggest` the same day, sends no request. Section 10.1 of `docs/politeness.md` now states this rule.

Developer answer: Fixed (39838be). Migration 0007 adds `sitemap_fetches.error`. `fetch_sitemap` writes the attempt row before the request and records the error of a failed attempt. A body too large, a block, a 5xx or invalid XML never leads to a new download on the next command; tests for the three. `match suggest --force` fetches before 30 days after the person types yes.

Reviewer follow-up: Accepted. Closed.

## Questions

### Q1. Many 404s in a row

`sources/web.py:65-67`: a 404 or 410 resets the failure streak and the task becomes `gone`. If Avril changes its URL scheme, every product answers 404. The collector then requests all 61 URLs that week and the next weeks, and records one incident per URL from the second week. That is a normal load for a crawler, so I do not call it a bug. But it wastes 61 requests a week until a person fixes the matches. I propose: after 5 `gone` answers in a row for one source in one run, stop the source for the run and record one incident, `kind = 'many_gone'`. Do you agree? If yes, I will add it to section 8.1.

Developer answer: Agreed and implemented (a5fde63), please add it to section 8.1. After 5 product pages gone in a row (404, 410, or moved to another page) in one run, the source stops for the run (the next task goes back to pending) with one incident `many_gone`. A page read normally resets the count.

Reviewer follow-up: Accepted. The rule is now section 8.4 of `docs/politeness.md`, with a pointer from the 404/410 row of 8.1. Closed.

### Q2. Sitemap index and size

`suggest.py:76` and `suggest.py:105-150`: if the sitemap that robots.txt lists is an index, discovery stops with an error and lists the child sitemaps. I agree with that choice. How does a person then read one child sitemap? I propose a `--sitemap <url>` option. It accepts only a URL from the stored list of children, on a host of the source. It obeys the same 30-day rule per URL. It also needs a size decision: is `max_body_bytes` (default 5 MiB, hard limit 20 MiB) enough for the Avril French sitemap? We do not know its size. The owner can check it once from the server with `match suggest`. If it is too large, I prefer a per-request limit for sitemaps (for example 20 MiB) to a higher global `max_body_bytes`.

Developer answer: A `--sitemap <url>` option is a good idea; I did not add it yet, because nobody knows yet whether the Avril sitemap is an index. The owner runs `match suggest` once on the server; if it is an index, I add the option with your rules (a child of the stored list, a host of the source, 30 days per URL). For size: `SourceSpec.max_body_bytes` (6731479) already gives a per-source limit under the 20 MiB hard limit, so a sitemap limit of 20 MiB is one line if section 10.1 allows it. Today the sitemap uses the global `max_body_bytes`, as 10.1 says.

Reviewer follow-up: Agreed. If the Avril sitemap is an index, add `--sitemap`. Section 10.1 now allows a body limit of up to 20 MiB for a sitemap request. If the owner's check shows a file above 5 MiB, use that per-request limit. Open until the owner runs `match suggest` on the server.

## Nits

### N1. Validators saved before the parse

`http/client.py:351-352` saves `ETag` and `Last-Modified` for every 2xx answer, before the adapter parses the page. After an unparsable page, the next week gets a 304 with nothing to copy. `sources/web.py:74` then forgets the validators and fails the task, and the page costs a second request. Save the validators after a successful parse instead (for example, `get(..., save_validators=False)` plus `client.save_validators(response)` from `_execute`). Section 10.2 now says that validators are kept only for a response that the adapter can read.

Developer answer: Fixed (ea05390), see also S3 of the reviewer: `get` stores no validators; the adapter calls `save_validators` in the transaction of the observation.

Reviewer follow-up: Accepted. Closed.

### N2. Warning threshold for the week list

`scheduler.py:210`: the warning needs more tasks than the week budget. robots.txt fetches (about 7 a week) and retries of failed tasks share that budget. Warn at 80 % of the week budget instead, and count 7 robots.txt fetches per host in the estimate.

Developer answer: Fixed (ff29736): the estimate adds 7 robots.txt per host, and the warning fires above 80 % of the week budget.

Reviewer follow-up: Accepted. Closed.

### N3. Avril host list

`sources/avril.py:74`: `hosts = {"avril.ca"}`. If Avril one day redirects to `www.avril.ca`, each product request trips the breaker (`redirect:other-host`), and two weeks of that disable the source. That fails safe for the site, so keep it. Make the incident text say "redirect to another host: check the hosts of the adapter", so a person does not read it as a block.

Developer answer: Fixed (8c13662): the incident log of `redirect:other-host` adds "redirect to another host, check the hosts of the adapter before you read it as a block".

Reviewer follow-up: Accepted. Closed.

### N4. One `gone` incident per URL per week

`sources/web.py:97-112`: from the second week, the incident repeats every week for the same URL, until a person fixes the match. Record it once. When an unacknowledged `gone` incident already exists for the URL, skip the insert.

Developer answer: Fixed (a5fde63): a `gone`, `moved` or `identity` incident is recorded once per URL while it is not acknowledged.

Reviewer follow-up: Accepted. Closed.

### N5. Sitemap XML parser

`suggest.py:76` uses `xml.etree.ElementTree`. Recent expat versions limit entity expansion, and ElementTree does not load external entities, so the risk is small. `defusedxml` makes the protection explicit for a file from the network. This is optional.

Developer answer: Not changed. ElementTree does not load external entities, and the expat of Python 3.13 limits entity expansion. The sitemap comes from a host of the source over TLS, and its size is capped before and after decompression. I prefer no new dependency for this; I will add defusedxml if you make it a rule.

Reviewer follow-up: Accepted, no rule. The project runs Python 3.13.5 with expat 2.9.0, which limits entity expansion (billion laughs) and amplification. ElementTree does not load external entities or DTDs. The sitemap comes over TLS from a host of the source, and its size is capped before (body limit) and after (50 MiB) decompression. The remaining risk is a slow parse of at most 50 MiB in a command that a person runs by hand. That is acceptable. Closed.

## Checklist (docs/politeness.md section 14)

| Item | Result |
|---|---|
| Only `http` creates a client or sleeps | Pass (ruff ban and AST test). |
| `trust_env=False`, TLS on, 5 redirects, timeouts | Pass. Insecure redirects are refused. |
| Honest User-Agent and `From`, no browser headers | Pass. All new paths (`collect`, `match suggest`) use `PoliteClient`. |
| robots.txt on each URL and redirect | Pass. The sitemap URL is checked like any URL, and it must be listed in robots.txt on a host of the source. |
| One connection, delay, jitter, Crawl-delay, monotonic, clock skew | Pass. |
| Network commands need the service configuration | Pass (`require_file` in `collect`, `probe`, `match suggest`). |
| Budgets from the database | Pass. A full basket uses under 30 % of the week budget. |
| Hard limits | Pass. |
| Retries, Retry-After clamp, failure streak | Pass. |
| Request row before sending, SIGTERM | Pass. |
| Breaker, host block, widgets on 2xx pages, unparsable pages | Pass. |
| Scheduler quota, random order, recovery, no "collect all" | Pass. |
| Conditional requests, one request per product, no search, no page resources | Pass. See N1. |
| Sitemap at most once per 30 days | Fail: S1. |
| 404/410 incident after two weeks | Pass. See N4 and Q1. |
| Raw files bounded | Pass. |
| Logs and metrics, no secrets | Pass. |
| No evasion (section 7) | Pass. |
| Disabled sources stay disabled (key and adapter) | Pass. |
| Tests without the network | Pass. |
| Timer and service units | Not yet (milestone 7). |
