-- Network state of docs/politeness.md section 11.2, and the scheduler tasks of 6.2.
-- Timestamps follow the format of 0001 ('YYYY-MM-DDTHH:MM:SSZ', UTC). ISO weeks are
-- 'YYYY-Www' in America/Montreal time.

-- Counters of a run for the summary line and the metrics.
ALTER TABLE runs ADD COLUMN requests_count INTEGER NOT NULL DEFAULT 0
    CHECK (requests_count >= 0);

-- One row per HTTP request, robots.txt, redirect hops and retries included.
-- The budgets of section 5 count these rows: the table is the source of truth.
CREATE TABLE http_requests (
    id INTEGER PRIMARY KEY,
    run_id INTEGER REFERENCES runs (id) ON DELETE RESTRICT,
    source TEXT NOT NULL,                 -- source key, "avril", "probe:metro"
    host TEXT NOT NULL,
    url TEXT NOT NULL,                    -- query values that look secret are masked
    started_at TEXT NOT NULL
        CHECK (started_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    status INTEGER,                       -- NULL when the request failed without answer
    error_kind TEXT,                      -- "timeout", "connect", "too_large", ...
    bytes INTEGER NOT NULL DEFAULT 0 CHECK (bytes >= 0),
    duration_ms INTEGER NOT NULL DEFAULT 0 CHECK (duration_ms >= 0),
    attempt INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    slept_ms INTEGER NOT NULL DEFAULT 0 CHECK (slept_ms >= 0),
    cache TEXT NOT NULL DEFAULT 'miss' CHECK (cache IN ('miss', 'hit-304')),
    is_robots INTEGER NOT NULL DEFAULT 0 CHECK (is_robots IN (0, 1)),
    CHECK ((status IS NULL) != (error_kind IS NULL))
) STRICT;
CREATE INDEX http_requests_host_time ON http_requests (host, started_at);
CREATE INDEX http_requests_run ON http_requests (run_id, host);

-- Per host: robots.txt cache, the end of the last request, and not_before.
CREATE TABLE host_state (
    host TEXT PRIMARY KEY,
    robots_status INTEGER,                -- status of the last robots.txt answer
    robots_body TEXT,                     -- first 500 KiB of the last 2xx robots.txt
    robots_fetched_at TEXT,               -- last 2xx or 304 answer
    robots_etag TEXT,
    robots_last_modified TEXT,
    robots_unreachable_since TEXT,        -- first 5xx or network error in a row
    crawl_delay_seconds REAL,
    -- Rounded up to the second, so the delay of the next run is never shorter.
    last_request_end_at TEXT,
    not_before TEXT                       -- a long Retry-After (section 8.3)
) STRICT;

-- Validators for conditional requests (section 10.2).
CREATE TABLE url_validators (
    url TEXT PRIMARY KEY,
    etag TEXT,
    last_modified TEXT,
    updated_at TEXT NOT NULL
) STRICT;

-- Circuit breaker per source (section 9).
CREATE TABLE source_state (
    source TEXT PRIMARY KEY,
    breaker TEXT NOT NULL DEFAULT 'closed' CHECK (breaker IN ('closed', 'open', 'disabled')),
    reason TEXT,
    opened_at TEXT,
    opened_week TEXT,                     -- ISO week of the last trip
    trip_weeks_in_row INTEGER NOT NULL DEFAULT 0 CHECK (trip_weeks_in_row >= 0),
    unparsable_in_row INTEGER NOT NULL DEFAULT 0 CHECK (unparsable_in_row >= 0)
) STRICT;

CREATE TABLE incidents (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL
        CHECK (at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    run_id INTEGER REFERENCES runs (id) ON DELETE RESTRICT,
    source TEXT NOT NULL,
    host TEXT,
    url TEXT,
    kind TEXT NOT NULL,                   -- "breaker", "robots_disallow", "robots_unreachable", ...
    status INTEGER,
    signature TEXT,                       -- the matched challenge signature, or the reason
    headers TEXT,                         -- JSON object, cookie values removed
    raw_path TEXT,
    acknowledged INTEGER NOT NULL DEFAULT 0 CHECK (acknowledged IN (0, 1))
) STRICT;
CREATE INDEX incidents_open ON incidents (acknowledged, source);

-- Weekly task list of the scheduler (section 6.2).
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    iso_week TEXT NOT NULL CHECK (iso_week GLOB '[0-9][0-9][0-9][0-9]-W[0-9][0-9]'),
    product_id INTEGER REFERENCES products (id) ON DELETE RESTRICT,
    url TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN
        ('pending', 'running', 'done', 'not_modified', 'gone', 'failed', 'skipped')),
    failures INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
    reason TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (source, iso_week, url)
) STRICT;
CREATE INDEX tasks_week_state ON tasks (source, iso_week, state);

-- Results of the probe command (section 13.5).
CREATE TABLE probes (
    id INTEGER PRIMARY KEY,
    run_id INTEGER REFERENCES runs (id) ON DELETE RESTRICT,
    at TEXT NOT NULL
        CHECK (at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
    site TEXT NOT NULL,
    host TEXT NOT NULL,
    robots_result TEXT NOT NULL,          -- "allow", "disallow", "unavailable", "blocked", ...
    robots_status INTEGER,
    page_url TEXT,
    page_status INTEGER,
    challenge INTEGER NOT NULL CHECK (challenge IN (0, 1)),
    signature TEXT,
    error TEXT
) STRICT;
CREATE INDEX probes_host_time ON probes (host, at);
