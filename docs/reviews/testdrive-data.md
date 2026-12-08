# Review of the first production data (test drive, 2026-12-08)

Reviewer: the reviewer agent. Data reviewed: the report and the xlsx file of 2026-12-08 12:30 (`testdrive/` in the scratchpad), and the production database on srv1. I read the database with `collect-prices-run query` (read-only), and I copied the saved raw answers of `/var/lib/private/collect-prices/raw/` (87 files). I sent no request to a store. Code line numbers refer to `423ac97`.

## Summary

- The prices are correct. I compared 14 observations with their raw answers, and the price, sale flag, size and price per unit match in every case.
- The two IGA stores really have the same prices. The data comes from two separate store records, so this is not a store bug (A2).
- Maxi, Provigo and Avril are slow because the scheduler spreads the new matches over the week, as designed. They will be read by Sunday. Metro and Super C will not be read this week, because of the breaker (A3).
- The matching phase fetched about 55 product pages and kept none of their prices (S1).
- The report gives three wrong signals: "lowest" among 2 of 7 stores, an out-of-stock price counted like any other, and "Items without readings" listing items that have readings (S2, S3, N1).
- Avril sells organic and gluten-free products. The report adds them to its cost like ordinary products (S4).
- The xlsx file is 867 KB because of 18,408 StatCan rows (N2).
- A comparison on the items that all stores price is possible today with 5 items (A4).

## Answers to the five questions

### A1. Data correctness: the prices match the raw answers

I checked these observations against their saved answers:

| Store | Product | Raw answer | Stored | Price per unit |
|---|---|---|---|---|
| IGA Mullins | Québon 2 % 4 L (576896) | `price` 8.16, `storeId` 8639, no active promotion | 8.16 $, not on sale, 4000 ml | 2.04 $/L |
| IGA Wellington | Catelli spaghetti 454 g (1377451) | 2.69, `storeId` 8366, promotions ended on 2026-11-11 | 2.69 $, not on sale | 5.93 $/kg |
| IGA Mullins | Bananas (7630, `uom` KG) | 2.14 per kg | 2.14 $, 1 kg | 2.14 $/kg |
| IGA Mullins | Pommes McIntosh 1.81 kg (16739) | 6.99, `inStock` false | 6.99 $, in stock 0 | 3.86 $/kg |
| IGA Mullins | Pain POM 675 g (529732) | 4.69, the "1 $ off" promotions ended on 2026-12-02 | 4.69 $, not on sale | 6.95 $/kg |
| Maxi | Pain blanc enrichi 675 g | 2.98 REGULAR, shown 0.44 $/100 g | 2.98 $, 675 g | 4.41 $/kg |
| Maxi | Gruau rapide 1 kg | 2.98 SPECIAL until 2026-12-09, `wasPrice` null | 2.98 $, on sale, no regular price | 2.98 $/kg |
| Provigo | Cheddar doux 400 g | 6.79 REGULAR, deal "6,00 $ MIN 2" | 6.79 $, no multi-buy (see S5) | 16.98 $/kg |
| Provigo | Spaghetti 454 g | 2.79, shown 0.61 $/100 g | 2.79 $ | 6.15 $/kg |
| Metro | Sac de carottes 2 lb | 1.99, `userStoreId` 51, shown 0,22 $/100 g | 1.99 $, 907.18 g | 2.19 $/kg |
| Metro | Gros œufs 12 | 4.17, `userStoreId` 51 | 4.17 $, 12 units | 4.17 $/dozen |
| Super C | Québon 2 % 4 L | 8.16, `userStoreId` 572 | 8.16 $, 4 L | 2.04 $/L |
| Avril | Poitrines de poulet de grain | `price` 14.18, "env. 450g" | 14.18 $, 450 g | 31.51 $/kg |
| Avril | Œufs bruns biologiques | 9.59, 12 un. | 9.59 $ | 9.59 $/dozen |

Each price per unit that the store shows agrees with the computed one. Every observation of a store with a store id has the right `store_id`.

### A2. The two IGA stores: the prices are really the same

The answers for the two stores are two separate sets of records. Each hit has its own `objectID` (`576896_EA_8639` and `576896_EA_8366`) and its own `storeId`. Each promotion has its own `storeNumber`. The `updatedAt` dates differ for 8 of the 12 products. The `inStock` value differs for one product: the McIntosh apples are out of stock online at Mullins only. Only the prices are the same, for all 12 products. The fixtures of the probe show the same thing for two other stores: 8253 and 8639 have 16 products in common, with no price difference. So IGA uses one online price for a zone, not a price per store. `observations.store_id` is correct (8639 and 8366).

What this means for the report: the second IGA store adds no price information, only stock information. Two rows with the same number look like a bug to every reader. See S6.

### A3. Why Maxi, Provigo and Avril have only 1 to 3 readings

This works as designed. The matches were accepted on Monday night and Tuesday morning, in ISO week 2026-W50. At the 07:05 UTC run on Tuesday, `runs_left` was 24 (3 runs left on Tuesday, plus 4 each day from Wednesday to Sunday). The quota is `ceil(pending / runs_left)`, so ceil(11/24) = 1 product per run and per source. The tasks table agrees: Maxi 2 done and 10 pending, Provigo 2 and 10, Avril 3 and 8. With 23 runs left and at most 10 pending tasks, all will be read by Sunday, unless a breaker trips.

IGA was read in full because one Algolia request reads a batch of up to 20 products.

Metro and Super C will not get more readings this week. The Cloudflare challenge tripped the breaker of the `metro` group, and all their other W50 tasks are `skipped` ("breaker: site group metro ... is blocked"). So W50 ends with 2 Metro items and 1 Super C item.

Two remarks:

- The spread is a choice for politeness. On a Tuesday, each store has read a different small part of the basket, so the current week compares nothing. The report already shows the last complete week first. In the first week, there is no complete week yet.
- The matching phase read most of these products already (S1). Their prices were thrown away.

### A4. A comparison that works with about 12 items per store

The 70 % rule cannot work until each store has about 43 matched items. Today, each store has 10 to 12. I suggest a second table, clearly separate from the ranking:

> Same items, different stores: the N items that each of these stores priced this week (or in the last 7 days). This is not the basket.

Rules:

1. Take the stores with readings in the window. Leave out the products with the confidence `substitute` (see S4).
2. Find the items that all of them priced. If there are fewer than 5, drop the store with the fewest items and try again. List the stores that were left out.
3. Show the cost of these items per store, the list of the items, and the difference with the cheapest store in percent.
4. Count the stores that give the same prices as one store, labeled "IGA (2 stores, same online prices)".
5. Also show the pairwise matrix: for each pair of stores, the geometric mean of the price ratios on the items they share, with the number of items. It uses more of the data than one common set.

An example with the prices of 2026-12-08 that the matching phase fetched (the raw answers, not the observations). Five items are priced at all five banners: 12 large eggs, milk 2 % 4 L, milk 2 % 2 L, spaghetti 454 g, and quick oats 1 kg.

| Store | Cost of the 5 items |
|---|---|
| Metro Verdun | 21.59 $ (spaghetti on sale) |
| Super C Atwater | 22.11 $ |
| Maxi Verdun | 22.20 $ |
| Provigo Île-des-Sœurs | 23.33 $ |
| IGA (2 stores) | 24.33 $ |

This is already useful to a shopper, and it says honestly how small the comparison is. The brands are not the same everywhere (store brand against Catelli). The matches decide this. The page must say "the product chosen at each store", not "the same product".

Developer answer: Done (see the commit "Compare the common items of the stores on the basket page"). The basket page always shows "Common items: the same items at each store": below the ranking, or alone when there is no ranking. It uses the latest price of each store within `max_age_days`, in stock, exact matches only. While fewer than 5 items are common, the store with the fewest items is left out. The table gives the cost per store, the item count and the difference with the cheapest, and lists the items. The left-out stores are listed with the reason: the breaker (with its dates), no usable price, or too few items in common. A matrix compares each pair of stores by the geometric mean of the price ratios, on at least 3 shared items. Stores of one banner with the same cost get the note "one online price". I did not merge them into one row.

### A5. Misleading content, and the size of the xlsx file

See S2, S3, S6, N1 and N2.

---

Each finding has a rank: **blocking**, **should-fix**, **question** (a decision to justify) or **nit**. No finding is blocking: the stored prices are correct.

## S1. Should-fix: `match accept` fetches the product and throws away its price

Files: the `match accept` path (`src/collect_prices/matching.py:111` and its caller in `operations.py`).

Problem: from 04:52 to 06:51 UTC, `match-accept` runs made 55 requests with the purpose `price`. They are Maxi 12, Provigo 12, Avril 17, and Metro and Super C 14. Each answer had a price that parsed, and the raw pages are saved. But no observation came from them. Then the collect fetched the same products again, one per run. If the candidate comes from a recent search, commit `000f981` already skips the request. A product that a person gives by URL still makes one request.

Failure scenario: today, Maxi has 2 readings in W50, but the matching phase read 7 of its products on the same morning. Metro and Super C read 14 products before the breaker tripped. After the trip, the week has 2 Metro items and 1 Super C item, although the prices of 9 more products were received. Each wasted request also counts against the budget of the group.

Suggested fix: when `match accept` fetches and parses a product, record the observation, and mark the task of the current week as done. Then the collect does not ask again until next week.

Developer answer: Fixed. When `match accept` reads a product and a person accepts it, the price becomes an observation of the match-accept run, at the time of the read. The task of the week becomes done ("read by match accept"), so the collect does not read it again this week. If the answer names another store than the source, nothing is kept. For a candidate of a recent search, 000f981 already sends no request, so there is no price to keep.

---

## S2. Should-fix: "lowest" is marked among the stores that have a price, even if only 2 of 7 have one

File: `src/collect_prices/report/pages.py:371` and `:391`.

Problem: `lowest = min(prices.values()) if len(prices) > 1`. With 2 or 3 prices in a row of 7 stores, the mark says "lowest", and the reader understands "lowest of the 7 stores".

Failure scenario: the spaghetti row marks IGA at 5,93 $/kg as "lowest". IGA and Provigo are the only stores with a price. Maxi sells its spaghetti at 2.29 $ (5,04 $/kg, raw answer of 06:29 UTC), and Metro at 1.67 $ on sale. The two IGA stores count as two prices, so a row with only the two IGA stores also gets a "lowest", on both cells.

Suggested fix: if fewer than 3 different banners have a fresh price, do not mark "lowest". Write "lowest of N stores" in the badge or in its title. Count the stores with the same online prices as one (A2).

Developer answer: Fixed. "lowest" needs current, in-stock prices from at least `[report] min_lowest_stores` banners (default 3). Stores of one banner count once, so the two IGA stores count as one. The badge reads "lowest of N", and the page note explains N.

---

## S3. Should-fix: an out-of-stock price is shown and counted like any other

Files: `src/collect_prices/dataset.py` (`choose` and the basket cost), `src/collect_prices/report/pages.py` (the items page).

Problem: the McIntosh apples of IGA Mullins have `in_stock = 0` (Algolia `inStock: false`). The items page shows 3,86 $/kg with the mark "lowest", and the basket cost of Mullins includes the bag. Nothing on the page says that the product is out of stock online.

Failure scenario: a reader goes to Mullins for the apples that the report shows, and there are none. In a comparison, a store also gets a low cost from a product that a shopper cannot buy that day.

Suggested fix: on the items page, show "out of stock" next to the price, and never mark it "lowest". In the basket cost, keep the price (the shelf price exists) but list the out-of-stock items under the table. Or leave them out of the comparison of A4.

Developer answer: Fixed. A product marked out of stock is chosen only if no other product of the item is in stock. It is never in a basket cost and never the lowest, and the items page marks it "out of stock". The Metro adapter now records `in_stock` from `const isAvailable` on the product page. IGA, PC Express and Avril already recorded it.

---

## S4. Should-fix: the specialty products of Avril are compared with ordinary products

Files: the Avril matches (all 11 are `approx`), `src/collect_prices/report/pages.py` (basket cost).

Problem: Avril sells only organic or specialty products. Of its 11 matches, 8 are organic (eggs, milk, cheddar, butter, ground beef, oats, spaghetti, tomatoes). The other matches are "Riz basmati", "Pain blanc tranché sans gluten" and grain-fed chicken. The basket rules ask for a white sandwich loaf and long-grain rice, not gluten-free bread or basmati. On the items page, two of them show "substitute" (the eggs and the tomatoes), but the confidence in the database is `approx` for all 11. In the basket table, the cost of Avril mixes them with the others.

Failure scenario: when Avril reaches the coverage threshold, it ranks as the most expensive store by far. The reason is the product type, not the store's prices: organic eggs cost 9.59 $, ordinary eggs 4.17 $. A reader concludes that Avril charges twice as much for the same basket.

Suggested fix: set the confidence `substitute` for these matches (the basket item asks for an ordinary product). Leave substitutes out of the ranking and out of the comparison of A4. Show Avril in its own section, "Organic and specialty store, not compared". Remove the gluten-free bread and the basmati rice, or keep them only as substitutes.

Developer answer: Fixed. With the new `[report] compare_approx = false` (the default), `approx` matches stay out of the ranking (also in the xlsx and CSV basket tables), out of "lowest" and out of the common items. The basket page lists them per store under "Approximate matches, not compared". All 11 Avril matches are `approx`, so Avril is no longer compared. I did not add a `substitute` confidence: `approx` already means "not the ordinary product", and the items page shows it with the "substitute" badge. The gluten-free bread and the basmati rice stay as `approx` matches. A person can remove them with `match remove`.

---

## S5. Should-fix: the PC Express multi-buy offers are not recorded

File: `src/collect_prices/sources/pcexpress.py:284-300`.

Problem: the raw answer for the Provigo cheddar has `dealPrice: 6.0`. It also has a `promotions` entry of type `DEAL` and the badge "6,00 $ MIN 2" ("ACHAT MULTIPLE"). The adapter reads `price`, `wasPrice` and `memberOnlyPrice` only. The observation has no multi-buy and no note.

Failure scenario: the report shows 16,98 $/kg for the cheddar at Provigo. A shopper who buys two pays 15,00 $/kg, and the report never says so. The adapter of Metro and the adapter of IGA write such offers as a note.

Suggested fix: read `dealPrice` and the `dealBadge` text. Store them in `multibuy_count`, `multibuy_total_cents` and `multibuy_text` (2 for 12.00 $), or at least in the note. Keep the shelf price as it is. Add the raw answer as a fixture. Also write the end date of a SPECIAL price (`expiryDate`, 2026-12-09 for the Maxi oats) in the note, as the IGA adapter does.

Developer answer: Fixed. The PC Express adapter reads `dealPrice` with the `dealBadge` text. For "6,00 $ MIN 2" it stores `multibuy_count` 2, `multibuy_total_cents` 1200 and the text "2 for 12.00 $ (6,00 $ MIN 2)", and the shelf price stays 6.79 $. A deal price without a minimum quantity goes in the note. A SPECIAL price with an `expiryDate` gets "sale until DATE" in the note. I had no saved raw answer for the cheddar, so the test builds one from the real milk answer with the fields that you described. Please replace it with the real answer when one is saved.

---

## S6. Should-fix: the pages do not say when a source stopped, or when two stores share their prices

Files: `src/collect_prices/report/pages.py` (basket page, quality page).

Problem:

- The quality page shows one incident, the breaker of `superc_atwater`. The tasks of `metro_verdun` are also skipped for the week, because the breaker is for the `metro` group. Nothing on the page says that Metro is stopped until next week. The freshness table shows Metro with "0 days ago", like the other stores.
- The basket page shows two IGA rows with the same cost (28,52 $ for 7 items), with no explanation.
- The basket page draws bars for the partial costs (2,98 $ for Maxi, 28,52 $ for IGA). The note says that they are not comparable, but bars side by side invite the comparison.

Suggested fix: add a "Source state" table to the quality page and to the freshness table: running, stopped by the breaker until a date, or disabled, per source, from `source_state` and the group breaker. Add a note under the IGA rows: "IGA shows one online price for both stores". Do not draw bars for partial costs. A table with the number of items is enough.

Developer answer: Fixed. The quality page has a "Source state" table, and the freshness table has a "State" column: running, or "stopped by the breaker since DATE, until Monday DATE" (or "until a person resets it"). A store stopped by the trip of another source of its site group says so, which covers Metro after the Super C trip. Under the ranking, the partial table and the common items, stores of one banner with the same cost get the note "IGA shows one online price for its stores. This is not an error". The page drew bars only for the ranked stores, never for partial costs. The note of the partial table now says that these costs are not comparable and that no bars are drawn.

---

## N1. Nit: "Items without readings" lists items that have readings

File: `src/collect_prices/report/pages.py:595-597`.

The evolution page lists all 83 items under "Items without readings", including the milk, the eggs and the spaghetti, which have readings. The page draws only complete weeks, and W50 is not complete. Say "No complete week yet" while no week is complete, and list only the items without any reading after that.

Developer answer: Fixed. While no week is complete, the evolution page says "No complete week yet" and points to the basket and items pages. The list, now "Items without any reading", gives only the items with no reading in any week.

---

## N2. Nit: the xlsx file is 867 KB because of the StatCan history

File: `src/collect_prices/dataset.py:441-468` (`benchmark`).

The `benchmark` sheet has 18,408 rows: every StatCan month since the start of the table, for Quebec and for Canada, for every item. Its XML is 11 MB before compression. All the other sheets together have fewer than 200 rows. Keep the months since the first observation, minus 12 months, and only Quebec, in the xlsx file. Keep the full table in the CSV export. The file then drops to about 50 KB and opens at once on a phone.

Developer answer: Fixed. `export xlsx` and `export gsheet` now keep only the Quebec rows of `benchmark`, from 12 months before the first observation (`dataset.for_people`). The CSV export keeps the full StatCan table. `benchmark_comparison` is unchanged.
