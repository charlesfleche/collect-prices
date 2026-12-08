# Smoke test 1 of the collector, from pi1

Date: 2026-12-07 evening, America/Montreal (2026-12-08 01:46 to 02:10 UTC).
Host: pi1 (arm64, Vidéotron household line). The orchestrator chose pi1 for this test. The review `docs/reviews/m8-politeness.md` said "Do not use pi1", because pi1 and `pi` share one IP address.
Code: wheel built from e6a9a22 for steps 1 and the first collect. Then the wheel was rebuilt from d806a85, and the state database migrated (migrations 13, 14) before the IGA, Metro, Super C and Avril steps.

## 1. Setup

- `~/cp-smoke/` on pi1 holds the venv, `config.toml`, the state directory and `out/`. The venv has `collect_prices-0.1.0` with the `curl` and `xlsx` extras (curl_cffi 0.17.0, arm64 wheel). No system change. The directory stays in place: it has the cookie jar and the breaker state.
- Configuration: all groups `run_on = "pi1"`, `[network] requests_per_run = 5`, `keep_raw = true`, group `metro` on `curl_cffi` with `impersonate = "chrome152"`. Stores: maxi 8662, provigo 8807, iga 8639 and 8366, metro 51, superc 572, avril. Later I added `[discovery] searches_per_day = 1` (see bug B1).
- `probe` needs a terminal. I ran it with `ssh -tt`. The other commands ran without a terminal.

## 2. What was sent

No block, no challenge, no 429 in any step. Every request was at least 35 s after the previous one in its group (the log shows `slept_ms` from 35095 to 73555).

| Group | Requests | Detail |
|-------|----------|--------|
| loblaw | 9 | 2 `probe --check-store`, 2 `match search`, 1 price, then 4 discovery searches that `collect` started by itself (B1) |
| sobeys | 6 | 5 discovery searches that `collect` started by itself (B1), 1 price request for 2 products |
| metro | 9 | 2 discovery searches on metro.ca (B1), Metro: 2 × (301 + 200) for one product (B2, B5), Super C: `GET` page, store `POST`, `GET` page |
| avril | 3 | robots.txt, sitemap index (B7), 1 product page |

So loblaw, sobeys and metro went over the "about 5 requests per company" goal. The main cause is bug B1. When I saw the first `collect` searching, I stopped it with SIGTERM. The collector stopped cleanly: the run is `failed` with "interrupted", and the summary lines were written.

## 3. Steps and results

### 3.1 Loblaw (Maxi 8662)

```sh
collect-prices probe --check-store maxi_verdun --product https://www.maxi.ca/fr/lait-2/p/20137611_EA
collect-prices probe --check-store maxi_verdun --product https://www.maxi.ca/fr/lait-2/p/20137611_EA --store 9999
collect-prices match search --source maxi_verdun --item milk_2pct --item eggs_fresh
collect-prices collect
```

- Store 8662: 200, 1849 bytes (gzip). The answer has no store field ("answer store fields: none"). Price 4.60, `comparisonPrices` 0.23 / 100 ml, recorded as "Lait 2 % (2 l) 4.6 $ store_id=8662". Correct.
- Store 9999: **404** with `{"errors":[{"message":"...20137611_EA not found..."}]}`. The API does not fall back to another store. An unknown store looks the same as a product that is gone (B10).
- `match search`: 2 searches, 200 each, 24 candidates each. The candidates are good. Accepted: `milk_2pct` = `20021564_EA` (Québon 4 l, 8.16 $) and `eggs_fresh` = `20812144001_EA` (Sans Nom 12, 4.17 $). I removed the eggs match later to save requests.
- `collect`: `20021564_EA` 200. Recorded 8.16 $, size `4 l` = 4000 ml, normalized 2.04 $/L, store 8662. This matches the API answer. The unit price column is empty, because this collect used the e6a9a22 build, which did not read `comparisonPrices`. d806a85 was not tested on Loblaw.

### 3.2 IGA (sobeys group, Mullins 8639)

- `probe --check-store` for IGA was not run: the group was already at 5 requests (B1).
- The 5 searches made by `collect` (`all_purpose_flour`, `apples_fresh`, `avocado`, `bacon`, `bananas_fresh`) gave 19 or 20 candidates each.
- Accepted with `match accept --product-id`: `all_purpose_flour` = 96540 (Robin Hood 1 kg) and `bananas_fresh` = 7630 (Banane 1 groupe).
- `collect`: one Algolia request for both products, 200, 3427 bytes. The scheduler quota was 1, but the batch read both tasks. Good.
- Flour: 4.69 $, `1000 g`, 4.69 $/kg. Bananas: 2.14 $, `1 kg`, 2.14 $/kg. The raw hit is `objectID 7630_KG_8639`, `uom KG`, `price 2.14`, `catchWeightMin 0.98`, `catchWeightMax 1.2`, so 2.14 $/kg is right. Store 8639 is recorded. No unit price column, because Algolia gives none (as expected).

### 3.3 Avril

- `match suggest --source avril`: robots.txt 200, then `sitemaps/sitemap_ca_fr.xml` 200 (203 bytes). It is a sitemap index of 2 sitemaps. The command stopped with a `SitemapError` and the 30-day lock now blocks a new try (B7).
- I found a product page with a web search (no request from pi1) and accepted `quick_rolled_oats` = `https://avril.ca/fr/flocons-d-avoine-rapide-bio-84122-1.html`.
- `collect`: 200, 145 KB. Recorded 6.79 $, `1 kg`, 6.79 $/kg. The page has `itemprop="price" content="6.79 "`. Correct.

### 3.4 Metro group

Metro 51:

- The 2 searches made by `collect` (`Farine tout usage`, `Pommes`) gave 42 candidates each. The page showed store 51 by default, so no store `POST` was needed.
- Accepted `apples_fresh` = `.../pommes-et-poires/pomme/p/4139` (from the candidates).
- `collect`: 301 to `.../pommegrannysmith/p/4139`, then 200. Log: `renamed ... update the matches file`, then `unparsable ... streak=1`. The next collect did the same 2 requests (`streak=2`). I removed the match to stop it before a third failure trips the breaker (B2, B3, B5).

Super C 572:

- Accepted by hand: `milk_2pct_2l` = `https://www.superc.ca/allees/produits-laitiers-et-oeufs/laits-cremes-et-beurres/laits-entiers-et-2/lait-2/p/055872025019`.
- `collect`: `GET` 200, page showed store 6171. Log: `store source=superc_atwater shown=6171 wanted=572: setting it`. Then `POST /stores/my-store/572` 200 (0 bytes), then `GET` 200 with store 572. **The store `POST` works**, with no challenge.
- Recorded 4.60 $, unit price 0.23 $/100 ml (text `0,23 $ /100ml`), size 2 L, 2.30 $/L, store 572. Correct.

### 3.5 Report and xlsx

```sh
collect-prices report out/report
collect-prices export xlsx out/smoke.xlsx
```

Both worked. Copies are in the orchestrator's scratchpad (`smoke/`). The HTML shows the real prices. Basket page: Avril 6,79 $, IGA 2,14 $, Maxi 8,16 $. Extended basket: IGA 13,87 $, Super C 4,60 $. Items page: 2,04 $/L, 2,30 $/L, 4,69 $/kg, 2,14 $/kg, 6,79 $/kg. The `latest_prices` sheet has the same 5 rows, with the store unit price `0.23 $/100 ml` for Super C. The quality page says "No open incident", although the Metro page was unparsable twice (B4).

## 4. Bugs for the developer

**B1. `collect` starts discovery searches that a person cannot turn off.** `operations._discover` runs after the price run for every enabled source with a `search` adapter. `[discovery] searches_per_run` has a minimum of 1, so it cannot be 0. In this test it spent the rest of `requests_per_run` on searches: loblaw 4, sobeys 5, metro 2. Nobody asked for these searches. The test plan of 5 requests per company was not possible. Fix: add `collect --no-discovery` (or `[discovery] enabled = false`, or allow 0). Also print the planned searches in `collect --dry-run`. Workaround used: `searches_per_day = 1`.

**B2. The URLs of Metro search candidates redirect.** `match search` on metro.ca stores the tile link `.../pomme/p/4139`. The site answers 301 to `.../pommegrannysmith/p/4139`. Each price read then costs 2 requests and logs `renamed ... update the matches file`. The produce tiles in the search page all use a short slug (`pomme`). So most Metro and Super C produce matches will redirect. Note: the `<link rel="canonical">` of the final page says `.../pomme/p/4139`, the URL that redirects. Fix: if the redirect keeps the same product code, update the match URL by itself and do not warn. Or store a URL with the right slug at search time.

**B3. A Metro product sold by weight does not parse.** Page `tests/fixtures/real/metro/product-4139-weighted-apple-store51.html` (store 51): `data-is-weighted="true"`, `data-main-price="1.22"`, `.price-update` `1,22 $` with `env. ch.`, `.pricing__secondary-price` `6,59 $ /kg` and `2,99 $ /lb`, `.pricing__unit-value` `(185 g env.)`, `.pi--weight` `Vendu individuellement`. The adapter logs `unparsable`. Expected: price per kg 6.59 $ (the normalized price), or 1.22 $ for about 185 g.

**B4. An unparsable page makes no incident.** The log has `WARNING unparsable source=metro_verdun ... raw=... streak=2`, and `source_state` has the streak, but the `incidents` table stays empty. The runbook says that each unparsable page makes an incident, and the quality page shows "No open incident".

**B5. An unparsable task is requested again in each run of the week.** With B2, each run costs 2 requests for one product. The third run trips the breaker. With 4 runs a day, this happens on the first day. Consider waiting until the next week after the first unparsable page, or at least until the next day.

**B6. The request log says `method=GET` for POST requests.** Seen for the PC Express search, the Algolia queries and the Metro store `POST` (`request method=GET host=www.superc.ca path=/stores/my-store/572`). The `http_requests` table has no `method` column, so the database cannot tell either.

**B7. Avril discovery is blocked by the sitemap index.** `https://avril.ca/sitemaps/sitemap_ca_fr.xml` is an index of `sitemap_ca_fr-2-1.xml` and `sitemap_ca_fr-2-2.xml`. `match suggest` stops, and the 30-day rule then forbids a new try. Fix: fetch the child sitemaps in the same discovery. That is 2 more requests, far under the budget. Also, do not count a failed parse as the monthly fetch.

**B8. `match accept ITEM SOURCE URL` checks nothing.** By mistake I accepted `all_purpose_flour` for `iga_mullins` with `--product-id 1449028` (a chocolate milk) and the URL `https://www.iga.ca/fr/produits/x`. The command accepted it. Until the first collect, the product name is the product id. Fix: if the product id is not among the candidates of the item, warn. For IGA, check that the URL is on www.iga.ca and has a real slug.

**B9. Candidates from before migration 13 are not visible.** After the upgrade, `match list --candidates` printed "(none)". The old candidates are still in `state/candidates/*.csv`. Minor: import them in the migration, or say in the release notes that the old files are ignored.

**B10. PC Express answers 404 for an unknown store.** With `--store 9999` the API answers 404 "not found", the same as a gone product. With a typo in `store_id`, every product looks gone, then `many_gone` stops the source. Fix: check the store id once, for example against `pickup-locations?bannerIds=<banner>`, or treat "every product is 404" as a configuration error.

**Q1. `budget_left=3` at the start of the second collect** for sobeys, maxi, metro and superc, with `requests_per_run = 5` and no request yet in that run. Perhaps it is the daily group cap of discovery. Please say which counter this is.

## 5. What worked

- PC Express (httpx), Algolia (httpx), Metro and Super C (curl_cffi `chrome152`) and Avril (httpx) all answered 200 from pi1.
- The Super C store switch (page, `POST`, page) works, and each observation records the store that the page names.
- Prices, sizes and normalized prices were right for all 5 observations, checked against the raw answers.
- The reports and the xlsx show the real prices.
- SIGTERM stops a run cleanly.

## 6. New real fixtures

In `tests/fixtures/real/` (CSRF values replaced by zeros):

- `metro/product-4139-weighted-apple-store51.html`: a product sold by weight (B3).
- `metro/search-pommes-member-price-store51.html`: a search page with a Metro & Moi member price tile (regular 5,99 $, member 5,49 $ with `.pricing__sale-price member-price`, promo 5,79 $). I found no product page with a member price within the budget.
- `superc/product-055872025019-milk-2l-store572.html`: Super C page after the store `POST`, with a unit price.
- `iga/algolia-batch-96540-7630kg-store8639.json`: one Algolia batch answer with a product sold by the kg (`uom KG`).
- `maxi/pcx-product-20021564_EA-store8662.json`: PC Express product answer. No PC Optimum member price came up in the searched products.
- `avril/product-84122-1-oats.html`: Avril product page.

## 7. Developer answers

- B1. Fixed in b84bc29. `collect` searches only with `[discovery] enabled = true`. The default is false. Turn it on only during the matching phase, or run `match search` by hand. `collect --dry-run` prints the planned searches, or "discovery: off".
- B2. Fixed in 9373ae4 and 6c18241. `match accept` reads the product once and keeps the URL at the end of a redirect to the same product code. The weekly run also stores the new URL in the product, with no warning (politeness 10.1 as amended), so the next week costs one request.
- B3. Fixed in 6fa1e65. A Metro product sold by weight is read as the price of 1 kg (6,59 $ for the apple), like the IGA `KG` hits. The note keeps the estimated price of one piece. A sale or member price on such a page is still refused until a real page shows its layout.
- B4 and B5. Fixed in a24b201. The client opens one `unparsable` incident per URL, with the raw file. The task fails at once for the rest of the ISO week (politeness 8.5). `source reset` does not bring it back.
- B6. Fixed in bdd56fb. The log prints the real method, and migration 0015 adds `http_requests.method`.
- B7. Fixed in 065a911, after the amendment of politeness 10.1. `match suggest` follows one level of sitemap index (at most 10 children, each one request in the budgets). The next fetch waits 30 days after a successful parse, 7 days after a failure. `--force` is removed. The Avril attempt on pi1 failed, so `match suggest` can run again 7 days after it.
- B8. Fixed in 9373ae4. `match accept` sends one request at the store of the source, prints the name, size, price and page, and asks for `yes` (`--yes` in a script). It refuses a product that the store does not sell (the IGA article 1449028 at a wrong item would show "Lait au chocolat"), a page that does not parse, and a page of another product. It runs only on the machine of the group (`run_on`).
- B9. 33610e9. The old files are not imported: the only ones are on pi1, from this test. `match list --candidates` now warns that `state/candidates/*.csv` are ignored. Run `match search --item ITEM` again for an item if needed.
- B10. Fixed in aed077e. At the first 404 of a run, the PC Express adapter asks once for a product known at the store (the last one read there, else another match). If it is also 404, the source stops with a `wrong_store` incident, and no product is marked gone. This costs one more request, only in a run with a 404.
- Q1. `budget_left` in the plan line is the request budget of the group (the smallest of run, day and week) divided by the number of sources that share it and still run in this run. Maxi and Provigo share `loblaw`, the two IGA stores share `sobeys`, Metro and Super C share `metro`. So the first source gets ceil(5 / 2) = 3, and the second gets what is left. This keeps one store from taking the budget of the other in every run.
