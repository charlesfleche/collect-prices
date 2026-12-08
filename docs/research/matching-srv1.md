# Matching phase on srv1, 2026-12-07 and 2026-12-08

This report covers the first matching phase on the production host srv1. A match links a basket item to one product of one store. The phase ran from Monday 2026-12-07 at 23:01 to Tuesday 2026-12-08 at about 07:30 (America/Montreal). All commands ran through `sudo collect-prices-run` as the service user. No command overlapped a collect or the converge of Tuesday night.

## Result

The goal was 15 to 20 common items per store. The orchestrator lowered it to 11 to 13 on Tuesday, because of the daily budgets. Super C sent a Cloudflare challenge, and the phase stopped early (see "Super C challenge").

| Store | Source | Items | Missing from the common set |
|---|---|---|---|
| Maxi Verdun 8662 | `maxi_verdun` | 12 | none |
| Provigo place du Commerce 8807 | `provigo_ile_des_soeurs` | 12 | none |
| IGA Mullins 8639 | `iga_mullins` | 12 | none |
| IGA Wellington 8366 | `iga_wellington` | 12 | none |
| Metro Bellemare 51 | `metro_verdun` | 10 | milk 2 L, white bread |
| Super C Atwater 572 | `superc_atwater` | 11 | canned tomatoes |
| Avril | `avril` | 11 | apples, bananas, carrots, milk 4 L (it has rice, chicken and ground beef) |

The common set has 12 items: apples, bananas, salted butter, carrots, cheddar, eggs, milk 2 % 4 L, milk 2 % 2 L, spaghetti, quick oats, canned tomatoes and white bread. Avril has 8 of them. Avril sells no fresh fruit or vegetables online and no 4 L milk. So Avril also has white rice, chicken breasts and ground beef.

## Matches per item

If a product exists at every store of a company, all these stores use it. Provigo uses the Maxi product codes. Super C uses the Metro codes, and the second IGA store uses the same IGA article.

| Item | Maxi and Provigo | IGA (both stores) | Metro and Super C | Avril (all `--approx`, organic) |
|---|---|---|---|---|
| apples_fresh | McIntosh 4 lb bag, Délices du Marché (20713211001_EA) | Compliments McIntosh 1.81 kg (16739) | Sac de pommes 4 lb (059749854696) | none |
| bananas_fresh | Bananes grappe, per kg (20175355001_KG) | Banane 1 groupe, per kg (7630) | Banane, per kg (4011) | none |
| butter | Sans Nom salted 454 g (20325029_EA) | Compliments salted 454 g (206849) | Selection salted 454 g (059749894784) | Beurre salé baratté bio 454 g (55778-1) |
| carrots_fresh | 3 lb bag (20600927001_EA) | Compliments 1.36 kg (618244) | 2 lb bag (059749854368) | none |
| cheddar_cheese | Sans Nom mild 400 g (21289776_EA) | Compliments mild white 400 g (594215) | Selection mild 400 g (059749969413) | Bingo mild cheddar 340 g (54784-1) |
| eggs_fresh | Sans Nom large 12 (20812144001_EA) | Compliments large white 12 (552025) | Selection large 12 (059749896054) | Organic brown large 12 (53557-1) |
| milk_2pct | Québon 4 L (20021564_EA) | Québon 4 L (576896) | Québon 4 L (055872026016) | none |
| milk_2pct_2l | Québon 2 L (20137611_EA) | Québon 2 L carton (576886) | Super C only: Québon 2 L (055872025019) | Nutrinor nordique 2 % bio 2 L (53980-1) |
| pasta_dry | Catelli spaghetti 454 g (21736249_EA) | Catelli spaghetti 454 g (1377451) | Catelli spaghetti 454 g (064200130776) | Organic spaghetti (60394-1) |
| quick_rolled_oats | Sans Nom quick oats 1 kg (20923828_EA) | Robin Hood gruau rapide 1 kg (280534) | Selection gruau rapide 1 kg (059749955348) | Organic quick oats (58785-1) |
| tomatoes_canned | Sans Nom diced 796 ml (20600787_EA) | Compliments diced 796 ml (449175) | Metro only: Selection diced 796 ml (059749893435) | Organic crushed 398 ml (60420-1) |
| white_bread | Maxi: Sans Nom 675 g (20309640_EA). Provigo: POM Superclub 675 g (20102967_EA) | POM Superclub 675 g (529732) | Super C only: POM 675 g (061077771200) | Pain tranché blanc (61926-1) |
| white_rice | none | none | none | Basmati white 907 g (55556-1) |
| chicken_breasts | none | none | none | Grain-fed boneless breasts, about 450 g (56765-1) |
| ground_beef | none | none | none | Lean organic 400 g (56889-1) |

If the size of a store brand matched the reference, I chose the store brand. If a national brand exists at every company (Québon milk, Catelli spaghetti), I chose it, so the comparison is like for like.

## Rejected candidates and why

Candidates were not rejected one by one with `match reject`. The open candidates stay in `match_candidates`, and a new search replaces them. These choices were made on purpose:

- Loose apples per kg at Maxi (McIntosh 0.83 $, product codes `_KG`): the price was not per kilogram in the list. The 4 lb bag gives a clear size at the three companies.
- Metro single apples ("Vendu individuellement"): sold per piece, so no price per kg.
- Fruit juices, smoothies, purées, chips and cakes in the apple, banana and carrot searches: wrong product type.
- Unsalted, lactose-free, demi-sel and plant-based butters, and 125 g or 250 g blocks: wrong type or far from 454 g.
- Sliced, shredded, light, marbled and strong cheddars: the description asks for a mild or medium block.
- Eggs in 6, 18 or 30 packs, organic, omega-3 or free-range eggs: the reference is a dozen of regular large eggs.
- Lactose-free, organic, fine-filtered and protein milks: not regular 2 % milk.
- Whole wheat, gluten-free, protein, Smart and spaghettini pasta: not regular spaghetti.
- Large flakes, instant and steel-cut oats: not quick oats.
- Tomatoes with spices, without salt, whole or crushed (except Avril): diced plain tomatoes were available everywhere else.
- Gluten-free, sesame, Italian thick-sliced and artisan breads: not plain sliced white bread.

## Bugs and problems found

- B11 (operator error, then fixed in the code): `match search --item` meant "search again". The first 4 runs passed 18 items each, so each run forgot and searched again the same first 5 items in alphabetical order. 15 of the 20 Monday searches per banner were wasted. The developer changed `--item` on Tuesday: it now skips items already searched unless `--again`.
- Candidate ids change at each new search. The first accept queue of Monday used old ids and failed with "no candidate". It sent no request.
- B12 (fixed Tuesday): PC Express products sold by weight (`_KG`) had no size, so no price per kg. Maxi and Provigo bananas were accepted before the fix.
- B13 (fixed Tuesday): Metro pages with the sale unit 'chaque' were refused ("price for an unknown sale unit"). The Metro cheddar was accepted after the fix.
- B14 (fixed Tuesday): `match suggest --source avril` stopped with `too_large` on the child sitemap `sitemap_ca_fr-2-1.xml`. That sitemap is 10.5 MB. The log showed 394 296 bytes, the size at which the limit stopped the download. To find Avril URLs, I fetched this sitemap once with curl on srv1 (1 request, outside the collector).
- Avril accept by URL needs `--product-id`, and the id is the page SKU with a suffix (`53980-1`, not `53980`). A wrong id is refused after one request, and the error message names the right id. 8 requests were spent this way.
- Operator error: I accepted Québon 2 L (055872025019) as Metro `milk_2pct` (4 L), because I took the candidate from the wrong item list. I removed it with `match remove` on Tuesday. That command sends no request. Metro has no 2 L milk match now.
- Provigo does not carry the Maxi Sans Nom white bread or the POM ultra-moelleux bread: both answered 404 at store 8807. One Provigo search found POM Superclub.

## Super C challenge

At 07:14 on Tuesday, the timer collect (run 111) received a Cloudflare challenge from Super C: status 403, `cf-mitigated`. The request was the butter page `/beurre-sale/p/059749894784`. The breaker of `superc_atwater` opened, `group_state.metro.blocked_by` is `superc_atwater`, and the collect exited with status 3. The incident is id 1, and the raw response is `raw/superc_atwater/2026-W50/20261208T121423-www.superc.ca.gz`. The breaker stays open. No request went to metro.ca or superc.ca after it.

The incident analysis is in `docs/incidents/2026-12-08-superc-challenge.md`. The cause was volume: the metro group sent 55 requests in about 3 hours of manual matching. The daily budget did not see it, because the day starts at midnight. Until rolling limits are in the code, manual work follows a rule. Each group gets at most 10 requests in any rolling hour, timer collects included. Stop for the day at the first timeout or non-200 answer.

Before the challenge, the metro group had two timeouts of 10 s: Super C tomatoes at 06:43Z and Metro bread at 06:44Z. They are the two metro rows with an empty `status` and `error_kind = timeout` in `http_requests`. These were the accept checks of Super C `tomatoes_canned` and Metro `white_bread`, so those two matches are missing.

## Request counts

The counts come from `http_requests`. Monday is the local day of 2026-12-07. Tuesday counts until about 07:30.

| Group | Monday search | Monday price | Tuesday search | Tuesday price | Not 200 | Peak in one hour |
|---|---|---|---|---|---|---|
| loblaw | 20 | 5 | 8 | 25 | 2 (404, Provigo bread) | 27 |
| sobeys | 20 | 7 | 7 | 19 | 0 | 30 |
| metro | 20 | 5 | 7 | 25 | 3 (2 timeouts, 1 challenge) | 28 |
| avril | 0 | 0 | 0 | 23 | 1 (sitemap too large) | 15 |

"Price" counts the accept checks, the timer collects, robots.txt and sitemaps. Each group stayed under 40 requests per local day and 20 searches per banner per day. The rolling-hour peaks are higher than the new limit of 10, and the metro peak came before the challenge. The extra curl fetch of the Avril sitemap is not in this table.

## Check of the timer prices against the raw responses

`keep_raw` was on from the converge of Tuesday at about 01:00. Two timer collects ran after it: run 110 at 02:05 and run 111 at 07:13. I compared the stored readings of both runs with the raw responses. A script on srv1 read the gzip files under `raw/` as root and never opened the database.

| Source | Product | Raw response | Stored reading | Result |
|---|---|---|---|---|
| maxi_verdun | 20309640_EA bread | 2.98 REGULAR, 0.44 $/100 g | 2.98, not on sale, 4.41 $/kg | same |
| maxi_verdun | 20923828_EA oats | 2.98 SPECIAL, no wasPrice | 2.98, on sale, no regular price | same |
| provigo_ile_des_soeurs | 21289776_EA cheddar | 6.79 REGULAR, 1.70 $/100 g | 6.79, 16.98 $/kg | same |
| provigo_ile_des_soeurs | 21736249_EA pasta | 2.79 REGULAR, 0.61 $/100 g | 2.79, 6.15 $/kg | same |
| metro_verdun | 059749896054 eggs | main price 4.17, 0.35 $/un. | 4.17 per dozen | same |
| metro_verdun | 059749854368 carrots | main price 1.99, 0.22 $/100 g | 1.99, 2.19 $/kg | same |
| superc_atwater | 055872026016 milk 4 L | main price 8.16, 0.20 $/100 ml | 8.16, 2.04 $/L | same |
| avril | 56765-1 chicken | price 14.18 | 14.18, about 450 g, 31.51 $/kg | same |
| avril | 53557-1 eggs | price 9.59 | 9.59 per dozen | same |
| iga_mullins | 7 articles | Algolia `price` 2.14 to 8.16 | the same 7 prices | same |

The IGA records hold promotions, but none was in effect. The "Customer Price" offers on pasta and eggs ended on 2026-11-11, and those on tomatoes and bread ended on 2026-12-02. The milk offer is an employee discount (`RAB EMPLOYE`). The collector correctly ignored all of them. The IGA readings of both stores came from one Algolia request per store.

## State left on srv1

- `~/matching/` in the home of `debian` holds the queue scripts, the logs and the Avril sitemap copy. Nothing is scheduled from it.
- Discovery is off. No search is pending.
- The `superc_atwater` breaker is open. A person decides on its reset.
