# collect-prices

collect-prices records the prices of a grocery basket at stores near Pointe-Saint-Charles, Montreal, every week. It compares the stores and follows the prices over time.

- The basket is the Montreal Nutritious Food Basket (2019): 61 items, each with a reference quantity, such as 4 L of milk. An extended basket adds 22 items, such as 2 L milk and cheddar, in a separate file.
- A source is one store. The program reads a store website once a week per product, slowly and politely. A person can also enter the prices of a store that has no website.
- The benchmark is the monthly average price for Quebec from Statistics Canada, table 18-10-0245-01.
- The outputs are static HTML report pages, an xlsx file, CSV files and an optional Google Sheet.

Design documents:

- `docs/brief.md`: the request of the owner.
- `docs/architecture.md`: the decisions and the price rules.
- `docs/politeness.md`: the rules that keep the collector a good citizen of the sites it reads.
- `docs/adding-a-source.md`: how to add a store.
- `docs/runbook.md`: the procedures for problems on the server.

## Quick start on your machine

You need uv. These commands use the network only to install the dependencies. They send no request to a store.

```sh
uv sync --all-extras
uv run collect-prices demo-report /tmp/demo-report   # invented stores and prices
xdg-open /tmp/demo-report/index.html
```

A copy of the demo report is in `docs/demo-report/`.

To work with your own data:

```sh
cp config.example.toml config.toml
uv run collect-prices init-db
uv run collect-prices load-basket
uv run collect-prices manual-template --source adonis_verdun -o visit.csv
# Fill in visit.csv in a spreadsheet, then:
uv run collect-prices import-manual visit.csv
uv run collect-prices report reports/
```

Do not run `collect` or `probe` from your machine. They send requests from your IP address, with a database that the server does not know (`docs/politeness.md`, section 5).

Development: `git config core.hooksPath .githooks` once per clone. Each commit then passes `uv run ruff check`, `uv run ruff format --check`, `uv run ty check` and `uv run pytest`.

## Install on the server

Production runs on `srv1`, a server of Le Détour (x86_64, Debian 13). The role `collect_prices` of the infrastructure repository `ansible-automation` (a sibling checkout, `../ansible-automation`) installs it. Everything about collect-prices is in that role folder, `roles/collect_prices/`. Its `README.md` describes the units and the first deployment, and its variables hold the list of stores (`collect_prices_sources`).

The server builds nothing, and it cannot read this private repository. You build on your machine, and the role copies the result:

1. On your machine, run `deploy/build.sh`. It writes the wheel and `requirements.txt` to `dist/`. `requirements.txt` pins the dependencies of `uv.lock` and the wheel itself, with their hashes. The role reads `../collect-prices/dist` from the directory of the playbook, so keep the two repositories side by side.
2. In `ansible-automation/roles/collect_prices`, run `uv run molecule test`. It uses a VM of its own, `cp-srv1`, with only a manual store, so no request leaves it.
3. Deploy: `uv run ansible-playbook playbook.yml --limit srv1 --tags collect_prices`. For the smoke run of the first deployment, add `-e collect_prices_requests_per_run=5`. The next converge without it writes 15 again.

On `srv1`, the role installs the program in `/opt/collect-prices/venv`, and the configuration in `/etc/collect-prices/config.toml`. The services run as a systemd dynamic user, `collect-prices`. The database is `/var/lib/collect-prices/collect-prices.sqlite`.

- `collect-prices-collect.timer` starts the collection 4 times a day at odd minutes, with a random delay. Each run does its share of the work of the week. If a site blocks the collect or a source stops, the run fails with status 3 and Slack gets a message.
- `collect-prices-export.timer` starts at 03:41. It copies the database for the backups, writes the report and the xlsx file to `/var/lib/collect-prices-report`, and posts a summary to Slack.
- `collect-prices-run` runs any other command as the service, with the same database: `sudo collect-prices-run <command>`.

`deploy/` keeps only `build.sh`. Only one machine may collect, because each machine sends its own requests (`docs/politeness.md`, section 5).

## First run on the server

Do these steps in order, after the first deployment. Each step sends few requests. Wait for the result of a step before the next.

1. Probe the candidate sites from the network of the server:

   ```sh
   sudo collect-prices-run probe
   ```

   For each site, the command reads robots.txt and at most one page, and says whether the site answers. It refuses a site probed less than 30 days ago.

2. Enable a store that answers. Add it to `collect_prices_sources` with `enabled: true`, and deploy. Only the adapters that exist can be enabled (today: `avril`, `pcexpress`, `iga`, `metro`, `manual` and `statcan`).

3. Find its products. For Avril, the sitemap gives the product pages:

   ```sh
   sudo collect-prices-run match suggest --source avril
   ```

   For Maxi, Provigo, IGA, Metro and Super C, the site's own search finds them. Start them by hand. They stay within their own budget (`docs/politeness.md`, section 10.4). During the matching phase only, `[discovery] enabled = true` also makes the collect timer run a few searches after each price run:

   ```sh
   sudo collect-prices-run match search --source maxi_verdun
   ```

   Each item is searched once per banner. `--item ITEM` limits the search to that item, and skips it if it was already searched. To search an item again, add `--again`. A query that was searched in the current ISO week is not searched again before Monday, also with `--again`:

   ```sh
   sudo collect-prices-run match search --source maxi_verdun --item milk_2pct --again
   ```

4. Accept the matches. List the candidates of the search. Each row gives the item, its reference size and description, and the product name, size, price and page:

   ```sh
   sudo collect-prices-run match list --candidates --source maxi_verdun --item milk_2pct
   ```

   Open the page in your browser and check the product. Then accept the candidate by its id, or reject it. Use `--approx` for a close substitute, such as another size:

   ```sh
   sudo collect-prices-run match accept 42
   sudo collect-prices-run match reject 43 44
   ```

   For a candidate from a search of less than 7 days, `match accept` sends no request. It prints the product as the search found it, and the first collect reads the page. For an older candidate or a page that you found, `match accept` sends one request first. It reads the product at the store of the source and prints its name, size, price and page. If you accept it, that price is kept as the reading of the week. Type `yes` to accept it. In a script, add `--yes`. The command refuses a product that the store does not sell, a page that the collector cannot read, and a page of another product. If the page redirects to another URL of the same product, the match keeps the final URL. Run it on the machine of the group (`run_on`).

   You can also accept a page that you found yourself: `match accept ITEM SOURCE URL`. For IGA, add the article number with `--product-id`. To end a match, run `match remove SOURCE ITEM`. Its past readings keep their item. The matches live in the database, so a change needs no build. To keep them in the repository, run `match export DIR` and commit the files in `src/collect_prices/data/matches/`. A new source loads its file there once, as a seed.

5. Check the plan of the first collect. It sends no request:

   ```sh
   sudo collect-prices-run collect --dry-run
   ```

6. Start the first collect with the service itself, and follow its log:

   ```sh
   sudo systemctl start collect-prices-collect.service
   journalctl -u collect-prices-collect.service -f
   ```

   A run reads only its share of the week. The other runs of the week read the rest.

7. Check the result:

   ```sh
   systemctl list-timers 'collect-prices*'
   sudo collect-prices-run query "SELECT * FROM source_state"
   sudo systemctl start collect-prices-export.service
   ```

   Then open the report (`/var/lib/collect-prices-report/index.html` on srv1). The "Sources and data quality" page lists the incidents and the items without a match.

## Add a store

Read `docs/adding-a-source.md`. A store that a person visits needs one configuration entry. A store whose site an adapter reads needs a configuration entry and accepted matches. A new kind of site needs a new adapter and a review of the site against `docs/politeness.md`.

To enter the prices of a visit on the server:

```sh
sudo collect-prices-run manual-template --source adonis_verdun > visit.csv
# Fill in visit.csv, then copy it where the service can read it:
sudo install -D -m 644 visit.csv /var/lib/collect-prices/inbox/visit.csv
sudo collect-prices-run import-manual /var/lib/collect-prices/inbox/visit.csv
```

## Reports and exports

`collect-prices report DIR` writes four standalone HTML pages. They need no JavaScript and no network, and they work on a phone, in light and dark mode.

- Basket: the cost of the comparable basket at each store in the latest week. A store that prices less than 70 % of the basket (`report.min_coverage`) is shown apart and is not ranked.
- Items: each basket item at each store, with the price per kg, L, unit or dozen. The lowest price is marked.
- Evolution: a price index per store over the weeks, and one small chart per item with the Statistics Canada price for Quebec.
- Sources and data quality: the last run, the incidents and the items without a match.

`collect-prices export xlsx FILE` writes the tables for people: readable column names, real numbers and dates, and a `read_me` sheet that explains each column. `collect-prices export csv DIR` writes the same tables for programs (`--csv-dialect fr` for Excel in French). `collect-prices export gsheet` replaces the tabs of the Google Sheet and keeps your other tabs.

The price rules are in `docs/architecture.md`, "From observations to prices".

## Politeness, in short

The full rules are in `docs/politeness.md`, which follows the owner decision of 2026-12-06. The program enforces them, and the configuration cannot go past the hard limits. Milestone 8 brings the site groups, the browser backend and the new robots.txt rules into the code.

- The requests are anonymous: the User-Agent of the HTTP backend is `collect-prices/<version>`, with no contact and no `From` header.
- No proxy, no VPN, no CAPTCHA solving, and no stealth tools. A challenge that a browser does not pass on its own stops the collector.
- The collector reads one language, and never uses a site search in the weekly run.
- Two requests to one site group are at least 45 seconds apart, plus a random delay.
- One site group gets at most 15 requests per run, 40 per day and 250 per week.
- Each site group runs from one machine only: `pi`.
- One price per product per week, spread over 4 runs a day, away from the evening peak. A page that did not change costs a short 304 answer.
- A block, a CAPTCHA or a 429 answer trips the circuit breaker: the source stops until the next week. Two weeks in a row disable it until a person resets it. The collector never tries to get around a block.
- Some banners stay disabled until you decide (`docs/politeness.md`, 13.4).
