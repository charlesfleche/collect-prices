-- Milestone 3: sources, manual entries and the matching workflow.

-- In stock when read: 1 or 0, NULL when the source does not say.
ALTER TABLE observations ADD COLUMN in_stock INTEGER CHECK (in_stock IN (0, 1));
-- The note a person wrote with a manual entry.
ALTER TABLE observations ADD COLUMN note TEXT;

-- The note of an accepted match, from data/matches/<source>.csv.
ALTER TABLE item_matches ADD COLUMN note TEXT;

-- Product URLs read from a source's sitemap for `match suggest` (docs/politeness.md
-- section 10.1: at most one sitemap fetch per 30 days per site).
CREATE TABLE sitemap_urls (
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL
        CHECK (fetched_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    PRIMARY KEY (source, url)
) STRICT;

CREATE TABLE sitemap_fetches (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL
        CHECK (fetched_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    url_count INTEGER NOT NULL CHECK (url_count >= 0)
) STRICT;
CREATE INDEX sitemap_fetches_source ON sitemap_fetches (source, fetched_at);
