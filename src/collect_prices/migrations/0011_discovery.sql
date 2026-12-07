-- Discovery (docs/politeness.md 10.4): the one-time keyword searches of `match
-- search`, with their own budget. http_requests.purpose separates them from the
-- price run, and discovery_searches keeps each search, so it is never repeated.

ALTER TABLE http_requests ADD COLUMN purpose TEXT NOT NULL DEFAULT 'price'
    CHECK (purpose IN ('price', 'search'));

CREATE TABLE discovery_searches (
    source TEXT NOT NULL,
    item_id TEXT NOT NULL,
    query TEXT NOT NULL,
    searched_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'failed')),
    candidates INTEGER NOT NULL DEFAULT 0 CHECK (candidates >= 0),
    PRIMARY KEY (source, item_id)
) STRICT;
