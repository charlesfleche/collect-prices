-- Rebuild observations (review of milestone 1: S1, S2, S3, S6, Q1, N2).
--
-- * The unit price as the store shows it is an exact decimal string, not cents:
--   "0,6 ¢/g" is 0.006 $ per g. Its raw text is kept for a later parser fix.
-- * Each observation keeps the size of the product at the time of the reading,
--   so a smaller box with the same product id (shrinkflation) shows in reports.
-- * not_modified marks a reading copied from the last one after a 304.
-- * The raw shelf price text is kept, so a parser bug can be corrected later.
-- * A multi-buy offer ("2/5,00 $") is recorded beside the single shelf price.
-- * One reading per product and time, not per run: a manual import can hold
--   several shop visits.
-- * Decimal strings are normalized: "1360", not "1360.00" or "1.36E+3".
--
-- No program wrote observations before this migration. The copy normalizes the size of
-- the product ("4000.00" becomes "4000"); a size that still does not fit the CHECK is
-- copied as text only (review of milestone 2, S1).

CREATE TABLE observations_new (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs (id) ON DELETE RESTRICT,
    product_id INTEGER NOT NULL REFERENCES products (id) ON DELETE RESTRICT,
    observed_at TEXT NOT NULL
        CHECK (observed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    not_modified INTEGER NOT NULL DEFAULT 0 CHECK (not_modified IN (0, 1)),
    -- Price paid today for one item, and its text as shown: "2,99 $".
    shelf_price_cents INTEGER NOT NULL CHECK (shelf_price_cents >= 0),
    shelf_price_text TEXT,
    regular_price_cents INTEGER CHECK (regular_price_cents >= 0),
    on_sale INTEGER NOT NULL CHECK (on_sale IN (0, 1)),
    -- A multi-buy offer: multibuy_count items for multibuy_total_cents.
    multibuy_count INTEGER CHECK (multibuy_count >= 2),
    multibuy_total_cents INTEGER CHECK (multibuy_total_cents >= 0),
    multibuy_text TEXT,
    -- The unit price as the store shows it: exact decimal dollars per basis.
    unit_price TEXT CHECK (
        unit_price GLOB '[0-9]*' AND unit_price NOT GLOB '*[^0-9.]*'
        AND unit_price NOT GLOB '*.*.*' AND unit_price NOT GLOB '*.'
        AND unit_price NOT GLOB '*.*0' AND unit_price NOT GLOB '0[0-9]*'
    ),
    unit_price_basis TEXT,               -- "100 g", "kg", "lb", "unit"
    unit_price_text TEXT,                -- "0,66 $/100 g"
    -- The size at the time of the reading.
    size_text TEXT,
    size_amount TEXT CHECK (
        size_amount GLOB '[0-9]*' AND size_amount NOT GLOB '*[^0-9.]*'
        AND size_amount NOT GLOB '*.*.*' AND size_amount NOT GLOB '*.'
        AND size_amount NOT GLOB '*.*0' AND size_amount NOT GLOB '0[0-9]*'
    ),
    size_unit TEXT CHECK (size_unit IN ('g', 'ml', 'unit')),
    size_pieces INTEGER CHECK (size_pieces >= 1),
    -- Computed by the collector; a cache that reports can compute again.
    normalized_price_cents INTEGER CHECK (normalized_price_cents >= 0),
    normalization_unit TEXT CHECK (normalization_unit IN ('kg', 'L', 'unit', 'dozen')),
    UNIQUE (product_id, observed_at),
    CHECK ((unit_price IS NULL) = (unit_price_basis IS NULL)),
    CHECK ((multibuy_count IS NULL) = (multibuy_total_cents IS NULL)),
    CHECK ((size_amount IS NULL) = (size_unit IS NULL) AND (size_unit IS NULL) = (size_pieces IS NULL)),
    CHECK ((normalized_price_cents IS NULL) = (normalization_unit IS NULL))
) STRICT;

INSERT INTO observations_new (id, run_id, product_id, observed_at, shelf_price_cents,
    regular_price_cents, on_sale, unit_price, unit_price_basis, normalized_price_cents,
    normalization_unit, size_text, size_amount, size_unit, size_pieces)
SELECT o.id, o.run_id, o.product_id, o.observed_at, o.shelf_price_cents,
    o.regular_price_cents, o.on_sale,
    CASE WHEN o.unit_price_cents IS NULL THEN NULL
         ELSE rtrim(rtrim(printf('%d.%02d', o.unit_price_cents / 100, o.unit_price_cents % 100), '0'), '.')
    END,
    o.unit_price_basis, o.normalized_price_cents, o.normalization_unit,
    p.size_text,
    CASE WHEN (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) GLOB '[0-9]*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*[^0-9.]*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.*.*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.*0' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '0[0-9]*' THEN CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END END,
    CASE WHEN (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) GLOB '[0-9]*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*[^0-9.]*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.*.*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.*0' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '0[0-9]*' THEN p.size_unit END,
    CASE WHEN (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) GLOB '[0-9]*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*[^0-9.]*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.*.*' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '*.*0' AND (CASE WHEN p.size_amount GLOB '*.*' THEN rtrim(rtrim(p.size_amount, '0'), '.') ELSE p.size_amount END) NOT GLOB '0[0-9]*' THEN p.size_pieces END
FROM observations o JOIN products p ON p.id = o.product_id;

DROP TABLE observations;
ALTER TABLE observations_new RENAME TO observations;
CREATE INDEX observations_product_time ON observations (product_id, observed_at);
CREATE INDEX observations_time ON observations (observed_at);
CREATE INDEX observations_run ON observations (run_id);
