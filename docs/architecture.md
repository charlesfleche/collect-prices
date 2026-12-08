# Architecture and decisions

The orchestrator wrote this document after the two research reports in `docs/research/`. The developer implements it. The reviewer and the good-citizen agent can challenge it. If a decision changes, the agent that changes it updates this file in the same commit.

## Decisions taken without the owner

At the start of the project, the owner was away. The orchestrator took these decisions. After the owner answers the questions in `docs/owner-questions.md`, each decision can change.

1. The reference basket is Health Canada's 2019 National Nutritious Food Basket, in `src/collect_prices/data/reference/nnfb_2019_basket.csv`. Statistics Canada table 18-10-0245-01 is the benchmark.
2. The collector never gets around a technical protection. It obeys robots.txt. It does not use a headless browser to pass a Cloudflare or Akamai challenge. It does not fake a browser User-Agent. If a site refuses the server, the source stays disabled until the owner decides.
3. The first automatic source is Avril, because it is the only nearby store that answered a plain client and that robots.txt allows.
4. A manual source lets a person enter shelf prices from a CSV file. It covers Le Détour, Adonis, Rachelle-Béry, Costco and the check of online prices against shelf prices.
5. A `probe` command sends one polite request per candidate site from the server. Its result decides which other adapters the team writes. The research requests went out through a data-centre network, so the result from the server can be different.
6. Flipp, the PC Express API and Walmart search are not implemented, because their terms or their robots.txt forbid the access.

## Components

The code is a Python package, `collect_prices`, in a `src/` layout, with one command line tool, `collect-prices`.

| Component | Role |
|---|---|
| `config` | Reads a TOML configuration file: database path, enabled sources, store identifiers, rate limits, Google Sheet identifier. |
| `db` | SQLite schema and migrations (a `schema_version` table and numbered SQL steps). |
| `basket` | Loads the reference basket CSV into the database. |
| `units` | Parses sizes such as "4 L", "12 x 355 ml", "1.36 kg", "dozen". Converts quantities and computes the price per normalization unit. |
| `http` | The only way for code to reach the network. Owned by the good-citizen agent's rules in `docs/politeness.md`. |
| `scheduler` | Spreads the weekly work over the week. Keeps its state in the database, so a stopped run continues at the next run. |
| `sources` | One module per source, with a common interface and a registry. A new source is one new module plus one configuration entry. |
| `matching` | Links each basket item to one or more products of each source. `match suggest` proposes candidates from the sitemap that robots.txt lists, and from the children of a sitemap index (one level, at most 10, each child one request), not from the site search. The next fetch waits 30 days after a successful parse and 7 days after a failure, with no override (politeness 10.1 as amended after smoke test 1, B7: the Avril sitemap is an index of 2 sitemaps, and the old rule locked a failed attempt for 30 days). `match search` proposes candidates from the site's own search (10.4). The accepted matches live in the database: `match accept`, `match reject` and `match remove` change them, and `match export` writes them as CSV files for version control. A source loads `src/collect_prices/data/matches/<source>.csv` once, as a seed that only adds matches (`sources.matches_seeded_at`). Decision changed in milestone 8 (review m8 S4): the file was loaded at each run, so each correction needed a build and a deployment, and about 480 matches to accept made that too slow. A manual source gets its matches from `import-manual`, and `collect` ignores a matches file for it. A removed match is not deleted: it gets a `removed_at` time, so its past readings keep their basket item. |
| `benchmark` | Imports the Statistics Canada Quebec series for the basket items. |
| `export` | CSV files, an Excel workbook (openpyxl), and an update of a Google Sheet (Google service account). Each export holds the four tables of `dataset`: latest prices, observation history, weekly basket cost and benchmark. openpyxl and the Google libraries are optional dependencies (extras `xlsx` and `gsheet`), so the base install stays light. The Google client is in the `http` package, the only package that uses the network. |
| `report` | Standalone HTML pages with inline SVG and no JavaScript library: basket cost per store, price per normalized unit per item, evolution over time, comparison with the StatCan benchmark. |

## Data model

- `sources`: a banner and a store (name, address, the identifier the website uses). One source is one store and one configuration key. The manual source is not one source: each store that a person visits has its own key (for example `[sources.adonis_verdun]` with `adapter = "manual"`), and the manual CSV has a `source` column with that key. So a product id is unique per store, and the reports compare stores, not input methods. The developer decided this after the review of milestone 1 (question Q2).
- `basket_items`: the rows of the reference basket.
- `products`: a product of one source (source product id, name, brand, size text, parsed quantity and unit, URL).
- `item_matches`: basket item to product, with a confidence and the person who accepted it. A match is active from `active_from` (empty: since the start) to `removed_at` (empty: still active). An observation belongs to the items whose match was active at the observation time. The weekly run reads the active matches only.
- `runs`: each collector run, with start, end, counts and errors.
- `observations`: one price reading. It holds the shelf price, the regular price, a sale flag, and the unit price as the store shows it. It also holds the normalized price that the collector computes, the observation time, and the run. It also keeps the size of the product at the time of the reading, so a smaller package with the same product id (shrinkflation) shows in the reports. It keeps the raw texts of the shelf price and of the unit price, so a parser fix can read them again. A `not_modified` flag marks a reading that the collector copied after an HTTP 304 answer.
  - Money is in integer cents, except the unit price as the store shows it. That value is an exact decimal string, because "0,6 ¢/g" has no exact value in cents.
  - A multi-buy offer ("2/5,00 $") is not a shelf price. The collector stores the single-item price in `shelf_price_cents` and the offer in `multibuy_count`, `multibuy_total_cents` and `multibuy_text`. The reports choose which price to use, and they show the rule they apply. If a store shows only the offer, the adapter skips the product. It does not guess a single price.
  - A product has at most one reading for each observation time, not one for each run. So one manual import can hold several shop visits.
- `benchmark_prices`: StatCan product, geography, month, price.

The database keeps every observation. Reports and exports compute from it, so a change in normalization rules does not need a new collection.

## From observations to prices

The exports (milestone 5) and the reports (milestone 6) compute their tables in one module, `dataset`. So both show the same numbers. The developer took these decisions in milestone 5. The orchestrator gave the main rule (the cheapest normalized price among the matches of the week). After the review of milestones 4 and 5 (`docs/reviews/m4-m5.md`), the orchestrator decided the coverage rule, the index and the StatCan months.

- Period. The basket cost uses one ISO week (Montreal time). The latest price of an item at a store uses the latest week in which the store has a reading for that item. A product seen weeks ago but not since does not count, because it can be gone from the shelf.
- One price per store and item. A basket item can have several matched products at one store, for example two brands of milk. For each product, the latest reading of the period counts. Only the readings with a price per normalization unit compete. Among them, the `exact` matches come first: an `approx` match (a close substitute) counts only if no exact match has such a reading in the period. Then the lowest price per normalization unit wins. If no reading has a size, the lowest shelf price is shown, `exact` first, without a cost. The tables show which product it was.
- Shelf price. The price is the shelf price, a sale price included, because that is what a shopper pays that week. The tables show the sale flag and the regular price. A multi-buy offer is shown beside the price but never replaces it.
- A reading without a size has no price per normalization unit. The latest prices show it with the reason ("no size", "size not in kg"), but it does not enter a basket cost. A product sold by the piece ("ch.", "un.", "each", "(unité)") has a size of 1 unit, and the manual template fills "1 un." for an item priced per unit.
- Item cost. The cost of an item is its price per normalization unit times its reference quantity. For example, `milk_2pct` costs the price per L times 4.
- Coverage. The coverage of a store in a week is the number of items it prices divided by the number of active basket items. A store is compared that week only if its coverage is at least `report.min_coverage` (default 0.7). Before this rule, one manual price at one store shrank the comparable basket of all the stores to one item.
- Comparable basket. In a week, the comparable basket holds the items that have a cost at every compared store. The comparable cost of each compared store sums those items only. A store below the threshold is shown apart, with its partial cost and its number of items, and is never ranked. The tables also show the cost of all the priced items of each store. So a store with fewer items never looks cheaper only because items are missing.
- Evolution. The reports do not draw the comparable cost over time, because its set of items changes from week to week. They draw a fixed-base price index per store (a Jevons index). The base week of a store is its first week with a coverage of at least `report.min_coverage`, and its value is 100. Each later week, the index is 100 times the geometric mean of the price relatives (price per unit this week divided by price per unit in the base week) of the items priced in both weeks. An item that is missing for some weeks is compared with the base again when it comes back, so a gap does not bias the index. A week with fewer than `report.min_index_items` (default 10) such items has no point. When fewer than half of the base items remain, the base moves to that week, at the value of that week, and the page says so. The current week is not drawn until it is complete, and the page draws the last 52 weeks. The milestone 6 version was a chained index (each week against the previous week). The review of milestone 6 (S1) showed that one missing week of one item biased it for ever, so the orchestrator chose the fixed base.
- Weights. The items of the index have the same weight. The reference quantities of some items are our guesses, so weights from them would look precise without being so. The index therefore says how prices changed on average, not how the cost of the basket changed, and the chart is named "Price index". Statistics Canada uses the same geometric mean inside its elementary aggregates, and weights above them.
- Product changes. The price of an item at a store can come from another product from one week to the next, for example a substitute when the usual product is missing. The index compares prices per unit, so such a change counts as a price change. The data quality page lists these changes for the last 8 weeks.
- Weeks on the basket page. The basket page shows the last complete ISO week. The current week is "in progress": the collector spreads its readings over the week, so early in a week no store reaches the coverage threshold. If fewer than two stores reach it, the page says plainly that there is no ranking.
- Old prices. On the items page, a price older than `report.max_age_days` (default 21) is grey, shows its date, and never competes for "lowest". A store that a person visited months ago never looks cheapest because of an old price.
- Products sold by the piece. A lettuce has no size on a page. For an item priced per unit, a reading without a size counts as 1 unit if the item is in `report.sold_by_the_piece` (default: the five fresh items priced per unit), or if the store shows its unit price per unit. Otherwise the reading keeps the reason "no size".
- Benchmark. The StatCan price is converted to a price per normalization unit with the StatCan size of the product, then to an item cost in the same way. The STATUS flag of StatCan ("E": use with caution) is kept beside the price.
- StatCan months. Our price of month M is the mean of our weekly prices per unit of the weeks whose Thursday falls in M (the ISO rule: each week belongs to one month). The `benchmark_comparison` table puts it beside the StatCan Quebec price of M. StatCan publishes about two months late, so the recent months have an empty StatCan cell. The charts draw StatCan as a step line: one level per month.

## Reference data

Two baskets. `nnfb_2019_basket.csv` is the Montreal Nutritious Food Basket as published (61 items), and it stays unchanged. `extra_basket.csv` holds the items that the owner added (22 items, for example 2 L milk and cheddar), with the same columns. Each item has the `basket` of its file (`nnfb` or `extra`, migration 0009). `load-basket` loads both files in one transaction. An item id is in one file only, and only the items of the loaded files can be deactivated. The NNFB is the main comparison (`basket_weekly`, the first section of the basket page). The extended basket, both files, is a second view (`basket_weekly_extended`), and the price index uses it. The manual template, `match suggest` and the matches files cover the active items of both baskets.

The reference CSV files (the basket, the StatCan product list, and later the accepted matches) live in `src/collect_prices/data/` and ship in the package. The code reads them with `importlib.resources`, so the deployed service needs no copy step. A configuration key (for example `paths.basket_csv`) can point to another file. The developer chose this after the review of milestone 1 (finding S5).

## Weekly spread

A systemd timer starts the collector several times a day at random times. At each start, the scheduler computes the work that is still due for the current ISO week. It does a share of that work in proportion to the time left in the week. Each host has a request budget per run and per day, and a minimum delay with random jitter between two requests. All values come from the configuration, with safe defaults from `docs/politeness.md`.

The task list of a week follows the accepted matches. At each run, a new match joins the list, and the pending task of a removed match becomes `skipped`. The quota of each run is computed again from the pending tasks. So a match that a person accepts on Tuesday is read in the same week. Tasks that already ran this week do not run again.

The planned timer starts (`schedule.timer_starts`) and the `OnCalendar=` lines of the timer unit are the same data. In milestone 7, one Ansible variable writes both files, so they cannot differ. The program does not read the timer unit: it cannot run `systemctl` (no external program outside the `http` module, and the service runs as a `DynamicUser`).

## Deployment

The draft Ansible role is in `deploy/ansible/collect_prices/`. It follows the `slack_metrics` role of the owner's `ansible-automation` repository. The owner copies the role into that repository and tests it with Molecule. `deploy/systemd/` holds the units rendered with the role defaults, and a test keeps them equal to the templates.

Packaging. The server builds nothing. Debian 13 has no uv package, and the server cannot read the private GitHub repository. So the owner runs `deploy/build.sh` on a machine with uv. It writes the wheel of the application and `requirements.txt`, which `uv export` writes from `uv.lock` with a hash for each file. The role copies both to `/opt/collect-prices/dist/`, makes a venv in `/opt/collect-prices/venv` with the `python3-venv` package of Debian, and installs the requirements with `pip --require-hashes`, then the wheel. So the server runs the exact versions of `uv.lock`. The wheel contains the reference data, the migrations and the seed matches files. A change of matches needs no build: the `match` commands change the database (review m8 S4).

Units:

- `collect-prices-collect.timer` and `.service`: the timer of `docs/politeness.md` section 6.1. The same role variable writes the `OnCalendar=` lines and `[schedule] timer_starts`. The service limits a run to 3 hours with `TimeoutStartSec=3h`. Section 6.1 asks for `RuntimeMaxSec=3h`, but systemd ignores `RuntimeMaxSec` for a `Type=oneshot` service (`systemd-analyze verify` says so), because a oneshot runs in its start phase.
- `collect-prices-export.timer` and `.service`: once a day at 03:41. It writes the HTML report and the xlsx file, publishes them for Caddy, then exports to the Google Sheet if one is configured. It is separate from the collection, so a Google failure never stops a collect run.
- `collect-prices-setup.service`: `init-db` and `load-basket`. Ansible starts it after each install or change. It sends no request.

All the services run as the same `DynamicUser` (`User=collect-prices`), with `StateDirectory=collect-prices` (`/var/lib/collect-prices`) and a read-only view of the system. The Google key comes through `LoadCredential`. The services cannot write the textfile directory of node_exporter or `/var/www`. So the program writes its metrics in the state directory, and the root script `collect-prices-publish` moves them, from an `ExecStopPost=+` line that also runs after a failure. The same script copies the report for Caddy.

The role targets srv1 (x86_64) or pi1 (arm64). Only one host collects at a time (`collect_prices_timers_enabled`), because each host keeps its own database, request log and budgets. The collect service has the limits of `docs/politeness.md` 14.6 for its host (`MemoryHigh`, `MemoryMax`, `CPUQuota`, `TasksMax`, `Nice`, idle I/O, `KillMode=control-group`) and 3 hours in all cases. A browser backend can come later: `collect_prices_browser_enabled` installs Chromium and lifts the namespace and system call filters that the Chromium sandbox needs. The sandbox stays on. Every service and `collect-prices-run` set `HOME` to the state directory, so the browser profiles go to `<state_dir>/browser/<company>/`.

Root and the service user (review of milestone 7, B1 and B2). Root never opens the database: SQLite would leave WAL files that root owns, and the service could not write any more. People read the database with `collect-prices query`, and restore it with `collect-prices restore`, both through `collect-prices-run`. The root script `collect-prices-publish` never runs `chown` or `chmod` on a path that the service controls. It first moves or copies each file, without following links, into a directory that only root can write, and deletes there anything that is not a regular file.

Upgrades (review of milestone 7, S1). The role stops the timers and waits until no service runs, then installs and migrates, then starts the timers again. It never stops a run. `init-db` takes the process lock, and a migration reads the schema version again under its write lock, so two processes never apply the same migration.

Backups (review of milestone 7, S2). The export service first runs `collect-prices backup`, which writes a checked copy of the database with `Connection.backup` to `<state_dir>/backup/`, the latest copy only. A file backup of that copy is safe. The role does not wire it into a backup tool: each host does it in its own repository.

Target change (2026-12-06). The owner moves production to the home infrastructure repository (host `pi`, Raspberry Pi OS trixie, where pi1 is an nspawn container), not `ansible-automation`. That repository installs Python tools with uv from apt, runs services as a system user with its home in `/var/lib/<name>`, and serves sites with Caddy. The role for it comes after milestone 8. Until then, `deploy/` stays generic, and the reports stay on the host.

In development (`deployment_is_dev`), the configuration keeps only the manual sources enabled, and the export service has no Google step. So Molecule sends no request to a store, to StatCan or to Google.
## Milestone 8: backends, site groups and the banners

Site groups (docs/politeness.md 2.1). Budgets, delays, not_before and breaker blocks count per company: `loblaw` (Maxi, Provigo, the PC Express API), `metro` (Metro, Super C), `sobeys` (IGA and its Algolia host), `avril`, `statcan`. The table is `http/groups.py`; `group_state` holds the per-group state, and `http_requests.site_group` the request log. `http_requests.method` (migration 0015) records GET or POST, because the searches and the Metro store change are POST requests (smoke test 1, B6). robots.txt stays per host. A trip of one source raises `Blocked` for every source of its group.

Unreadable pages (smoke test 1, B4 and B5). A page or answer that the adapter cannot read raises `Unreadable`. Its task fails at once for the rest of the ISO week, instead of going back to pending once like the other failures: the same page would not parse a few hours later, and each new try costs requests and moves the source closer to the breaker. The client opens one `unparsable` incident per URL, with the saved raw body, so the quality page shows it.

Backends. The `PoliteClient` keeps every rule; a backend (`http/fetch.py`) only sends one request and reads the body. `[groups.<group>] backend` chooses it: `httpx` (default, neutral User-Agent) or `curl_cffi` (3.4: one fixed Chrome profile per group, a persistent cookie jar per group in `<state_dir>/cookies/`, and the Linux User-Agent and `sec-ch-ua-platform` of the profile's Chrome version, because the curl_cffi profiles are macOS ones). The browser backend is not built: the probe found no banner that needs it, and the configuration refuses it. `run_on` names the only machine of a group; a collect elsewhere skips it. The client also POSTs (APIs, the Metro store form) with the same rules, and a source can carry API headers that are never logged.

robots.txt is a hint (4): the weekly run never fetches it; `probe` and `match suggest` fetch it at most once per 30 days. A disallowed path is logged and still sent.

Adapters. `pcexpress` (one GET of the product API per product), `iga` (one Algolia POST per batch of at most 20 products; the batch finishes all its tasks), `metro` (product pages through curl_cffi; the page shows the store of the session, and the adapter sets it once per run and host with the site's own POST if it is wrong, then stops with a `wrong_store` incident if it is still wrong). The PC Express API answers 404 for an unknown store, as for a gone product. So at the first 404 of a run, the adapter asks once for a product known at the store (the last one read there, else another match). A second 404 makes a `wrong_store` incident and stops the source, instead of marking every product gone (smoke test 1, B10). A product sold by weight (IGA `uom KG`, Metro `data-is-weighted`) is read as the price of 1 kg, because the price of one piece is only an estimate (smoke test 1, B3). The matches of PC Express and Metro give the product page; the request goes to the API or the page. The IGA matches give the product number in `source_product_id`.

Discovery (10.4). `match search`, and the collect timer after the price run when `[discovery] enabled = true`, search each basket item once per banner with the site's own search, within a budget of its own per group (10 per run, 20 per day, 100 per week) and only while the group made fewer than 50 requests today. Searches are stored in `discovery_searches` and logged with `purpose = 'search'`. The proposals go to the `match_candidates` table (migration 0014), with the product name, size, price and page. `match list --candidates` shows them next to the item, its reference size and its description, and `match accept <id>` makes one a match. `match accept` first reads the product with one request at the store of the source (`storecheck.read_product`) and asks a person to confirm, because the first smoke test accepted a wrong IGA product, and Metro tile links that redirect at each read (smoke test 1, B2, B8). It keeps the URL at the end of a redirect to the same product, and the weekly run does the same when a page redirects to a new slug of the same product (politeness 10.1), and refuses an unknown product, an unreadable page or another product. A new search of an item replaces its open candidates and keeps the accepted and rejected ones. The query of an item comes from `data/reference/search_terms.csv` when it has a row for the banner or `*`, else from the French name (review m8 Q1). `enabled` is false by default, because a collect that searches by itself spent the request budget of the first smoke test on searches that nobody asked for (smoke test 1, B1). `collect --dry-run` prints the planned searches.

## Quality rules

- uv for the environment and the lock file. ruff for lint and format. ty for type checking. pytest for tests.
- Tests never use the network. Source adapters are tested against recorded responses in `tests/fixtures/`.
- Each commit passes `uv run ruff check`, `uv run ruff format --check`, `uv run ty check` and `uv run pytest`.
- Code, comments and documentation are in English.

## Milestones

1. Skeleton: project files, configuration, database and migrations, basket loader, units module, command line skeleton.
2. Network: `http` module, scheduler, `probe` command.
3. Sources: the source interface and registry, the manual source, the Avril adapter, the matching workflow.
4. Benchmark: the StatCan importer.
5. Exports: CSV, Excel, Google Sheet.
6. Reports: HTML and SVG pages.
7. Deployment: systemd units, the Ansible role draft, the README.
