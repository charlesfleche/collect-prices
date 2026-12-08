# Runbook

This runbook is for the server that runs collect-prices: `srv1`, set up by the role `collect_prices` of the `ansible-automation` repository. Each section starts with the symptom, then gives the commands in order. All commands run on the server.

Terms:

- Source: one store, or Statistics Canada. Its key is the name in `collect_prices_sources` (the role variables in `ansible-automation`), for example `avril`.
- Incident: a row of the `incidents` table. A blocked request, a page that does not parse or a product page that is gone each make one.
- Breaker (circuit breaker): a switch per source. When it is open, the collector sends no request to the source.

Run a collect-prices command as the service, with `sudo collect-prices-run <command>`. It uses the same database as the timers. Do not run `collect-prices` directly as root or as your user. It then uses a second database, which does not know the budgets of the service (`docs/politeness.md`, section 5).

To read the database, use the `query` command. It opens the database read-only, as the service user, and prints the rows separated by tabs:

```sh
sudo collect-prices-run query "SELECT * FROM incidents ORDER BY id DESC LIMIT 20"
```

Never open the database with `sqlite3` as root, even read-only. SQLite then creates the files `collect-prices.sqlite-wal` and `collect-prices.sqlite-shm`, and root owns them. Every later write of the service fails with "attempt to write a readonly database".

## See what the collector did

```sh
systemctl list-timers 'collect-prices*'
journalctl -u collect-prices-collect.service --since "2 days ago"
journalctl -u collect-prices-export.service --since "2 days ago"
sudo collect-prices-run query "SELECT * FROM source_state"
```

The report page "Sources and data quality" (`/var/lib/collect-prices-report/quality.html` on srv1) shows the last run, the open incidents and the items without a match. The report is written once a day. To write it now, run `sudo systemctl start collect-prices-export.service`.

## Read the incidents

`collect` exits with status 3 when its run opened an incident of kind `breaker`, `blocked`, `challenge`, `wrong_store`, `many_gone` or `timeouts`. These need a person. The status fails the systemd unit, so its failure notification goes out. The journal has one `needs a person` line per incident.

The open incidents of all the sources:

```sql
SELECT at, source, kind, status, host, url, signature, raw_path
FROM incidents WHERE acknowledged = 0 ORDER BY at;
```

The `kind` column says what happened:

| Kind | Meaning | What you do |
| --- | --- | --- |
| `breaker`, `blocked`, `challenge` | The site refused the collector (401, 403, 429, a CAPTCHA or a challenge page). The breaker is open. | Read "The breaker tripped". |
| `robots_disallow`, `robots_status`, `robots_unreachable` and the other `robots_` kinds | robots.txt disallows the page, or the collector cannot read robots.txt. Since 2026-12-06, robots.txt is a hint only (`docs/politeness.md`, section 4). | Read robots.txt of the site in your browser. A newly disallowed path often means that the site watches it. |
| `unparsable` | A page did not give one product with one price. One open incident per page. The task waits for the next week. Three unparsable pages in a row trip the breaker. | Read "Check a real page against the parser". |
| `gone` | The product page answered 404 or 410 two weeks in a row. | Find the new page of the product, or remove the match. |
| `moved`, `identity` | The page now redirects to another product, or shows another product. | Check the URL in your browser. Correct the matches file. |
| `timeouts` | Two requests of the group in a row, within one hour, ended in a timeout. The group sends nothing for 6 hours. | It is often the first sign of a block. Run no manual command for the group. Read the incident and the next collect. |
| `many_gone` | 5 product pages of the source are gone in one run. The source stopped for that run. | The site probably changed its URLs. Run `match suggest` after 30 days, or find the new URLs by hand. |
| `wrong_store` | Metro or Super C still shows another store after the store change. Or, for Maxi and Provigo, a product answered 404 and a product known at the store answered 404 too. The source stopped for that run. | Run `probe --check-store SOURCE --product URL` and correct `store_id`. |
| `clock_skew` | The clock of the server and the `Date` header of the site differ by a lot. | Check `timedatectl`. |

`signature` holds the reason or the matched challenge text. `raw_path` is the saved body of the answer, a gzip file. Read it with `sudo zcat <raw_path> | less`.

## The breaker tripped

Symptom: `source_state.breaker` of a source is `open`, and an incident of kind `breaker`, `blocked` or `challenge` is open.

What the collector does by itself: the breaker stays open until the end of the ISO week. All the other tasks of the source that week are skipped. At the start of the next week, the breaker closes for one try. If it trips again that week, the source is disabled until you reset it.

Do not reset the breaker only to make the collector run again. A site that blocks you once will block you again, and a ban of the IP address can last long.

1. Read the incidents of the source (see above). Look at the status and the saved body.
2. Find the cause. Examples: the site added a bot protection, or the site is down. A 429 means that the site found the collector too fast, even with the delays.
3. If the cause is on our side, fix it first, and deploy. For example, ask the good-citizen agent to review the limits. Never change the setup only to get past a block (`docs/politeness.md`, section 7).
4. If the site now refuses automated clients, leave the source disabled. Set `enabled: false` for it in `collect_prices_sources`, and deploy.
5. When you know the cause and fixed it, reset the source:

   ```sh
   sudo collect-prices-run source reset avril
   ```

   The command shows the breaker state and the open incidents. It asks for `yes`. Then it closes the breaker, acknowledges the incidents and unblocks the hosts of the source. The next timer run sends requests again.

## Reset a source for another reason

`source reset` is the only reset. Use it also after you corrected the matches of a source that stopped because of unparsable pages. Do not change the `source_state` or `host_state` tables by hand.

To stop a source for a long time, set `enabled: false` in `collect_prices_sources` and deploy. The data of the source stays in the database and in the reports.

## Check a real page against the parser

Symptom: an `unparsable` incident, or a price in the report that is not the price on the site.

The tests of the parser use synthetic pages, because the developer cannot fetch the real site. Give the developer a real page that the server already received. Do not fetch the page again with curl or a browser on the server: the collector already has it.

1. If the page did not parse, the server saved it. The incident gives its `raw_path`.
2. If the page parsed with a wrong price, the server did not save it. Set `collect_prices_keep_raw: true` and deploy. The next collect saves every page in `/var/lib/collect-prices/raw/<source>/<iso-week>/`, for 30 days. When you have the page, set it back to `false` and deploy.
3. Unpack the page and copy it to your machine:

   ```sh
   sudo zcat /var/lib/collect-prices/raw/avril/2026-W50/<file>.gz > avril-page.html
   ```

4. In the repository, put it in `tests/fixtures/avril/` with a name that says what it shows, for example `real-sale.html`. Write in `tests/fixtures/README.md` that it is a real page, its URL and its date. The repository is private: keep real pages out of public places.
5. Add a test in `tests/test_avril.py` with the price, the size and the sale flag that you see on the site. Run `uv run pytest tests/test_avril.py`. If the test fails, the parser needs a fix: give the test to the developer.

## Check which store a site prices at

Symptom: you add a store, change a store id, or want to know what a site does with a store id that it does not know.

Each observation records the store that the answer named (`observations.store_id`). The `probe --check-store` command sends one request for one product and prints the store that the answer names, the price, and what the collector would record. It counts in the budgets like any other request. It never sets the store of the Metro session.

```sh
sudo collect-prices-run probe --check-store maxi_verdun --product https://www.maxi.ca/fr/lait-2/p/20137611_EA
sudo collect-prices-run probe --check-store maxi_verdun --product https://www.maxi.ca/fr/lait-2/p/20137611_EA --store 9999
sudo collect-prices-run probe --check-store iga_mullins --product 576896
```

For IGA, the product is the article number. For the other sites, it is the product page. With `--store`, the request names that store instead of the configured one. If the answer for an unknown store still has a price, the site falls back to another store: write the result in `docs/research/server-probe.md`.

A source key is one store. If you change the `store_id` of a source that has observations, the collector stops that source and logs "Give the new store a new source key". Add a new source with a new key instead.

## Backups

All the data is in the state directory `/var/lib/collect-prices`: the database `collect-prices.sqlite`, its WAL files, the cookie jars, the raw pages and the lock file. The configuration comes from Ansible, and the program comes from the wheel, so they need no backup.

Each day, the export service first runs `collect-prices backup`. The command writes a consistent copy of the database to `/var/lib/collect-prices/backup/collect-prices.sqlite`, checks it, and keeps the latest copy only. The service user owns the copy. Nothing writes the copy until the next export, so a file backup of it is safe.

Back up that file, not the live database. A file copy of the live database is not safe: the backup tool reads the database and its WAL file at different moments, and the pair can then be inconsistent. srv1 is not a borgmatic backup source yet, so the copy stays on srv1. If the owner adds srv1 to `backup_sources`, the role adds a borgmatic snippet that saves only `/var/lib/private/collect-prices/backup`.

To make a copy now:

```sh
sudo collect-prices-run backup
```

To restore:

1. Stop the timers: `sudo systemctl stop collect-prices-collect.timer collect-prices-export.timer`.
2. Make sure that no run is active: `systemctl is-active collect-prices-collect.service collect-prices-export.service` must say `inactive` twice.
3. Extract `collect-prices.sqlite` from the backup into `/var/lib/collect-prices/inbox/`, where the service user can read it. For example: `sudo install -D -m 644 collect-prices.sqlite /var/lib/collect-prices/inbox/restore.sqlite`.
4. Restore it: `sudo collect-prices-run restore /var/lib/collect-prices/inbox/restore.sqlite`. The command checks the file with `PRAGMA integrity_check`, then copies it into the live database, under the process lock. The live file keeps its owner, so the service can write it after.
5. Start the timers again on the next day: `sudo systemctl start collect-prices-collect.timer collect-prices-export.timer`.

Do not copy a database file over the live one with `cp` as root. Root then owns the new file, and the service cannot write it.

The request log, the budgets and the breakers are in the database. A restored copy does not know the requests sent after the backup. If you start the timers again on the same day, the collector can go past the daily budget of a host. On the next day, the daily budget is correct again.

## After a deployment

Before it installs anything, the role stops the two timers and waits until no collect-prices service runs. A collect run can last 3 hours, so a deployment can wait that long. The role never stops a run. At the end, it starts the timers again. Ansible runs `collect-prices-setup.service` after each change. It migrates the database and loads the basket, and sends no request. If it fails, the deployment fails. Read its log:

```sh
journalctl -u collect-prices-setup.service -n 50
```
