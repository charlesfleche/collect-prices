-- The HTTP method of each request (smoke test 1, B6): the searches of PC Express
-- and Algolia and the store change of Metro are POST requests. Rows from before
-- this migration are GET, as the log said, although some were POST.

ALTER TABLE http_requests ADD COLUMN method TEXT NOT NULL DEFAULT 'GET'
    CHECK (method IN ('GET', 'POST', 'HEAD'));
