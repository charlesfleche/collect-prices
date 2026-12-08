-- The failure streak of each site group, kept from one command to the next
-- (politeness 8.1, incident of 2026-12-08). Each manual command was a new run,
-- so a streak per run never saw two timeouts in a row from two commands.
-- last_timeout_at: the end of the last request of the group, if it was a timeout
-- and nothing came after it; NULL otherwise.

ALTER TABLE group_state ADD COLUMN failure_streak INTEGER NOT NULL DEFAULT 0
    CHECK (failure_streak >= 0);
ALTER TABLE group_state ADD COLUMN last_timeout_at TEXT
    CHECK (last_timeout_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z');
