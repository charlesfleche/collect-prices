-- Site groups (docs/politeness.md 2.1, owner decision of 2026-12-06): budgets,
-- delays and breaker blocks count per company, not per host. The hosts of each
-- group are in collect_prices/http/groups.py; a host not in it is its own group.
-- The CASE below copies that table for the rows written before this migration.

ALTER TABLE http_requests ADD COLUMN site_group TEXT;
UPDATE http_requests SET site_group = CASE host
        WHEN 'api.pcexpress.ca' THEN 'loblaw'
        WHEN 'www.maxi.ca' THEN 'loblaw'
        WHEN 'www.provigo.ca' THEN 'loblaw'
        WHEN 'www.metro.ca' THEN 'metro'
        WHEN 'www.superc.ca' THEN 'metro'
        WHEN 'www.iga.net' THEN 'sobeys'
        WHEN 'avril.ca' THEN 'avril'
        WHEN 'www150.statcan.gc.ca' THEN 'statcan'
        ELSE host END;
CREATE INDEX http_requests_group_time ON http_requests (site_group, started_at);

-- Per group: the end of the last request or navigation, a long Retry-After, the
-- source whose breaker trip blocks the whole group, and the runs with a challenge
-- that the browser passed on its own (section 9.4). robots.txt stays per host.
CREATE TABLE group_state (
    site_group TEXT PRIMARY KEY,
    last_request_end_at TEXT,
    not_before TEXT,
    blocked_by TEXT,
    challenge_passed_week TEXT,
    challenge_passed_runs INTEGER NOT NULL DEFAULT 0 CHECK (challenge_passed_runs >= 0),
    challenge_passed_last_run INTEGER
) STRICT;

INSERT INTO group_state (site_group, last_request_end_at, not_before, blocked_by)
SELECT g, max(last_request_end_at), max(not_before), max(blocked_by)
FROM (SELECT CASE host
        WHEN 'api.pcexpress.ca' THEN 'loblaw'
        WHEN 'www.maxi.ca' THEN 'loblaw'
        WHEN 'www.provigo.ca' THEN 'loblaw'
        WHEN 'www.metro.ca' THEN 'metro'
        WHEN 'www.superc.ca' THEN 'metro'
        WHEN 'www.iga.net' THEN 'sobeys'
        WHEN 'avril.ca' THEN 'avril'
        WHEN 'www150.statcan.gc.ca' THEN 'statcan'
        ELSE host END AS g, last_request_end_at, not_before, blocked_by
      FROM host_state)
GROUP BY g;
