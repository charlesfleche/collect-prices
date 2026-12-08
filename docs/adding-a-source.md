# Adding a source

A source is one store. Adding a store needs one configuration entry. If no adapter can read the store yet, it also needs one adapter module.

Terms:

- Adapter: the code that reads one kind of store. It has a name, such as `avril` or `manual`.
- Match: which product of the store stands for which basket item. The matches live in the database, and the `match` commands change them. The file `src/collect_prices/data/matches/<source>.csv` is a seed: a new source loads it once.

## 1. A store that a person visits

The `manual` adapter exists. You add only the configuration entry:

```toml
[sources.adonis_verdun]
enabled = true
adapter = "manual"
banner = "Adonis"
store_name = "Adonis Verdun"
address = "4601 boul. des Sources"
```

The key (`adonis_verdun`) is lower_snake_case. Do not change it later: the database and the files use it.

Then, for each visit:

1. Run `collect-prices manual-template --source adonis_verdun -o visit.csv`.
2. Fill the price of each item that you find in the store. Leave the other rows empty. "2,99 $" is a valid price.
3. Run `collect-prices import-manual visit.csv`.

For a price per pound, write the price in the `price` column and `lb` in the `size` column. For example, bananas at 0,79 $/lb are `0,79 $` and `lb`. The same works with `kg` and `100 g`.

If one row is wrong, the command imports nothing and lists the bad rows. Correct them and run the command again. A second import of the same file adds nothing.

If you correct a price or a product after an import, the next import refuses the file and names the changed lines. Run `collect-prices import-manual --replace visit.csv` to replace the readings of those items at that visit.

## 2. A store whose site an adapter already reads

You add the configuration entry with the adapter name, then the matches.

1. Read `docs/politeness.md` for the site. A source that section 13.4 disables cannot be enabled.
2. Add `[sources.<key>]` with `enabled = true` and `adapter = "<name>"`.
3. Find the candidates. For a site whose robots.txt lists a sitemap (Avril), run `collect-prices match suggest --source <key>`: it fetches the sitemap, and the children of a sitemap index (one level, at most 10). After a successful parse, the next fetch waits 30 days. After a failure, it waits 7 days. For the sites with a search API or page (PC Express, IGA, Metro and Super C), `match search --source <key>` searches each basket item once per banner, with the query of `data/reference/search_terms.csv`, within the budget of section 10.4. The collect timer also runs it after the price run, but only with `[discovery] enabled = true`.
4. Run `collect-prices match list --candidates --source <key>`. Open each proposed page and check the product against the item and its reference size.
5. Accept a candidate with `collect-prices match accept <id>`, or a page that you found with `collect-prices match accept <item> <key> <url>` (IGA: add `--product-id <article number>`). If the product is the basket item, the match is `exact`. For a close substitute, such as another size, add `--approx`. Reject the wrong candidates with `match reject <id>...`. `match accept` reads the product once at the store, shows its name, size and price, and asks for `yes` (`--yes` in a script). It refuses a product that the store does not sell or that the adapter cannot read, so a weekly run never asks for it again and again.
6. The next `collect` reads the accepted products. A new match joins the task list of the current week. `match remove <key> <item>` ends a match, and its past readings keep their item.
7. To keep the matches in the repository, run `collect-prices match export <dir>` and commit the files in `src/collect_prices/data/matches/`. A source loads its file once, when it has no matches yet. The file only adds matches: it never undoes an accept or a remove.

Run `collect-prices collect --dry-run` to see the plan. It sends no request and changes nothing.

## 3. A new kind of site: write an adapter

Write one module in `src/collect_prices/sources/` and add the adapter to `ADAPTERS` in `src/collect_prices/sources/__init__.py`.

For a site with one product page per product, subclass `WebAdapter` (`sources/web.py`), as `sources/avril.py` does:

- `name`: the adapter name of the configuration.
- `hosts`: the hosts of the site. The client refuses any other host.
- `parse(url, body)`: read one product page. Return a `ProductInfo` (id, name, brand, size) and a `Reading` (shelf price, regular price, sale, multi-buy, unit price, in stock).
- `is_product_url(url)` and `product_id_from_url(url)`: they check an accepted product page and `match suggest`.
- `sitemap_hint`: a part of the sitemap URL. If robots.txt lists several sitemaps, the one with this text wins.
- `page_url(store, url)` and `parse_page(store, url, body)`: optional. Use them if the price depends on the store. `store` is the `[sources.<key>]` entry, with `store_id`, `address` and `options`.

`WebAdapter` does the rest. It sends one request per task through the polite client. It copies the last reading after a 304, and records an incident after a 404 or 410 in two weeks in a row. It checks that the page is the product of the match: `product_id_from_url` and the id that `parse` returns must be the same id. It saves the observation with its size and normalized price, and the task state.

`WebAdapter` fits a site that shows the price in the HTML of one page per product. Some banners (Super C, Maxi, IGA, Metro) show the price of a selected store, often through a JSON API. Such a site needs its own adapter that implements the `Adapter` protocol of `sources/base.py`. The good-citizen agent reviews it first.

Several stores of one banner share one host. They share the host budgets of `docs/politeness.md`. In each run, each store gets its share of the run budget that is left, so the first store cannot take the budget of the others.

Rules for `parse`:

- Never guess. If the page has no product, several products, no price, or a price that is not in CAD, raise `Unparsable`. Three unparsable pages in a row trip the breaker.
- Read the size with `units.parse_size`, or `units.find_size` on the product name. If there is no size, record the price without a size.
- Read prices with `money.parse_price`. Never use `float` for money.

Rules for the adapter as a whole:

- `job()` only reads the database. It never sends a request. Only the executor of the job sends, so `collect --dry-run` sends nothing.
- Do not import httpx, sleep or read the clock. Ruff and `tests/test_network_isolation.py` refuse it.
- Do not fetch the real site from a development machine. Write test pages from the site's structured data (schema.org) and mark them as synthetic in `tests/fixtures/README.md`. The owner checks the adapter on the server.

Tests: put the pages in `tests/fixtures/<adapter>/`. Test `parse` on each page, including the pages that must be refused. Follow `tests/test_avril.py` and `tests/test_collect_sources.py`.

The good-citizen agent reviews every new site against `docs/politeness.md` before the source is enabled.
