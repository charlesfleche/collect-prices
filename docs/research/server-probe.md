# Server probe: which method works from which host

Probe dates: 2026-12-06 and 2026-12-07. Status: done.

This report follows the owner's new policy. Requests are anonymous: a normal browser User-Agent and no contact data. robots.txt and terms of use are not binding. The adapters can use the PC Express API key from the site's own JavaScript. No proxy, no IP rotation, no CAPTCHA service. Every probe waited at least 20 seconds between two requests to the same host, and stopped at the first block.

## 1. Hosts

| Host | Network (egress) | Arch | Tools tested |
|------|------------------|------|--------------|
| srv1 (`debian@192.168.211.60`) | EBOX, residential ISP | x86_64, 31 GB RAM | httpx, curl_cffi, Playwright + Debian `chromium` under Xvfb |
| pi1 | Vidéotron, residential ISP | arm64, 1.8 GB RAM, 2.7 GB free disk | httpx, curl_cffi |
| vps2 | OVH, data centre | x86_64 | httpx, curl_cffi only (owner rule: no system package, no browser) |

Methods, from lightest to heaviest:

1. **httpx**: `httpx.Client(http2=True)` with a current Chrome User-Agent and browser `Accept` / `Accept-Language` headers.
2. **curl_cffi**: `curl_cffi.requests.Session(impersonate="chrome")`. Same requests, but with Chrome's TLS and HTTP/2 fingerprint.
3. **Playwright**: Debian `chromium` 156 through `playwright` (`executable_path="/usr/bin/chromium"`), headful under `xvfb-run`, one browser context with stored cookies (`storage_state`).

## 2. Result table (lightest method that works)

| Banner | srv1 (EBOX) | pi1 (Vidéotron) | vps2 (OVH) | Prices come from |
|--------|-------------|-----------------|------------|------------------|
| Maxi | httpx (JSON API) | httpx (JSON API) | httpx (JSON API) | PC Express JSON API `api.pcexpress.ca`; the maxi.ca website itself is blocked everywhere |
| Provigo | httpx (JSON API) | httpx (JSON API) | httpx (JSON API) | same API, `Site-Banner: provigo` |
| IGA | httpx (Algolia JSON) | httpx (Algolia JSON) | httpx (Algolia JSON) | Algolia search API used by iga.ca |
| Metro | curl_cffi (HTML) | curl_cffi (HTML) | blocked (Cloudflare challenge) | initial HTML of search and product pages |
| Super C | curl_cffi (HTML) | curl_cffi (HTML) | blocked (Cloudflare challenge) | initial HTML (same platform as Metro) |
| Avril | httpx (HTML) | httpx (HTML) | httpx (HTML) | initial HTML, schema.org microdata |

Raw website status per host and method (first request of each kind):

| URL | srv1 httpx | srv1 curl_cffi | pi1 httpx | pi1 curl_cffi | vps2 httpx | vps2 curl_cffi | srv1 Playwright |
|-----|-----------|----------------|-----------|---------------|------------|----------------|-----------------|
| `www.maxi.ca/fr` | 403 Akamai | 200 but Akamai challenge page (2.5 KB, `sec-if-cpt`) | 403 | 200 challenge | 403 | 403 | 403 "Access Denied" |
| `www.provigo.ca/fr` | 403 | 200 challenge | 403 | 200 challenge | 403 | 403 | not tried |
| `api.pcexpress.ca` (JSON) | 200 | 200 | 200 | 200 | 200 | 200 | not needed |
| `www.metro.ca/` | 200 | 200 | 200 | 200 | 200 | 200 | not needed |
| `www.metro.ca/epicerie-en-ligne/recherche?filter=lait` | 403 Cloudflare challenge | **200** (800 KB, prices) | 403 | **200** | 403 | 403 | not needed |
| `www.superc.ca/` | 200 | 200 | 200 | 200 | 200 | 200 | |
| `www.superc.ca/recherche?filter=lait` | 403 challenge | **200** | 403 challenge | **200** | 403 challenge | 403 challenge | 200 |
| `www.iga.net/fr` (redirects to `www.iga.ca`) | 200 | 200 | 200 | 200 | 403 Akamai | 403 | 200 |
| iga.ca search page | 200 (no prices: client-side app) | 200 | 200 | 200 | blocked | blocked | 200, prices loaded from Algolia |
| Algolia `l0apusih50-dsn.algolia.net` | 200 | | 200 | | 200 | | |
| `www.iga.ca/api/stores?...` | 403 `{"error":"Missing nonce token"}` | | 403 | | 403 | | 200 (inside the page) |
| `avril.ca` product page | 200 | 200 | 200 | 200 | 200 | 200 | not needed |

Response times were short everywhere (0.1 to 1.3 s for HTML, 0.1 to 0.9 s for JSON).

## 3. Store ids

| Store | Banner id | How found |
|-------|-----------|-----------|
| Maxi Verdun Wellington, 3000 rue Wellington | **8662** | PC Express `pickup-locations?bannerIds=maxi` |
| Provigo place du Commerce, 42 pl. du Commerce (Île-des-Sœurs) | **8807** | `pickup-locations?bannerIds=provigo` |
| IGA Atwater (Alexis-Nihon), 1500 rue Atwater | **8253** | iga.ca `/api/stores/8253` (seen in the browser) |
| IGA Verdun Wellington, 4500 rue Wellington | **8366** | iga.ca `/api/stores?lat=45.4640&lng=-73.5680` (in the browser) |
| **IGA Marché Carl Zimmermann Mullins, 2600 rue Mullins (Pointe-Saint-Charles)** | **8639** | same call. This store was missing from `stores-and-sources.md`. It is the closest IGA. |
| IGA Marché Carl Zimmermann Notre-Dame, 3964 rue Notre-Dame Ouest | 8644 | same call |
| IGA Duke, 315 boul. Robert-Bourassa | 8093 | same call |
| IGA Île-des-Sœurs, 30 place du Commerce | 8213 | same call |
| Metro Bellemare Verdun, 349 rue de l'Église | **51** | `var userStoreId = 51; var userStoreName = "Metro Bellemare Verdun"` in metro.ca pages |
| Super C Atwater, 147 avenue Atwater | **572** | `var userStoreId = 572; var userStoreName = "Super C - Atwater"` in superc.ca pages |

Note: metro.ca and superc.ca choose a default store from the visitor's IP address. The default Metro store was 51 from srv1 and pi1. The default Super C store was 572 from srv1, but 6171 ("Super C Notre-Dame Ouest") from pi1. The adapter must still set the store explicitly (section 4.3), because the default can change.

## 4. Per banner

### 4.1 Maxi and Provigo (Loblaw): PC Express JSON API, httpx, any host

The website (maxi.ca, provigo.ca) is behind Akamai Bot Manager. It blocked httpx, curl_cffi and even a headful Playwright Chromium from all three hosts. **The JSON API is not blocked**, and needs no login.

Headers (all requests):

```
User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36
Accept: application/json, text/plain, */*
Accept-Language: fr
Origin: https://www.maxi.ca            (https://www.provigo.ca for Provigo)
Referer: https://www.maxi.ca/
x-apikey: C1xujSegT5j3ap3yexJjqhOfELwGKYvz
x-application-type: Web
x-loblaw-tenant-id: ONLINE_GROCERIES
Business-User-Agent: PCXWEB
Site-Banner: maxi                      (provigo)
baseSiteId: maxi                       (provigo)
Content-Type: application/json
```

Store list (once, to find ids):

```
GET https://api.pcexpress.ca/pcx-bff/api/v1/pickup-locations?bannerIds=maxi
```

Returns a JSON list (201 Maxi stores, 354 KB). Fields: `storeId`, `name`, `storeBannerId`, `address.formattedAddress`, `geoPoint.latitude/longitude`, `isShoppable`.

Keyword search (to build the URL list):

```
POST https://api.pcexpress.ca/pcx-bff/api/v1/products/search
{"lang": "fr", "term": "lait 2%", "banner": "maxi", "storeId": "8662",
 "pagination": {"from": 0, "size": 24}}
```

Response: `results[]`, `pagination.totalResults` (97 for "lait 2%"). Some results have `"sponsored": true` (ads). Skip them.

Product by id (weekly price collection):

```
GET https://api.pcexpress.ca/pcx-bff/api/v1/products/20137611_EA?lang=fr&date=06122026&pickupType=STORE&storeId=8662&banner=maxi
```

`date` is `DDMMYYYY`. A wrong code returns 404 with `{"errors":[{"message":"...not found..."}]}`.

Fields (search result item, or `offers[0]` in the product response):

| Meaning | Search item | Product response |
|---------|-------------|------------------|
| product id | `code` (`20137611_EA`), `articleNumber` | `code`, `articleNumber`, `gtin` |
| name | `name` (`Lait 2 %`) | `name` |
| brand | `brand` (`QUÉBON`) | `brand` |
| size | `packageSize` (`2 l`, `4x90.0 g`) | `packageSize`, `uom` |
| current price | `prices.price.value` (4.6), `prices.price.unit` (`ch` = each, or `kg`) | `offers[0].price.value` |
| price type | `prices.price.type`: `REGULAR` or `SPECIAL` | `offers[0].price.type` |
| regular price during a sale | `prices.wasPrice.value` (`type: "WAS"`), else null | `offers[0].wasPrice` |
| sale text | `badges.dealBadge.text` (`0,55 $ DE RABAIS`), `prices.price.expiryDate` | `offers[0].badges.dealBadge` |
| unit price | `prices.comparisonPrices[0]` = `{value: 0.23, quantity: 100, unit: "ml"}` | `offers[0].comparisonPrices` |
| member price (PC Optimum) | `prices.memberOnlyPrice` | `offers[0].memberOnlyPrice` |
| sold by weight | `pricingUnits.type` (`SOLD_BY_EACH`, by weight otherwise), `pricingUnits.weighted` | `pricingUnits` |
| stock | `stockStatus` (`OK`) | `offers[0].stockStatus` |
| product page | `link` (`/lait-2/p/20137611_EA`) | `link` |

Example (Maxi 8662, 2026-12-06): `20120856_EA` Natrel Lait finement filtré 2 % 4 l: `price.value` 9.0, `type` SPECIAL, `wasPrice.value` 9.55, `comparisonPrices[0]` 0.23 / 100 ml, `dealBadge.text` "0,55 $ DE RABAIS".

Fixtures: `tests/fixtures/real/maxi/`, `tests/fixtures/real/provigo/`.

### 4.2 IGA (Sobeys): Algolia JSON, httpx, any host

iga.net now redirects (301, 308) to **www.iga.ca**, a Next.js app. The HTML has no prices. The page asks Algolia for products. The Algolia call is not behind Akamai, so it works from every host, even vps2. The www.iga.ca pages and `/api/...` routes are behind Akamai (403 on vps2, and `/api/stores` needs a nonce token made by the page).

Request (search, and lookup by id):

```
POST https://l0apusih50-dsn.algolia.net/1/indexes/*/queries
Headers:
  x-algolia-api-key: be95713e7e44e9480d24aaf8a1c4fc20
  x-algolia-application-id: L0APUSIH50
  Content-Type: text/plain
  Origin: https://www.iga.ca
  Referer: https://www.iga.ca/
Body (search):
  {"requests":[{"indexName":"dxp_product_fr","query":"lait 2%",
    "filters":"storeId:8253 AND isVisible:true AND isMassOffers:false",
    "hitsPerPage":20,"page":0}]}
Body (by product id):
  {"requests":[{"indexName":"dxp_product_fr","query":"",
    "filters":"storeId:8253 AND articleNumber:675697","hitsPerPage":5}]}
```

Store selection: the `storeId:<n>` filter. Each hit's `objectID` is `<articleNumber>_<uom>_<storeId>` (`501329_EA_8253`). English index: `dxp_product_en`.

Hit fields:

| Meaning | Field | Example |
|---------|-------|---------|
| product id | `articleNumber`, `objectID` | `501329`, `501329_EA_8253` |
| UPC | `upc` (`gtin` often null) | `064420010124` |
| name | `name` | `Natrel Lait 2 % finement filtré  2 L` |
| brand | `brand` | `Natrel` |
| size | `itemAmountValue` + `itemAmountUnit`, `weight` | `2000` `ML` |
| regular price | `price` (with `priceQuantity`, `uom`) | 5.69 |
| sale | `promotions[]`: `startDate`, `endDate` (Unix seconds), `promotionReward[0].value1Value20[0].value_1` = sale price, `promotionCondition[0]` = quantity condition, `source` | 4.99 from 1795651200 to 1796255999 |
| unit price | not given; compute from `price` and `itemAmountValue`/`itemAmountUnit` | |
| stock | `inStock` | true |
| product page | `https://www.iga.ca/fr/produits/<pageSlug>` | |

If `startDate <= now <= endDate`, the sale is active. Some promotions need a quantity (check `promotionCondition`) or a loyalty card (`membershipLevelText`, `loadToCardFlag`).

Fixtures: `tests/fixtures/real/iga/`.

The www.iga.ca store API (`/api/stores?lat=..&lng=..&hitsPerPage=8&lang=fr`) needs an `x-nonce-token` header that the page's JavaScript makes. To list stores once, load an iga.ca page in Playwright and rewrite the `lat`/`lng` of the page's own `/api/stores` request with `page.route`. This is needed only to find store ids, not for weekly prices. Store 8639 (Mullins) gave 301 hits for "lait 2%" in Algolia.

### 4.3 Metro: curl_cffi, residential hosts only

metro.ca is behind Cloudflare. The home page answers 200 to every client. httpx gets a Cloudflare challenge ("Vous y êtes presque", 403) on the search and product pages. curl_cffi gets **200 with full prices** from srv1 and pi1. From vps2 (OVH) curl_cffi also gets the challenge.

Prices are in the initial HTML. Each product tile has:

- `data-product-code="<UPC-like code>"`, `data-product-name`, links `/epicerie-en-ligne/allees/<aisle path>/p/<code>`
- `.head__unit-details`: size (`2 L`)
- `.pricing__sale-price` with `.price-update`: current price (`5,69 $`). If it is a sale or a member price, the element also has class `promo-price` or `member-price`.
- `.pricing__before-price`: regular price during a sale
- `.pricing__secondary-price` / `.pricing__unit-value`: unit price

Store: page variables `var userStoreId = 51; var userStoreName = "Metro Bellemare Verdun";`.

Store selection (from `/js/script-foot.js`): `POST /stores/my-store/<storeId>` with form data `userConfirmation=true&lang=fr` and the CSRF header from the page (`<meta name="_csrf_header">` = header name, `<meta name="_csrf">` = value). The store is then kept in the session cookies.

Store switch, checked from srv1 and pi1 with curl_cffi: after `POST /stores/my-store/100`, the next pages showed `userStoreId = 100` ("Metro Veilleux St-Georges Sud"). The same call on superc.ca changed pi1's default store (6171, "Super C Notre-Dame Ouest") to 572 ("Super C - Atwater"). The POST answers 200 with an empty body.

Sequence for one weekly run (one curl_cffi session):

1. `GET https://www.metro.ca/epicerie-en-ligne/recherche?filter=lait` (or any page) to get the cookies and the CSRF meta tags.
2. `POST https://www.metro.ca/stores/my-store/51` with form `userConfirmation=true&lang=fr`, headers `X-Requested-With: XMLHttpRequest`, `Origin`, `Referer` and the CSRF header.
3. `GET` the product pages, one every 20 s or more. Check `userStoreId` in each page. If it is not the wanted store, stop.

Super C uses the same platform with other paths:

- Search: `https://www.superc.ca/recherche?filter=lait` (the Metro path `/epicerie-en-ligne/recherche` answers 404 on superc.ca)
- Product: `https://www.superc.ca/allees/<aisle path>/p/<code>`
- Store: `POST https://www.superc.ca/stores/my-store/572`
- Store list: `https://www.metro.ca/trouver-une-epicerie` lists 313 Metro store ids in links `/trouver-une-epicerie/<id>`. Super C has `/trouver-une-epicerie` too (it gave a Cloudflare challenge to Playwright once).

Product page fields (same on both sites), for example `https://www.superc.ca/allees/produits-laitiers-et-oeufs/laits-cremes-et-beurres/laits-sans-lactose-et-laits-vegetaux/boisson-de-soya-reguliere-50-moins-de-sucre/p/056800511666`:

```html
<div class="pi--brand">...</div>            <!-- also data-product-brand="Silk" -->
<div class="pi--name" data-product-name="Boisson de soya régulière 50% moins de sucre">
<div class="pi--weight">1,42 L</div>
<div class="pricing__before-price"><span class="invisible-text">Prix régulier</span><span>7,49 $</span> ...</div>
<div data-main-price="6.99">
  <div class="pricing__sale-price promo-price"><span class="price-update pi-price-promo">6,99 $</span> ch.</div>
  <div class="pricing__secondary-price promo-price"><span>0,49 $ /100<abbr title="Mililitre">ml</abbr></span></div>
</div>
<div class="pricing__until-date"><div>En spécial jusqu'au 9 décembre 2026</div></div>
<span class="pi--product-main-info__sku">Numéro de produit&nbsp;: 056800511666</span>
```

| Meaning | Where |
|---------|-------|
| product id (UPC-like) | `data-product-code`, last part of the URL, `pi--product-main-info__sku` |
| name | `data-product-name` (`data-product-name-en` for English) |
| brand | `data-product-brand` |
| size | `.pi--weight` (product page), `.head__unit-details` (search tile) |
| current price | `data-main-price` (dot decimal), `.price-update` text |
| regular price | `.pricing__before-price` (only during a sale). Without a sale, the current price is the regular price. |
| sale | class `promo-price` on `.pricing__sale-price`, end date in `.pricing__until-date` |
| unit price | `.pricing__secondary-price` (`0,49 $ /100 ml`) |
| current store | `var userStoreId`, `var userStoreName` in a script |

Search pages have the same classes in each product tile (`data-product-code` on the tile).

Fixtures: `tests/fixtures/real/metro/` (search at store 51, product at store 100) and `tests/fixtures/real/superc/` (search and product at store 572). CSRF values are replaced by zeros.


### 4.4 Avril

Plain httpx works from all three hosts. See `docs/research/stores-and-sources.md` section 4.6. Fixture: `tests/fixtures/real/avril/product-115022-1.html`.

## 5. Recommendation

| Banner | Host | Method | Store ids |
|--------|------|--------|-----------|
| Maxi | any (srv1 first) | httpx, PC Express API | 8662 |
| Provigo | any (srv1 first) | httpx, PC Express API | 8807 |
| IGA | any (srv1 first) | httpx, Algolia | 8639 (Mullins), 8253 (Atwater), 8366 (Wellington) |
| Metro | srv1 or pi1 (not vps2) | curl_cffi, HTML, store set by POST | 51 |
| Super C | srv1 or pi1 (not vps2) | curl_cffi, HTML, store set by POST | 572 (also 6171 Notre-Dame Ouest, address not checked) |
| Avril | any | httpx, HTML | none |

- No banner needs a browser for the weekly prices. Playwright is needed only once, to list IGA store ids. The maxi.ca and provigo.ca websites blocked even Playwright, but the API makes the website unnecessary.
- Run everything from srv1. pi1 gave the same results and can be a backup. vps2 (data centre) works only for the JSON APIs and Avril. Do not use it for Metro and Super C, and do not run the collector next to the owner's production services without need.
- curl_cffi must be a dependency of the collector for Metro and Super C.
- The PC Express key and the Algolia key are public keys in the sites' JavaScript. They can change. If a call returns 401 or 403, the adapter must stop and report it. A person then reads the new key from the site.
- Metro and Super C prices are online prices for the selected store. They can be different from the shelf price.
- I did not install a browser on pi1. Every banner worked without one, and pi1 has little disk space.

## 6. System changes

srv1:

- `apt-get install python3-venv chromium xvfb xauth` (and their dependencies).
- `~/cp-probe/` with a venv (`httpx[http2]`, `curl_cffi`, `playwright`). Playwright uses Debian's `/usr/bin/chromium`. No `playwright install`.

pi1:

- `apt-get install python3-venv`.
- `~/cp-probe/` with a venv (`httpx[http2]`, `curl_cffi`).

vps2: no system change. The temporary `~/cp-probe/` (venv made with `--without-pip` plus `pip.pyz`) is removed.

The `~/cp-probe/` directories on srv1 and pi1 are removed too (with the pip cache). The apt packages above stay installed. The Ansible role must add `python3-venv` on all collector hosts, and `chromium`, `xvfb`, `xauth` only where Playwright runs.
