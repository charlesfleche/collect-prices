# Owner questions and decisions

## Decisions taken while the owner was away

### 2026-12-07: curl_cffi allowed as a backend

- Who: the orchestrator, under the owner's policy of 2026-12-06 ("do what is needed"; see `docs/politeness.md` section 0).
- Why: the owner wants the lightest method that works. pi1 is a Raspberry Pi 4 with 1.8 GB of memory, and a browser is heavy on it.
- What: `curl_cffi` with a fixed Chrome impersonation profile is allowed as a backend between httpx and Playwright.
- Conditions (`docs/politeness.md` sections 3.4 and 7):
  - The User-Agent and the client hints match the impersonated Chrome version exactly. The TLS fingerprint and the User-Agent must never disagree.
  - One fixed profile per company (site group). No rotation.
  - All other rules apply: budgets, delays, breaker. A challenge means stop for the week.
- The browser backend keeps Playwright's pinned Chromium, not the Debian package (`docs/politeness.md` section 14.1).

## Open questions
### 1. Alerts of the collector on srv1 (review aa-role, Q2)

On `origin/master` of ansible-automation, `group_vars/all/vars.yml` has no Slack variables. So the `collect_prices` role sends no message: a blocked site, a tripped breaker, a wrong store or a crash on srv1 stays silent. The role already uses `slack_post_message_url`, `slack_token`, `slack_alerts_channel` and `slack_info_channel` when they exist (they are on your own branch). The options:

1. Converge on srv1 only after your branch with the Slack variables is merged.
2. Converge now. For the first week, read the open incidents each day on srv1: `sudo collect-prices-run query "SELECT * FROM incidents WHERE acknowledged = 0"`.
3. Add a Grafana alert rule on the collect-prices metrics. This is outside the role folder.

The reviewer suggests option 2 for the first weeks.

### 2. Backup of the price database on srv1 (review aa-role, Q3)

srv1 is not in `backup_sources`, so borgmatic does not save the daily copy `/var/lib/private/collect-prices/backup/collect-prices.sqlite`. If the disk of srv1 fails, the whole price history is lost, and it cannot be collected again. The options:

1. Add srv1 to `backup_sources` in `inventory/groups.yml`. The role then adds a borgmatic snippet for that directory only. This also starts the system backup of srv1.
2. Accept the risk for now, and copy the file to another machine by hand, for example each week.
