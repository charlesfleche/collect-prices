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

### 3. The ansible-automation branch

The role is on the local branch `collect-prices` of the worktree `/home/charles/src/ansible-automation-collect-prices`. It is not pushed, because ansible-automation is a public repository and the role names the stores it collects. Do you want the branch pushed and a pull request opened, or do you prefer to keep it local while the collector is in test?

### 4. The rest of the basket

Each store has 10 to 12 matched items out of 83. With the new limits, automatic search takes several weeks for Metro and Super C (5 searches a day). You offered to give a list of product URLs. A list of URLs per store and per item, in `docs/research/matching-srv1.md` format, would complete the basket in a few days, because an accept with a recent candidate sends no request. Which do you prefer?

### 5. Metro and Super C

The breaker stops them until Monday 2026-12-14. On Monday, the timer collects retry by themselves. If Cloudflare challenges them again, the group stays stopped for another week. Do you accept this, or do you want to move the Metro group to another host after a second block? The rule today forbids moving a blocked group to another IP.

### 6. Raw responses

`keep_raw` is on for the test drive, so each answer is saved on srv1 for checks. The good-citizen agent suggests turning it off after one clean week. It is a variable of the converge command.

### 7. Where to read the report

srv1 has no web server, so the report stays in `/var/lib/collect-prices` on srv1. The options are a copy to vps2's Caddy, reachable over Wireguard only, or the Google Sheet export, which waits for your account setup.

### 8. Leftovers to clean

- `/home/charles/src/si` has a local, unpushed branch `collect-prices` from the earlier target. It can be deleted.
- pi1 has `~/cp-smoke` (smoke test state and cookie jars), and srv1 has `~/matching` (the researcher's scripts and logs). Both can be deleted.
- The email drafts to Health Canada and Alima are in `docs/owner-drafts/`, ready for you to send.

### 9. Visibility of the collect-prices repository

You allowed making the GitHub repository public. It was not needed, so it is still private.

### 10. Network of srv1

On Tuesday afternoon, srv1 often did not answer over Wireguard for almost two hours, while its tunnel handshake stayed recent. The collector does not need a stable link to work, but deployments do. Do you know of a problem with that line? If it happens again, the collector keeps running, and only the converges and the checks fail.
