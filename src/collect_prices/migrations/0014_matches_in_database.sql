-- Review m8 S4. The accepted matches live in the database. The matches files of
-- the package are a seed: a source loads its file once, when it has none yet
-- (sources.matches_seeded_at), and only adds matches. After that, `match accept`,
-- `match reject` and `match remove` change the matches, and `match export` writes
-- them as CSV files for version control.
--
-- match_candidates: the proposals of `match search`, one row per banner, item and
-- product. `source` is the source whose search found it: `match accept` gives the
-- match to that source unless the person names another one of the same banner.

ALTER TABLE sources ADD COLUMN matches_seeded_at TEXT
    CHECK (matches_seeded_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z');

CREATE TABLE match_candidates (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    banner TEXT NOT NULL,                -- discovery.banner_key: "iga-iga"
    item_id TEXT NOT NULL REFERENCES basket_items (item_id) ON DELETE RESTRICT,
    query TEXT NOT NULL,
    source_product_id TEXT NOT NULL,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    brand TEXT,
    size_text TEXT,
    price_text TEXT,
    found_at TEXT NOT NULL
        CHECK (found_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'accepted', 'rejected')),
    decided_by TEXT,
    decided_at TEXT
        CHECK (decided_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    UNIQUE (banner, item_id, source_product_id),
    CHECK ((status = 'open') = (decided_at IS NULL))
) STRICT;
CREATE INDEX match_candidates_open ON match_candidates (banner, status, item_id);
