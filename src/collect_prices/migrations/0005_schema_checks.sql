-- Schema clean-up after the review of milestone 2.
--
-- * products.size_amount gets the same CHECK as observations.size_amount: a normalized
--   plain decimal ("4000", not "4000.00"). Existing values are normalized; a value
--   that still does not fit is dropped with its unit and pieces (size_text stays), so
--   the migration cannot fail on old data (review m2 S1, m1 N2).
-- * Every timestamp column of 0002 gets the format CHECK (review m2 N3).
-- * host_state.blocked_by: the source whose breaker trip blocked the host. The host
--   stays blocked for all sources while that breaker is open in its week, or disabled
--   (politeness 9.1, review S5).
-- * http_requests.error_kind 'in_flight' marks a request row written before sending
--   (politeness 11.2, review S1). The existing CHECK already allows it.
--
-- migrate() turns foreign keys off during migrations and runs foreign_key_check after
-- each one, so a rebuilt parent table keeps its children.

CREATE TABLE products_new (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources (id) ON DELETE RESTRICT,
    source_product_id TEXT NOT NULL,     -- the product id of the website, or a manual code
    name TEXT NOT NULL,
    brand TEXT,
    size_text TEXT,                      -- as the source shows it: "12 x 355 mL", "/lb"
    size_amount TEXT CHECK (
        size_amount GLOB '[0-9]*' AND size_amount NOT GLOB '*[^0-9.]*'
        AND size_amount NOT GLOB '*.*.*' AND size_amount NOT GLOB '*.'
        AND size_amount NOT GLOB '*.*0' AND size_amount NOT GLOB '0[0-9]*'
    ),                    -- parsed total in size_unit, normalized decimal
    size_unit TEXT CHECK (size_unit IN ('g', 'ml', 'unit')),
    size_pieces INTEGER CHECK (size_pieces >= 1),
    url TEXT,
    first_seen_at TEXT NOT NULL CHECK (first_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    last_seen_at TEXT NOT NULL CHECK (last_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    UNIQUE (source_id, source_product_id),
    -- A parsed size is complete or absent.
    CHECK ((size_amount IS NULL) = (size_unit IS NULL) AND (size_unit IS NULL) = (size_pieces IS NULL))
) STRICT;

INSERT INTO products_new
SELECT id, source_id, source_product_id, name, brand, size_text,
    CASE WHEN (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) GLOB '[0-9]*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*[^0-9.]*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.*.*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.*0' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '0[0-9]*' THEN CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END END,
    CASE WHEN (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) GLOB '[0-9]*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*[^0-9.]*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.*.*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.*0' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '0[0-9]*' THEN size_unit END,
    CASE WHEN (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) GLOB '[0-9]*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*[^0-9.]*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.*.*' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '*.*0' AND (CASE WHEN size_amount GLOB '*.*' THEN rtrim(rtrim(size_amount, '0'), '.') ELSE size_amount END) NOT GLOB '0[0-9]*' THEN size_pieces END,
    url, first_seen_at, last_seen_at
FROM products;
DROP TABLE products;
ALTER TABLE products_new RENAME TO products;

CREATE TABLE host_state_new (
    host TEXT PRIMARY KEY,
    robots_status INTEGER,                -- status of the last robots.txt answer
    robots_body TEXT,                     -- first 500 KiB of the last 2xx robots.txt
    robots_fetched_at TEXT CHECK (robots_fetched_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),  -- last 2xx or 304 answer
    robots_etag TEXT,
    robots_last_modified TEXT,
    robots_unreachable_since TEXT CHECK (robots_unreachable_since GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),  -- first 5xx or network error in a row
    crawl_delay_seconds REAL,
    -- Rounded up to the second, so the delay of the next run is never shorter.
    last_request_end_at TEXT CHECK (last_request_end_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    not_before TEXT CHECK (not_before GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),  -- a long Retry-After (section 8.3)
    blocked_by TEXT                       -- source key of the trip that blocked the host
) STRICT;
INSERT INTO host_state_new (host, robots_status, robots_body, robots_fetched_at, robots_etag,
    robots_last_modified, robots_unreachable_since, crawl_delay_seconds,
    last_request_end_at, not_before)
SELECT host, robots_status, robots_body, robots_fetched_at, robots_etag,
    robots_last_modified, robots_unreachable_since, crawl_delay_seconds,
    last_request_end_at, not_before
FROM host_state;
DROP TABLE host_state;
ALTER TABLE host_state_new RENAME TO host_state;

CREATE TABLE url_validators_new (
    url TEXT PRIMARY KEY,
    etag TEXT,
    last_modified TEXT,
    updated_at TEXT NOT NULL CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
) STRICT;
INSERT INTO url_validators_new SELECT * FROM url_validators;
DROP TABLE url_validators;
ALTER TABLE url_validators_new RENAME TO url_validators;

CREATE TABLE source_state_new (
    source TEXT PRIMARY KEY,
    breaker TEXT NOT NULL DEFAULT 'closed' CHECK (breaker IN ('closed', 'open', 'disabled')),
    reason TEXT,
    opened_at TEXT CHECK (opened_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    opened_week TEXT CHECK (opened_week GLOB '[0-9][0-9][0-9][0-9]-W[0-9][0-9]'),
    trip_weeks_in_row INTEGER NOT NULL DEFAULT 0 CHECK (trip_weeks_in_row >= 0),
    unparsable_in_row INTEGER NOT NULL DEFAULT 0 CHECK (unparsable_in_row >= 0)
) STRICT;
INSERT INTO source_state_new SELECT * FROM source_state;
DROP TABLE source_state;
ALTER TABLE source_state_new RENAME TO source_state;

CREATE TABLE tasks_new (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    iso_week TEXT NOT NULL CHECK (iso_week GLOB '[0-9][0-9][0-9][0-9]-W[0-9][0-9]'),
    product_id INTEGER REFERENCES products (id) ON DELETE RESTRICT,
    url TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN
        ('pending', 'running', 'done', 'not_modified', 'gone', 'failed', 'skipped')),
    failures INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
    reason TEXT,
    updated_at TEXT NOT NULL CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    UNIQUE (source, iso_week, url)
) STRICT;
INSERT INTO tasks_new SELECT * FROM tasks;
DROP TABLE tasks;
ALTER TABLE tasks_new RENAME TO tasks;
CREATE INDEX tasks_week_state ON tasks (source, iso_week, state);
