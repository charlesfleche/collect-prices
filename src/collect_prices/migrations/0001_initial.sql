-- Initial schema: the data model of docs/architecture.md.
--
-- Conventions:
-- * STRICT tables: SQLite refuses a value of the wrong type.
-- * Money is an INTEGER number of cents: exact, and SUM, MIN and ORDER BY work in SQL.
-- * Quantities are TEXT decimal strings (Python Decimal), in the base unit g, ml or unit.
-- * Timestamps are TEXT in UTC, 'YYYY-MM-DDTHH:MM:SSZ', so text order is time order.
--   The CHECK constraints keep every writer to this one format.
-- * Rows that other rows reference are never deleted (ON DELETE RESTRICT): the history
--   of observations must stay complete. A basket item that leaves the list is inactive.

CREATE TABLE sources (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,            -- the [sources.<key>] name of the configuration
    banner TEXT NOT NULL,                -- "Avril", "Maxi"
    store_name TEXT NOT NULL,            -- "Avril Verdun"
    address TEXT,
    website_store_id TEXT,               -- the identifier the website uses, if any
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
) STRICT;

CREATE TABLE basket_items (
    item_id TEXT PRIMARY KEY,            -- "milk_2pct"
    official_name TEXT NOT NULL,         -- Health Canada name (CSV column source_id)
    name_en TEXT NOT NULL,
    name_fr TEXT NOT NULL,
    category TEXT NOT NULL,
    reference_quantity TEXT NOT NULL,    -- decimal string, "1.36"
    reference_unit TEXT NOT NULL,        -- "kg"
    normalization_unit TEXT NOT NULL CHECK (normalization_unit IN ('kg', 'L', 'unit', 'dozen')),
    size_basis TEXT NOT NULL CHECK (size_basis IN ('statcan', 'proposed')),
    statcan_product TEXT,
    statcan_match TEXT NOT NULL CHECK (statcan_match IN ('exact', 'approx', 'none')),
    statcan_vector_quebec TEXT,
    statcan_vector_canada TEXT,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL
        CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    updated_at TEXT NOT NULL
        CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    CHECK ((statcan_match = 'none') = (statcan_product IS NULL))
) STRICT;

CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources (id) ON DELETE RESTRICT,
    source_product_id TEXT NOT NULL,     -- the product id of the website, or a manual code
    name TEXT NOT NULL,
    brand TEXT,
    size_text TEXT,                      -- as the source shows it: "12 x 355 mL", "/lb"
    size_amount TEXT,                    -- parsed total, decimal string in size_unit
    size_unit TEXT CHECK (size_unit IN ('g', 'ml', 'unit')),
    size_pieces INTEGER CHECK (size_pieces >= 1),
    url TEXT,
    first_seen_at TEXT NOT NULL
        CHECK (first_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    last_seen_at TEXT NOT NULL
        CHECK (last_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    UNIQUE (source_id, source_product_id),
    -- A parsed size is complete or absent.
    CHECK ((size_amount IS NULL) = (size_unit IS NULL) AND (size_unit IS NULL) = (size_pieces IS NULL))
) STRICT;

CREATE TABLE item_matches (
    id INTEGER PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES basket_items (item_id) ON DELETE RESTRICT,
    product_id INTEGER NOT NULL REFERENCES products (id) ON DELETE RESTRICT,
    -- exact: the product is the basket item. approx: a close substitute (other size,
    -- other variety) that a person accepted for the comparison.
    confidence TEXT NOT NULL CHECK (confidence IN ('exact', 'approx')),
    accepted_by TEXT NOT NULL,
    accepted_at TEXT NOT NULL
        CHECK (accepted_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    UNIQUE (item_id, product_id)
) STRICT;
CREATE INDEX item_matches_product ON item_matches (product_id);

CREATE TABLE runs (
    id INTEGER PRIMARY KEY,
    command TEXT NOT NULL,               -- "collect", "import-manual"
    started_at TEXT NOT NULL
        CHECK (started_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    finished_at TEXT
        CHECK (finished_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'ok', 'partial', 'failed')),
    observations_count INTEGER NOT NULL DEFAULT 0 CHECK (observations_count >= 0),
    errors_count INTEGER NOT NULL DEFAULT 0 CHECK (errors_count >= 0),
    error_text TEXT,
    CHECK ((status = 'running') = (finished_at IS NULL))
) STRICT;
CREATE INDEX runs_started_at ON runs (started_at);

CREATE TABLE observations (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs (id) ON DELETE RESTRICT,
    product_id INTEGER NOT NULL REFERENCES products (id) ON DELETE RESTRICT,
    observed_at TEXT NOT NULL
        CHECK (observed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    shelf_price_cents INTEGER NOT NULL CHECK (shelf_price_cents >= 0),     -- price paid today
    regular_price_cents INTEGER CHECK (regular_price_cents >= 0),          -- price without the sale
    on_sale INTEGER NOT NULL CHECK (on_sale IN (0, 1)),
    -- The unit price as the store shows it, and its basis: "100 g", "kg", "lb", "unit".
    unit_price_cents INTEGER CHECK (unit_price_cents >= 0),
    unit_price_basis TEXT,
    -- Computed by the collector from the shelf price and the product size. A cache:
    -- reports can compute it again when the normalization rules change.
    normalized_price_cents INTEGER CHECK (normalized_price_cents >= 0),
    normalization_unit TEXT CHECK (normalization_unit IN ('kg', 'L', 'unit', 'dozen')),
    UNIQUE (run_id, product_id),
    CHECK ((unit_price_cents IS NULL) = (unit_price_basis IS NULL)),
    CHECK ((normalized_price_cents IS NULL) = (normalization_unit IS NULL))
) STRICT;
-- Time series of one product, and reports by period.
CREATE INDEX observations_product_time ON observations (product_id, observed_at);
CREATE INDEX observations_time ON observations (observed_at);

CREATE TABLE benchmark_prices (
    id INTEGER PRIMARY KEY,
    statcan_product TEXT NOT NULL,       -- product name, trimmed: "Eggs, 1 dozen"
    geography TEXT NOT NULL,             -- "Quebec", "Canada"
    ref_month TEXT NOT NULL CHECK (ref_month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'),
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    vector TEXT,                         -- "v1159447154"
    imported_at TEXT NOT NULL
        CHECK (imported_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    UNIQUE (statcan_product, geography, ref_month)
) STRICT;
