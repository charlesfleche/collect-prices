-- Every sitemap attempt counts for the 30-day rule, also one that fails
-- (docs/politeness.md section 10.1). The row is written before the request;
-- url_count stays 0 and error says why if the attempt does not give a list.
ALTER TABLE sitemap_fetches ADD COLUMN error TEXT;
