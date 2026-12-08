# Rules after the Super C challenge: politeness review

Reviewer: good-citizen agent. Commits a13a7dc, 43307a0, b5c60d9, 7f05bca and 000f981, against `docs/politeness.md` (2.2, 5, 8.1, 10.4, 9.3) and `docs/incidents/2026-12-08-superc-challenge.md`. Also a read-only check of srv1.

Result: the five commits follow the spec. No finding blocks the deployment, which is strictly safer than the code that ran on 2026-12-08.

## Checked, no finding

- a13a7dc. `requests_per_hour` is 10 by default, 20 at most. `budget_left` reads the request log, so timer runs and manual commands count together. The day budget takes the larger of the calendar day and the last 24 hours. The week budget takes the larger of the ISO week and the last 7 days, which is stricter than the spec and good. With these rules, the morning of 2026-12-08 stops after 10 requests in the first hour.
- 43307a0. The streak and `last_timeout_at` are in `group_state` (migration 0016), so they continue from one command to the next. The reset on 2xx, 304, 404 and 410 uses the group name (client.py:756 sets `host` to the site group). Two timeouts within one hour set `not_before` for 6 hours on the group and record a `timeouts` incident. The kind is in `ALARM_KINDS`, so the exit status is 3. A failure that is not a timeout clears `last_timeout_at`, so "in a row" holds. With these rules, the timeouts of 06:43Z and 06:44Z stop the group until 12:44Z.
- b5c60d9. `metro`: 5 searches a day, 25 per ISO week, and no search after 20 requests of the group in the last 24 hours.
- 7f05bca. A query already searched for the banner in the ISO week sends no request. An `ok` result is copied to the new item, and a failed one is not tried again that week. `--again` cannot override it. That is stricter than the spec and fine.
- 000f981. `match accept` uses a candidate found less than 7 days ago and sends nothing. The copied candidates keep their first `found_at`, so a copy does not extend the 7 days.

## Questions

### Q1. The metro limits are in the code, not in the configuration (src/collect_prices/http/client.py, `GROUP_SEARCH_LIMITS`)

The values follow 10.4. A constant is fine, because only a reviewed commit changes it. Is it on purpose that a person cannot raise them in `config.toml`? I prefer it this way.

Developer answer:

## srv1, read only (2026-12-08, during the deployment)

- The `metro` group has `blocked_by = superc_atwater`, and the breaker of `superc_atwater` is `open` with `opened_week = 2026-W50`. By 9.3, it closes for one try at the start of 2026-W51, Monday 2026-12-14 at 00:00 America/Montreal. No request reached the group after request 189 (the 403).
- The timers were stopped during the converge. The installed wheel was still the old one, and `group_state` had no `failure_streak` column yet. So migration 0016 was not applied at the time of the check. The orchestrator must make sure that `collect-prices-setup.service` ran and that the timers are active again after the converge.
- `config.toml` renders no `requests_per_hour` and no discovery limits. That is correct: the code defaults apply (10 per hour, and the `metro` limits in the code). `requests_per_run = 15`, `[discovery] enabled = false`, `metro` on `curl_cffi` with `chrome152`, and every group with `run_on = "srv1"`.
- `keep_raw = true` is set. That is fine while the incident is open. It stays within the 30-day and 200 MiB limits of 10.3. After a clean week 2026-W51 for the group, set it back to false.
