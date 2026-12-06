# Reference basket: source comparison and choice

Date of research: 2026-12-06.

## Goal

We collect grocery prices every week in supermarkets near Pointe-Saint-Charles, Montreal.
We need a fixed list of products. Each product must have a clear description, a quantity and a unit.
With this list, we can match store products and compare prices per kg, per L, per unit or per dozen.
We also want a public price series to compare our prices with the Quebec and Canada averages.

## Decision

- **Primary list: Health Canada, 2019 National Nutritious Food Basket (NNFB).** 61 food items.
  File: `src/collect_prices/data/reference/nnfb_2019_basket.csv`.
- **Benchmark: Statistics Canada table 18-10-0245-01, "Monthly average retail prices for selected products".**
  110 products (106 food, 4 non-food), monthly, Quebec and Canada series.
  File: `src/collect_prices/data/reference/statcan_18100245_products.csv`.

We map each NNFB item to the nearest StatCan product. 56 of 61 items have a StatCan product:
37 are an exact match and 19 are an approximate match. 5 items have no StatCan product
(white fish, ground turkey, beef inside round roast, quick oats, dinner rolls).

## Candidates

### 1. Health Canada, National Nutritious Food Basket, 2019 version

- Publisher: Health Canada (federal government).
- Pages: <https://www.canada.ca/en/health-canada/services/food-nutrition/food-nutrition-surveillance/national-nutritious-food-basket.html>
  and the item list <https://www.canada.ca/en/health-canada/services/food-nutrition/food-nutrition-surveillance/national-nutritious-food-basket/contents.html>
  (French: <https://www.canada.ca/fr/sante-canada/services/aliments-nutrition/surveillance-aliments-nutrition/panier-provisions-nutritif-canada/contenu.html>).
- Items: 61. Vegetables and fruit (28), protein foods (22), whole grain foods (8), unsaturated fats (3).
- Definition: brand-agnostic. Each item has a short name and a form (fresh, frozen, canned, dry) or a fat level (2% M.F.).
  The public page does **not** give purchase sizes. The reference guide and the costing spreadsheet,
  with purchase units and quantities per age and sex group, are only sent by email on request (nutrition@hc-sc.gc.ca).
- Update frequency: rarely. Versions in 1998, 2008 and 2019. The page was last changed in 2020.
- Format: HTML list only. No CSV.
- License: Canada.ca terms and conditions (<https://www.canada.ca/en/transparency/terms.html>).
  Reproduction for non-commercial use is allowed with attribution.
- Suitability: very good. It is the national standard to measure the cost of healthy eating.
  It is aligned with the 2019 Canada's food guide. Provinces and public health units use it.
  The items are basic foods that every supermarket sells, often as store brand.
  The weak point: we must define the purchase sizes ourselves.

### 2. Statistics Canada, table 18-10-0245-01, monthly average retail prices

- Publisher: Statistics Canada (federal government).
- Page: <https://www150.statcan.gc.ca/t1/tbl1/en/tv.action?pid=1810024501>
- Full table download (CSV, zip, about 1.7 MB, contains `18100245.csv` and `18100245_MetaData.csv`):
  <https://www150.statcan.gc.ca/n1/tbl/csv/18100245-eng.zip>
  (French version: <https://www150.statcan.gc.ca/n1/tbl/csv/18100245-fra.zip>).
- Method: <https://www150.statcan.gc.ca/n1/pub/62f0014m/62f0014m2022007-eng.htm>.
  Prices come from transaction (scanner) data of grocery retailers. Some products have a "specific size",
  for example 1 dozen eggs, or per kg. Other products have a "standardized size":
  for example, StatCan adjusts the price of a 400 g to 800 g block of cheese to 500 g. The `size_method` column of our CSV keeps this information.
- Items: 110 products (106 food, plus deodorant, toothpaste, shampoo, laundry detergent).
  Geography: Canada, the 10 provinces, Whitehorse and Yellowknife. No city level (no Montreal series).
- Period: January 2017 to October 2026 at the time of download. Monthly. New month about 5 weeks after the month ends.
- Definition: product name plus one size (for example "Canned tomatoes, 796 millilitres"). Brand-agnostic.
  Descriptions are broad: "Cereal, 400 grams" mixes all cereals. Fat level, variety and grade are not given.
- License: Statistics Canada Open Licence (<https://www.statcan.gc.ca/en/terms-conditions/open-licence>).
  Free reuse, including commercial, with attribution.
- Suitability: very good as a **benchmark**. It is machine readable, monthly, official, and has a Quebec series.
  It is less good as the primary list: some items are not "healthy basket" items (bacon, wieners, frozen pizza, cookies),
  some are broad categories, and it includes non-food items.
- StatCan warns that the average prices are not a pure price index: the product mix can change from month to month.

API alternative: the StatCan Web Data Service gives one series by vector ID, for example
`https://www150.statcan.gc.ca/t1/wds/rest/getDataFromVectorsAndLatestNPeriods` (POST, JSON body
`[{"vectorId":1159447154,"latestN":12}]` for eggs in Quebec). The zip file is simpler for a monthly batch job.

Quebec vector IDs: see column `vector_quebec` in `src/collect_prices/data/reference/statcan_18100245_products.csv`
(Canada: column `vector_canada`). Examples for Quebec:

- eggs, 1 dozen: `v1159447154`
- milk, 4 L: `v1159447149`
- bananas, per kg: `v1159447158`
- canned tomatoes, 796 ml: `v1353834525`
- tofu, 350 g: `v1458870101`

In the CSV file, filter on `GEO == "Quebec"` and on the `Products` column.
Note: some product names in the CSV end with a space (for example `"Brown rice, 900 grams "`). Trim before matching.

### 3. Alima (formerly Dispensaire diététique de Montréal), "Panier à provisions nutritif et économique" (PPNE)

- Publisher: Alima, Centre de nutrition sociale périnatale, a Montreal non-profit (not a government agency).
  The organization had the name "Dispensaire diététique de Montréal" (Montreal Diet Dispensary) until about 2023.
- Items: about 68 basic foods, chosen for nutrition and low cost, with Quebec food habits.
  The cost is collected in Montreal stores. Results for 2023-2024: 1,223 $ per month for a family of four.
  Source: <https://www.newswire.ca/fr/news-releases/il-en-coute-396-de-plus-par-annee-pour-manger-sainement-selon-les-resultats-du-panier-a-provisions-nutritif-et-economique-d-alima-892260912.html>
- Update frequency: yearly cost report.
- Format: PDF report and press release. We did not find a public, machine-readable item list with sizes.
- License: not stated. Assume all rights reserved.
- Suitability: the most local source (Montreal), but the item list is not open. It is a good **total cost
  benchmark** for Montreal (monthly cost for a family), not a product list. We can ask Alima for the list.

### 4. Provincial and local NNFB adaptations

- Ontario Nutritious Food Basket (Ontario public health units, adapted from the NNFB). The public health units
  updated item descriptions and purchase sizes for the 2019 NNFB in 2020. The Ontario Data Catalogue entry
  (<https://data.ontario.ca/dataset/nutritious-food-basket-nfb>) has no files and "Licence Not Specified".
- Alberta (Edmonton) Nutritious Food Basket price reports on <https://open.alberta.ca/> (PDF, 2008 basket).
- Suitability: useful to check purchase sizes, but not for Quebec and not machine readable.

### 5. Other Quebec sources

- MAPAQ (Quebec ministry of agriculture) and Institut de la statistique du Québec (ISQ) publish food spending
  and price index analysis (they reuse the StatCan consumer price index). We did not find a product-level basket
  with sizes from them.
- INSPQ and the Montreal public health department use the Alima PPNE cost for food affordability reports.

## Rationale for the choice

1. The NNFB is the national, government standard for a healthy basic grocery list. The items are brand-agnostic
   and are sold in every supermarket. The French names are official.
2. StatCan gives what the NNFB does not give: a standard size for most items, an open license, a monthly
   Quebec series and a machine-readable file. Since 2022, StatCan added many NNFB items to its table
   (tofu, hummus, soy beverage, frozen spinach, canned peaches and pears, squash, sunflower seeds, brown rice).
3. Combining the two gives a precise list (NNFB) with sizes and a benchmark (StatCan).
4. Alima PPNE is more local, but its list is not public and its license is unknown.

## How we defined the sizes

- Column `size_basis = statcan`: we use the StatCan size for the matched product (53 items).
- Column `size_basis = proposed`: no matching StatCan size. We chose a common package size in Quebec
  supermarkets (8 items). These sizes are our choice, not Health Canada's.
- The `reference_quantity` is the typical package to look for. We compare prices with `normalization_unit`
  (price per kg, per L, per unit or per dozen). A store package of a different size is still valid:
  we compute its price per normalization unit.
- Column `statcan_match`: `exact` means the StatCan product is the same food. `approx` means the StatCan
  product is broader or close (for example "Block cheese" for mozzarella, "Canned beans and lentils" for chickpeas).
  Use `approx` benchmarks with care.

## Files

- `src/collect_prices/data/reference/nnfb_2019_basket.csv`: 61 items. Columns: `item_id`, `official_name` (official Health Canada name),
  `name_en`, `name_fr`, `category`, `reference_quantity`, `reference_unit`, `normalization_unit`, `size_basis`,
  `statcan_product`, `statcan_match`, `statcan_vector_quebec`, `statcan_vector_canada`, `notes`.
- `src/collect_prices/data/reference/statcan_18100245_products.csv`: 110 StatCan products. Columns: `statcan_member_id`,
  `product_name`, `size_quantity`, `size_unit`, `normalization_unit`, `size_method`, `is_food`,
  `vector_quebec`, `vector_canada`, `latest_ref_date`, `latest_price_quebec_cad`, `latest_price_canada_cad`
  (latest values: October 2026).

## Open questions

1. Ask Health Canada (nutrition@hc-sc.gc.ca) for the NNFB reference guide and costing spreadsheet.
   It has the official purchase units and weekly quantities per age and sex group. With it, we can replace our
   proposed sizes and compute a weekly basket cost for a reference family.
2. Ask Alima for the PPNE item list, to check Quebec-specific items and to compare our total cost with theirs.
3. Optional extension: add popular StatCan items that are not in the NNFB (butter, white bread, coffee, ground beef,
   chicken breasts) to make the list closer to a "typical" Quebec shopping cart. The NNFB is a healthy basic basket,
   not an average cart.
