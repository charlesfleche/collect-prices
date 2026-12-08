# Production test drive on srv1, 2026-12-07 to 2026-12-08

This report describes the first production run of collect-prices on srv1. The owner asked for it on 2026-12-07 and returns on 2026-12-08 at 19:30.

## Summary

The collector runs on srv1 from the `collect_prices` role of ansible-automation. It collects real shelf prices from seven stores. The stored prices match the stores' own answers. One store group (Metro and Super C) received a Cloudflare challenge on Tuesday morning, because of our own matching burst. The breaker stopped that group for the week, as designed. The rules that allowed the burst are now fixed and deployed.

## Deployment

- Role: `roles/collect_prices/` in the worktree `/home/charles/src/ansible-automation-collect-prices`, branch `collect-prices`, based on `origin/master`. The branch is not pushed, because ansible-automation is a public repository.
- The branch changes two files outside the role folder. `playbook.yml` gets one play with the tag `collect_prices`, which is skipped when `deployment_is_dev`. `inventory/groups.yml` gets one group, `collect_prices: hosts: srv1`.
- Molecule: a role-scoped scenario in `roles/collect_prices/molecule/default/` with its own VM, `cp-srv1`. It passes. It never touches the existing VMs (pi1, srv1, vps2, b74) or their network.
- Converges on srv1: Monday 22:59 (5 requests per run), Tuesday 01:00 (normal budgets, `keep_raw`), Tuesday 07:30 (post-incident rules), Tuesday 13:00 (report fixes), Tuesday 14:50 (last review fixes).
- Command to deploy, from the worktree:

```sh
../collect-prices/deploy/build.sh
uv run ansible-playbook playbook.yml --limit srv1 --tags collect_prices -e collect_prices_keep_raw=true
```

## Stores and matches

| Store | Store id | Method | Matched items |
|---|---|---|---|
| Maxi Verdun (3000 Wellington) | 8662 | PC Express API, httpx | 12 |
| Provigo (place du Commerce) | 8807 | PC Express API, httpx | 12 |
| IGA Mullins (Pointe-Saint-Charles) | 8639 | Algolia API, httpx | 12 |
| IGA Verdun (4500 Wellington) | 8366 | Algolia API, httpx | 12 |
| Metro Bellemare Verdun | 51 | HTML pages, curl_cffi | 10 |
| Super C Atwater | 572 | HTML pages, curl_cffi | 11 |
| Avril Griffintown | none | HTML pages, httpx | 11, all approximate (organic) |

The common items are fresh products and dry goods. The fresh products are apples, bananas, salted butter, carrots, mild cheddar, eggs, and 2 % milk in 4 L and 2 L. The dry goods are spaghetti, quick oats, canned tomatoes and white bread. The details are in `docs/research/matching-srv1.md`.

## Data quality

The reviewer compared 14 observations from every store with the raw answers. Price, sale flag, size, normalized price and store all match (`docs/reviews/testdrive-data.md`). The two IGA stores show the same prices. This is real: IGA sets one online price for many stores, and the Algolia records of the two stores are separate.

On the 5 items that every store priced on Tuesday morning, the costs were: Metro 21,59 $, Super C 22,11 $, Maxi 22,20 $, Provigo 23,33 $, IGA 24,33 $. This is too few items for a conclusion.

## The Super C incident

On Tuesday at 07:14, Super C answered with a Cloudflare managed challenge. The breaker stopped Metro and Super C for the rest of ISO week 50, and the collect exited with status 3. No request went to either site after the challenge.

The cause was our own volume: 55 requests in 3 hours to the group, mostly manual matching commands. Local midnight split the burst, so no daily budget saw it. The good-citizen agent wrote the analysis in `docs/incidents/2026-12-08-superc-challenge.md`. The new rules are deployed:

- at most 10 requests per group in any rolling hour
- day and week budgets over rolling windows, read from the request log, so manual commands count
- two timeouts in a row stop a group for 6 hours
- for Metro and Super C, at most 5 searches a day and 25 a week
- `match accept` reuses a recent search result instead of fetching the page again

The group retries automatically on Monday 2026-12-14, with timer collects only. Nobody resets the breaker by hand.

## Request volume

All requests went from srv1 (EBOX line). Each request has a log row in the database. Up to Tuesday noon:

| Host | Purpose | Requests |
|---|---|---|
| api.pcexpress.ca | search and price | about 45 |
| Algolia (IGA) | search and price | about 50 |
| www.metro.ca, www.superc.ca | search and price | about 55, then stopped |
| avril.ca | price | about 15 |
| www150.statcan.gc.ca | weekly benchmark | 1 |

## Network outage of srv1

On Tuesday from about 12:45 to 14:30, srv1's network flapped. srv1 often did not answer ping or SSH over Wireguard, but the Wireguard handshake stayed recent. srv1 did not reboot, and its load was low. The cause is probably the EBOX line or the tunnel, not the collector.

One converge at 14:40 was cut in the middle. The role had already stopped the timers, so collection stayed paused from about 14:40 to 14:50, until a second converge finished. The role now arms a transient systemd timer on the host before it stops the timers, and the last task disarms it. If a converge is cut, the guard starts the timers again after 30 minutes. This change is in worktree commit a4629f6, passes Molecule, and runs on srv1 since 15:00.

## What the report shows today

The report pages are standalone HTML with inline SVG. A copy generated on Tuesday is in the scratchpad of the session, not in the repository. With 10 to 12 items per store, the 70 % coverage ranking is not possible. A new "Common items" table compares the stores on the items that all of them priced, with a store-against-store matrix. On Tuesday at 14:50, it compares only the two IGA stores (11 items, 52,14 $ each). Maxi and Provigo have 2 readings so far, and the table leaves out Metro and Super C while their breaker is open. Approximate matches, such as Avril's organic products, are left out of all comparisons. The Excel export is now 68 KB, because it keeps only the Quebec StatCan rows that matter.

Maxi, Provigo and Avril read only one new match per run, because the scheduler spreads the week's work over the remaining runs. All their matched items are read by Sunday.

## Errors made during the test drive

- A developer test sent 3 to 6 real requests to metro.ca from the orchestrator's workstation (VPN egress). A test guard now refuses every network connection in the test suite.
- The researcher misused `match search --item`, which re-searched the same 5 items 4 times. This wasted 15 searches per banner and was part of the burst that triggered the challenge. The command now skips items already searched.
- The researcher accepted a 2 L milk as the 4 L item at Metro, then removed the match.
- During the probe, the researcher installed Chromium and Xvfb on srv1. The orchestrator removed them, and srv1 is back to its earlier package set.
