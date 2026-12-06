# Stores and price sources near Pointe-Saint-Charles (H3K)

Research date: 2026-12-06. Author: sources researcher (automated research session).

## 1. Summary

- Nine supermarket banners are within about 3 km of Pointe-Saint-Charles. Two more (Provigo, Walmart) are a little farther.
- Most banner websites sit behind a bot-protection service (Akamai or Cloudflare). From the research machine, every Loblaw, Metro, Sobeys and Walmart page returned HTTP 403 or 418, even `robots.txt` for some sites.
- **Important caveat.** The research machine left the internet through a data-centre network (AS9009, M247 Europe, a VPN/hosting provider). Bot-protection services block data-centre networks much more often than home connections. The results on the Debian server can be different. Run the probe in section 7 from the server before you write any adapter.
- Two sources worked with a plain HTTP client: **Flipp** (flyer prices only) and **Avril** (Magento shop, product pages with schema.org price).
- The Loblaw JSON API (`api.pcexpress.ca`) has a `robots.txt` that blocks all robots except Googlebot. I did not call it.
- Épicerie Le Détour has no online prices that I could find. Prices must be entered by hand (or sent to Open Prices, see 5.4).

Difficulty scale used in this document:

- **easy**: plain `httpx` works, data is structured, robots.txt allows it.
- **medium**: works but needs extra steps (store cookie, HTML parsing, JSON hidden in HTML).
- **hard**: needs a real browser (Playwright) or a key/login, or robots.txt/ToS forbids it.
- **blocked**: the site refused every request from the research machine.

## 2. Store list

Reference point: rue Centre at rue Charlevoix (about 45.480, -73.564). Distances are straight-line estimates and are approximate. Addresses come from third-party directories unless the text says otherwise. Confirm each one in the banner's store locator.

| # | Banner | Parent company | Address | Approx. distance | Store id (website) |
|---|--------|----------------|---------|------------------|--------------------|
| 1 | Épicerie Le Détour | Independent, self-managed non-profit | 1900 rue Le Ber, local 102 (Bâtiment 7), H3K 2A4 | 0.5 km | none (no online prices) |
| 2 | Costco (Montréal "Bridge") | Costco Wholesale | 300 rue Bridge, H3K 2C3 | 1 km | **515** (`costco.ca/warehouse-locations/montreal-qc-515.html`) |
| 3 | Maxi Verdun | Loblaw | 3000 rue Wellington, Verdun, H4G 1T1 | 1.5 km | PC Express 4-digit store id, not found yet |
| 4 | Super C Atwater | Metro Inc. | 147 avenue Atwater, H4C 2H5 (Saint-Henri) | 1.5 km | not found yet (site blocked) |
| 5 | Avril Supermarché Santé Griffintown | Groupe Avril (independent) | 1100 rue Ottawa, H3C 2G7 | 1.5 km | not needed (online prices seem banner-wide) |
| 6 | Rachelle-Béry (Espace santé) | Sobeys (the site sitemap points to bonichoix.com, a Sobeys banner) | 315 boulevard Robert-Bourassa, H3C 2M2 | 2 km | none (WordPress site, no online prices seen) |
| 7 | IGA Extra Alexis-Nihon | Sobeys | 1500 avenue Atwater, H3Z 1X5 | 2.5 km | not found yet (site blocked) |
| 8 | Adonis (Le Séville) | Metro Inc. (majority owner) | Sainte-Catherine Ouest at Lambert-Closse (Le Séville) | 3 km | none known |
| 9 | Metro Bellemare Verdun | Metro Inc. (franchise) | 349 rue de l'Église, Verdun, H4G 2M5 | 3 km | not found yet (site blocked) |
| 10 | IGA Verdun Wellington | Sobeys (franchise) | 4500 rue Wellington, Verdun, H4G 1W7 | 3.5 km | not found yet |
| 11 | Provigo Île-des-Sœurs | Loblaw | 42 place du Commerce, Verdun, H3E 1J5 | 4 km | PC Express 4-digit store id, not found yet |
| 12 | Walmart LaSalle | Walmart Canada | 6797 boulevard Newman, LaSalle, H8N 3E4 | 6 km | walmart.ca store number, not found yet |

Notes:

- I found no Metro, IGA, Maxi or Provigo store inside the H3K area itself. Costco Bridge and Le Détour are the only stores in H3K.
- I found no Walmart in Place Alexis-Nihon. The nearest Walmart is LaSalle.
- Marché Atwater (138 avenue Atwater) has many small independent merchants. None of them has online prices. I did not list them.
- The OpenStreetMap Overpass query that would confirm this list failed (servers returned 502 or an error). Retry it later; the query is in section 7.

Sources: [Costco 515](https://www.costco.ca/warehouse-locations/montreal-qc-515.html), [Maxi 3000 Wellington](https://www.shopping-canada.com/stores-brands/maxi/quebec/montreal/maxi-3000-rue-wellington-qc-h4g-1t1), [Super C 147 Atwater job post](https://www.simplyhired.ca/job/2AFkXqlRReK5DZ_B2LtRAYvYycdGcjd-OcfhY5NBELEN_5D-NCYmDA), [Avril Griffintown](https://www.restomontreal.ca/resto/avril-supermarche-sante-griffintown/18671/en/), [IGA Alexis-Nihon](https://www.shopping-canada.com/shopping-malls-centers/quebec/montreal/place-alexis-nihon/iga), [IGA 4500 Wellington](https://www.yellowpages.ca/bus/Quebec/Verdun/IGA/2394573.html), [Metro Bellemare Verdun](https://www.yellowpages.ca/bus/Quebec/Verdun/Metro-Bellemare-Verdun/3970554.html), [Provigo Île-des-Sœurs](https://www.shopping-canada.com/stores-brands/provigo/quebec/verdun/514-761-7207-42-pl-du-commercevv-qc-h3e-1j5), [Adonis at Le Séville](https://trinity-group.com/commercial/les-commerces-le-seville), [Walmart LaSalle](https://allstays.com/c/Walmart/QC-LaSalle-Wal-Mart-10036664.htm), [Le Détour (OCPM brief)](https://ocpm.qc.ca/sites/default/files/pdf/P123/8-23_Le%20De%CC%81tour%20de%20Pointe-Saint-Charles.pdf), [Rachelle-Béry stores](https://www.rachellebery.ca/?p=80753).

## 3. Test requests and results

All requests used the User-Agent `collect-prices-research/0.1 (personal non-commercial price study)`. I sent one request per URL, with no retries. I did not try to get around any block.

| Host | URL | HTTP status | What answered |
|------|-----|-------------|---------------|
| www.maxi.ca | `/robots.txt` | 200 | Akamai |
| www.maxi.ca | `/fr` | 403 | Akamai "Access Denied" |
| www.maxi.ca | `/fr/search?search-bar=lait` | 403 | Akamai "Access Denied" |
| www.provigo.ca | `/robots.txt` | 200 | same rules as maxi.ca |
| api.pcexpress.ca | `/robots.txt` | 200 | `Disallow: /` for all except Googlebot. **No API call made.** |
| www.metro.ca | `/robots.txt` and `/` | 403 | Cloudflare "error code: 1005" (= the client's network (ASN) is banned) |
| www.superc.ca | `/robots.txt` | 403 | Cloudflare "Just a moment..." JavaScript challenge |
| www.iga.net | `/robots.txt` | 403 | Akamai "Access Denied" |
| www.walmart.ca | `/robots.txt` | 200 | |
| www.walmart.ca | `/fr` | 418 | Akamai "Access Denied" |
| www.costco.ca | `/robots.txt` and `/` | 200 | |
| www.adonis.ca | `/robots.txt` | 200 | Cloudflare |
| www.adonis.ca | `/` | 525 | Cloudflare (origin SSL error, site problem) |
| avril.ca | `/robots.txt` | 302 to `/fr/robots.txt`, then 200 | Cloudflare (no challenge) |
| avril.ca | `/fr`, one product page | 200 | |
| www.rachellebery.ca | `/robots.txt` | 200 | Cloudflare |
| backflipp.wishabi.com | `/robots.txt`, `/flipp/items/search?...` | 200 | JSON |
| prices.openfoodfacts.org | `/api/v1/locations` | 200 | JSON |
| www150.statcan.gc.ca | WDS `getCubeMetadata` | 200 | JSON |

## 4. Per-banner access notes

### 4.1 Maxi and Provigo (Loblaw, PC Express platform)

| Item | Value |
|------|-------|
| Stores | Maxi 3000 Wellington; Provigo 42 place du Commerce |
| Store id | 4-digit PC Express store id (for example `"0545"` in third-party docs). Get it from the store page on maxi.ca/provigo.ca in a normal browser (store locator URL contains the id). |
| Access method | (a) JSON API `api.pcexpress.ca` used by the website; (b) website pages (Next.js) |
| Difficulty | **hard** (API forbidden by robots.txt; website behind Akamai, 403 from research machine) |
| robots.txt | maxi.ca / provigo.ca: only `/cart/`, `/checkout/`, `/account/`, `/collections-id/` are disallowed. Product and search pages are allowed. api.pcexpress.ca: `User-agent: * Disallow: /`. |
| Bot protection | Akamai (server `AkamaiGHost`). A headless browser will probably be needed if the server IP is also blocked. |
| Recommendation | Priority 2. First test from the server. If maxi.ca pages answer 200, read product pages (allowed by robots.txt). Use the API only if the owner accepts the robots.txt conflict. |

What the API looks like (from third-party code, **not tested by me**, see [pcexpress-mcp-server API_REFERENCE.md](https://github.com/FireBall1725/pcexpress-mcp-server/blob/main/API_REFERENCE.md) and [grocery_price_compare](https://github.com/ryanpartridge-devops/grocery_price_compare)):

- Base URL: `https://api.pcexpress.ca/pcx-bff/api/v1`
- Headers: `x-apikey: C1xujSegT5j3ap3yexJjqhOfELwGKYvz` (static key in the website JavaScript), `Site-Banner: maxi` (or `provigo`), `x-application-type: Web`, `x-loblaw-tenant-id: ONLINE_GROCERIES`, `Business-User-Agent: PCXWEB`, `Accept-Language: fr`. One project says search now needs `Authorization: Bearer <token>` from a PC id login.
- Search: `POST /products/search` with body `{"lang":"fr","term":"lait","storeId":"<id>","banner":"maxi","pagination":{"from":0,"size":48}}`. `storeId` must be at the top level. Results are in `results[]`, paging in `pagination.totalResults`.
- Product detail: `GET /products/{code}?lang=fr&storeId=<id>&banner=maxi`, code like `20039684_EA`. Some promo SKUs return 404.
- Product fields: `code` (= article number), `name`, `brand`, `packageSize`, `prices`, `dealPrice`, `stockStatus`, `link`, `offerType`. From older public examples, `prices.price.value` is the shelf price and `prices.comparisonPrices[]` holds the unit price (`value`, `unit`, `quantity`, for example 0.33 per 100 g). Check these names against a real response.
- Pickup stores: `GET /pickup-locations/{storeId}?bannerId=maxi`.
- Product pages on the website: `https://www.maxi.ca/fr/<slug>/p/<code>`. The page shows `data-testid="product-title"`, `data-testid="product-brand"`, `data-testid="product-package-size"` and the price text.

### 4.2 Metro and Super C (Metro Inc.)

| Item | Value |
|------|-------|
| Stores | Super C 147 Atwater; Metro Bellemare 349 de l'Église |
| Store id | not found (site blocked). Metro and Super C store pages have a numeric store id in the URL of the store locator. |
| Access method | HTML product search pages (no public JSON API known) |
| Difficulty | **blocked** from research machine (Cloudflare 1005 on metro.ca, Cloudflare JS challenge on superc.ca) |
| robots.txt | Could not be read (403). |
| Bot protection | Cloudflare. Error 1005 means a network-level (ASN) ban, so a home IP may work. The superc.ca JS challenge needs a real browser. |
| Recommendation | Priority 4. Test from the server. If blocked, use Playwright with a real browser only if the owner accepts it. Otherwise use Flipp for flyer prices only. |

What the pages look like (from memory of the public site and third-party projects, **not verified**):

- Search: `https://www.metro.ca/epicerie-en-ligne/recherche?filter=lait` and `https://www.superc.ca/epicerie-en-ligne/recherche?filter=lait` (English: `/en/online-grocery/search?filter=milk`).
- Product page: `https://www.metro.ca/epicerie-en-ligne/allees/<aisle>/<...>/<slug>/p/<code>`; `<code>` is usually the UPC.
- Each product tile is a `div` with `data-product-code`, `data-product-name` and `data-product-category`. Price is in `.pricing__sale-price` (shelf or sale price) and `.pricing__before-price` (regular price during a sale). Unit price is in `.pricing__secondary-price` (for example `0,33 $ /100 g`). Size is in `.head__unit-details`.
- Store selection: the site keeps the chosen store in cookies after you pick a store in the store locator. Online prices can differ from the store shelf.
- References: [grocery_price_compare](https://github.com/ryanpartridge-devops/grocery_price_compare) (says Metro and Super C are JavaScript-heavy and suggests Playwright), [feed-me](https://github.com/valeriangalliat/feed-me), [crawlbase Metro cookbook](https://crawlbase.com/cookbook/metro).

### 4.3 IGA (Sobeys) and Rachelle-Béry

| Item | Value |
|------|-------|
| Stores | IGA Extra Alexis-Nihon; IGA 4500 Wellington; Rachelle-Béry 315 Robert-Bourassa |
| Store id | not found (site blocked). iga.net store pages use a numeric store number. |
| Access method | iga.net online grocery search pages (HTML, with JSON loaded by the page) |
| Difficulty | **blocked** from research machine (Akamai 403, even `robots.txt`) |
| robots.txt | iga.net: could not be read. rachellebery.ca: only `/wp-admin/` disallowed. |
| Bot protection | Akamai |
| Recommendation | Priority 5. Test from the server. Rachelle-Béry has no online prices: skip it or enter prices by hand. |

Likely URLs (**not verified**): `https://www.iga.net/fr/epicerie_en_ligne/recherche?k=lait` and product pages `https://www.iga.net/fr/produit/<slug>/<code>`. The store is chosen by a cookie set when you pick a store. Open the site in a browser with developer tools from the server's network to find the JSON calls.

### 4.4 Walmart.ca

| Item | Value |
|------|-------|
| Store | Walmart LaSalle, 6797 boulevard Newman |
| Store id | walmart.ca store number (store pages look like `https://www.walmart.ca/en/stores-near-me/<slug>-<number>`) |
| Access method | Product pages (Next.js, JSON in `<script id="__NEXT_DATA__">`) |
| Difficulty | **hard / blocked** (Akamai 418 on the home page from research machine; Walmart is known for strong bot protection) |
| robots.txt | `Disallow: /search/*`, `/recherche?*`, `/en/search`, `/ws/*`. Product pages `/en/ip/<slug>/<id>` and `/fr/ip/<slug>/<id>` are allowed. Sitemaps of all products are listed (for example `https://www.walmart.ca/sitemap-product-1p-fr.xml`). |
| Recommendation | Priority 6. Do not use search (disallowed). If product pages work from the server, keep a fixed list of product page URLs for the basket. Store prices are chosen through the "preferred store" cookie set by the store picker. |

Fields in `__NEXT_DATA__` (from memory, **not verified**): product `name`, `brand`, `usItemId`/`id`, `upc`, `priceInfo.currentPrice.price`, `priceInfo.wasPrice`, `priceInfo.unitPrice.priceString` (for example `"$0.42/100g"`).

### 4.5 Costco

| Item | Value |
|------|-------|
| Store | Costco Montréal (Bridge), 300 rue Bridge, H3K 2C3, warehouse **515** |
| Access method | costco.ca website pages (answered 200 with a plain client) |
| Difficulty | **medium** for online prices; **hard** for warehouse shelf prices |
| robots.txt | Mostly account and checkout paths are disallowed. Product and category pages are allowed. Paths with `?pageSize=` and `?sortBy=` are disallowed. |
| Recommendation | Priority 7 (low). costco.ca sells only some grocery items online and online prices often include delivery. Warehouse shelf prices are not published. Costco grocery same-day delivery goes through Instacart, which has its own markup. For warehouse prices, use Flipp (Costco flyer) or manual entry. |

### 4.6 Avril Supermarché Santé

| Item | Value |
|------|-------|
| Store | Avril Griffintown, 1100 rue Ottawa |
| Access method | Product pages of the Magento web shop (`https://avril.ca/fr/<slug>-<sku>.html`) with schema.org microdata |
| Difficulty | **easy** |
| robots.txt | `Disallow: /catalogsearch/*` (site search), `/catalog/`, `/checkout/`, `/customer/` and others. Product pages are allowed. Sitemaps: `https://avril.ca/sitemaps/sitemap_ca_fr.xml`. |
| Bot protection | Cloudflare, but no challenge was shown. |
| Recommendation | Priority 1 (easy and allowed). Build a fixed list of product URLs (find them once in the sitemap). Do not use `/catalogsearch/`. |

Tested example: `GET https://avril.ca/fr/biscuits-pacanes-et-erable-115022-1.html` returned 200. The page contains:

```html
<meta itemprop="sku" content="115022-1">
<meta itemprop="name" content="SUSIE SANS GLUTEN">            <!-- brand, inside itemprop="brand" -->
<meta itemprop="name" content="Biscuits pacanes et érable surgelés">  <!-- product name -->
<meta itemprop="price" content="11.99 ">
<meta itemprop="priceCurrency" content="CAD">
<meta itemprop="availability" content="InStock">
```

The page also has `"price":11.99` in its JavaScript config and `data-price-amount` may appear on some pages. I saw no unit price and no package size field. Size is usually in the product name or the description, so the adapter must compute the unit price itself. Prices seem to be the same for the whole banner (no store selection was shown). Note: Magento often has a GraphQL endpoint (`/graphql`); robots.txt does not forbid it, but I did not test it.

### 4.7 Adonis

| Item | Value |
|------|-------|
| Store | Adonis, Le Séville (Sainte-Catherine Ouest at Lambert-Closse) |
| Access method | none known. adonis.ca shows flyers and promotions, not a full catalogue. |
| Difficulty | **hard** (no shelf prices online). Home page returned Cloudflare 525 (site error) during the test. |
| robots.txt | `Allow: /` for all, with Cloudflare "Content-Signal: search=yes, ai-train=no, use=reference". Many AI crawlers (ClaudeBot, CCBot, ...) are disallowed by name. |
| Recommendation | Priority 8. Use Flipp for flyer prices only if Adonis appears there (it did not appear in the "lait" test), or manual entry. |

### 4.8 Épicerie Le Détour

No website prices found. Recommended: a small manual-entry CSV (or a form), or post prices to Open Food Facts Open Prices (section 5.4) so the data is open and reusable.

## 5. Third-party and open sources

### 5.1 Flipp (flyer aggregator)

- Works with a plain client. Tested: `GET https://backflipp.wishabi.com/flipp/items/search?locale=fr-ca&postal_code=H3K1A1&q=lait` returned 200 and 20 items.
- Merchants seen for H3K: Costco, IGA, Maxi, Metro, Provigo, Super C, Walmart, Marché Ami, Euro Marché, Club Entrepôt, Pharmaprix, and others.
- Item fields seen: `id` / `flyer_item_id`, `flyer_id`, `merchant_id`, `merchant_name`, `name` (for example `"lait aromatisé Québon"`), `current_price` (1.99), `original_price` (2.99, often null), `pre_price_text` ("à partir de"), `post_price_text`, `sale_story`, `valid_from`, `valid_to`, `brand_ids`, `_L1`/`_L2` (category), `clean_image_url`.
- Other endpoints (not tested): `https://backflipp.wishabi.com/flipp/flyers?locale=fr-ca&postal_code=H3K1A1` (list flyers) and `https://backflipp.wishabi.com/flipp/items/<id>` (item detail).
- Limits: **flyer (sale) prices only**, no unit price, no UPC, no size field, prices are per region (postal code), not per store.
- robots.txt for backflipp.wishabi.com allows `/flipp/`.
- Terms: the [Flipp terms of use](https://corp.flipp.com/terms-of-use/) (section 2.2) forbid to "scrape or otherwise obtain" content and to include it "in any database". License is "personal and non-commercial use". So Flipp use conflicts with its terms even if robots.txt allows it.
- Use: optional, to record weekly sale prices as a separate "flyer" field. Not for regular shelf prices.

### 5.2 Project Hammer (Jacob Filipp)

- Page: https://jacobfilipp.com/hammer/ (now points to ProjectHammer.org).
- Vendors: Voila, T&T, Loblaws, No Frills, Metro, Galleria, Walmart Canada, Save-On-Foods.
- Location: in-store-pickup prices for **one Toronto neighbourhood**. No Montreal or Quebec stores.
- Fields: `product` table (`id, concatted, vendor, product_name, units, brand, detail_url, sku, upc`) and `raw` table (`nowtime, current_price, old_price, price_per_unit, other, product_id`). CSV zip or SQLite.
- Use: not a source for Montreal prices. Useful as a model for the schema (keep `current_price`, `old_price`, `price_per_unit`, `upc`).

### 5.3 Statistics Canada

- Table 18-10-0245-01 "Monthly average retail prices for selected products": 110 products, 13 geographies (provinces), monthly, January 2017 to October 2026 (checked with the WDS API: `POST https://www150.statcan.gc.ca/t1/wds/rest/getCubeMetadata` body `[{"productId":18100245}]`, HTTP 200).
- Province level (Quebec) only, no store or banner. Open licence.
- Use: a baseline to compare the local basket against Quebec averages. Easy and fully allowed.

### 5.4 Open Food Facts "Open Prices"

- API: `https://prices.openfoodfacts.org/api/v1/` (tested `/locations`, HTTP 200). Crowdsourced prices with barcode, store (OpenStreetMap id) and date. Open database licence (ODbL).
- Montreal coverage is probably very small. But it is a good place to publish Le Détour prices or prices typed in by hand from receipts.

### 5.5 Paid scrapers (not recommended)

Apify actors exist for PC Express and Metro (for example https://apify.com/aitorsm/pcexpress-product-scraper and https://apify.com/zaiq/metro-canada-scraper, the latter through Instacart). They cost money and move the ToS problem to a third party. Listed only for completeness.

## 6. Recommended implementation order

1. **Avril** (easy, robots.txt allows product pages, works with `httpx`). Fixed list of product URLs.
2. **StatCan table 18-10-0245-01** (easy, open data) as a Quebec baseline.
3. **Manual entry for Le Détour** (CSV), optional upload to Open Prices.
4. **Maxi / Provigo**: first run the server probe. If maxi.ca product pages answer 200 from the server, parse product pages. Decide with the owner about the PC Express API (robots.txt forbids it).
5. **Super C / Metro**: run the server probe. If blocked, a Playwright adapter is the only path; ask the owner first.
6. **IGA**: same as Metro.
7. **Walmart**: product pages only (search is disallowed), only if the server is not blocked.
8. **Costco**: low value (online prices are not warehouse prices). Flyer or manual.
9. **Flipp** (optional, flyer prices): only if the owner accepts the ToS conflict.

For all adapters: identify the client honestly in the User-Agent, keep at least 5 seconds (better 30-60 s) between requests to the same host, spread the basket over the week, and stop at the first 403/429 instead of retrying.

## 7. Probe to run from the Debian server

Run this once from the server, to see which sites block its network. It sends one request per host.

```sh
UA="collect-prices/0.1 (personal non-commercial grocery price study)"
for u in \
  https://www.maxi.ca/fr \
  https://www.provigo.ca/fr \
  https://www.metro.ca/ \
  https://www.superc.ca/ \
  https://www.iga.net/ \
  https://www.walmart.ca/fr \
  https://avril.ca/fr ; do
  printf '%s ' "$u"; curl -s -o /dev/null -w '%{http_code}\n' -A "$UA" --max-time 30 "$u"; sleep 6
done
```

OpenStreetMap query to confirm the store list (retry when Overpass is up):

```
[out:json][timeout:90];
nwr["shop"~"supermarket|wholesale|health_food|grocery"](around:3500,45.4800,-73.5620);
out center tags;
```

Send it as `data=` to `https://overpass-api.de/api/interpreter`.

## 8. Open questions and legal / ToS concerns

- **Server network.** All blocks above may come from the research machine's data-centre network. The server probe decides how much browser automation is needed.
- **Loblaw API.** `api.pcexpress.ca/robots.txt` says `Disallow: /` for everyone except Googlebot. Using it means ignoring robots.txt. The static `x-apikey` is public but was not given to us for this use. Owner decision needed.
- **Headless browsers.** Passing a Cloudflare or Akamai JavaScript challenge with Playwright is close to "bypassing a technical protection". Canadian courts have looked badly on scraping that gets around protective measures (see [Torys summary](https://www.torys.com/our-latest-thinking/publications/2022/01/the-screen-scraping-risk-landscape-in-north-america) and the Century 21 v. Zoocasa case, [Mondaq summary](https://www.mondaq.com/canada/it-internet/150230/court-enforces-terms-of-use-against-website-scraper)). Owner decision needed.
- **Terms of use.** I could not read the terms of maxi.ca, metro.ca, superc.ca or iga.net (blocked). Most retail sites forbid automated collection in their terms. Flipp's terms explicitly forbid scraping and building databases. Someone should read each banner's "Conditions d'utilisation" in a browser.
- **Online vs shelf price.** Online grocery prices (Metro, IGA, Loblaw pickup) can be different from in-store shelf prices. The project goal is shelf prices, so record the source as "online price for store X" and spot-check some prices in the store.
- **Store ids.** The PC Express, Metro, Super C, IGA and Walmart store ids for the stores above are still unknown. Find them by hand in a browser (store locator URL) and put them in the configuration.
- **Unit prices.** Several sources (Avril, Flipp) give no unit price. The collector should compute unit price from price and package size, and store the site's own unit price separately when it exists.
