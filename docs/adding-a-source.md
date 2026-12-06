# Adding a source

A source is one store. Adding a store needs one configuration entry. If no adapter can read the store yet, it also needs one adapter module.

Terms:

- Adapter: the code that reads one kind of store. It has a name, such as `avril` or `manual`.
- Matches file: `src/collect_prices/data/matches/<source>.csv`. It says which product of the store stands for which basket item.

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

You add the configuration entry with the adapter name, then the matches file.

1. Read `docs/politeness.md` for the site. A source that section 13.4 disables cannot be enabled.
2. Add `[sources.<key>]` with `enabled = true` and `adapter = "<name>"`.
3. Run `collect-prices match suggest --source <key>`. If robots.txt lists a sitemap, the command fetches it once (at most once per 30 days) and proposes product URLs for each basket item. If there is no sitemap, find the URLs by hand. Never use the site search.
4. Open each proposed page and check the product.
5. Write the accepted products in `src/collect_prices/data/matches/<key>.csv`:

   ```csv
   item_id,url,source_product_id,product_name,confidence,accepted_by,accepted_at,note
   milk_2pct,https://avril.ca/fr/lait-2-4-l-200111-1.html,,,exact,charles,2026-12-06,
   ```

   If the product is the basket item, use `exact`. For a close substitute, such as another size, use `approx`. You can leave `source_product_id` and `product_name` empty.
6. Commit the file. The next `collect` loads it. A new match joins the task list of the current week, and a removed match leaves it.

Run `collect-prices collect --dry-run` to see the plan. It sends no request and changes nothing.

## 3. A new kind of site: write an adapter

Write one module in `src/collect_prices/sources/` and add the adapter to `ADAPTERS` in `src/collect_prices/sources/__init__.py`.

For a site with one product page per product, subclass `WebAdapter` (`sources/web.py`), as `sources/avril.py` does:

- `name`: the adapter name of the configuration.
- `hosts`: the hosts of the site. The client refuses any other host.
- `parse(url, body)`: read one product page. Return a `ProductInfo` (id, name, brand, size) and a `Reading` (shelf price, regular price, sale, multi-buy, unit price, in stock).
- `is_product_url(url)` and `product_id_from_url(url)`: they check the matches file and `match suggest`.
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
