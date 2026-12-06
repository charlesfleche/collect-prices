-- A match is never deleted, because the history of an item at a store goes through
-- it (review m3 S4). A match counts for the readings taken while it was active:
-- from active_from (NULL: since the start) to removed_at (NULL: still active).
ALTER TABLE item_matches ADD COLUMN active_from TEXT
    CHECK (active_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z');
ALTER TABLE item_matches ADD COLUMN removed_at TEXT
    CHECK (removed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z');
CREATE INDEX item_matches_item ON item_matches (item_id, removed_at);
