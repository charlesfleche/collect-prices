# Role collect_prices of ansible-automation: politeness review

Reviewer: good-citizen agent. Repository ansible-automation, branch `collect-prices`, commit d30242a, read only. Production host: srv1, on the EBOX line (owner correction of 2026-12-07). The rules are in `docs/politeness.md`. This review replaces `si-role-politeness.md` for production.

## Verdict: go

Go for the first converge with `-e collect_prices_requests_per_run=5`. No finding blocks it.

The first converge sends almost nothing to the stores. The new database on srv1 has no accepted match, and discovery is off. So the first timer runs read only StatCan, the one source that needs no match, on its own schedule. The real first contact with the stores is the matching phase. For it, follow the plan in the section "Matching phase" below.

## Checked, no finding

- Timer (6.1): `OnCalendar` 01:23, 06:47, 11:11 and 14:37 America/Montreal, `RandomizedDelaySec=50min`, `FixedRandomDelay=false`, `Persistent=true`. The same list goes to `[schedule] timer_starts`. The service is a oneshot with `TimeoutStartSec=3h`.
- Limits (14.6, column srv1): `MemoryHigh=2G`, `MemoryMax=2560M`, `CPUQuota=100%`, `TasksMax=1024`, `Nice=10`, `IOSchedulingClass=idle`, `KillMode=control-group`. `collect-prices-run` has the same limits and `UMask=0077`, so a manual command is the same as a timer run.
- One machine (5): the play targets the inventory group `collect_prices`, which has only srv1. The role asserts that `inventory_hostname` is `collect_prices_run_on` (`srv1`), and every `[groups.*]` table gets `run_on = "srv1"`. This fixes S2 of the si review.
- Configuration: `requests_per_run` and `[discovery] enabled` come from role variables. The defaults are 15 and false. The key is `[discovery] enabled` (b84bc29), not `[search]`. The groups are the same as in the spec: `metro` on curl_cffi with `chrome152`, the others on httpx. No other budget is in the file, so section 2.2 applies.
- State: `DynamicUser=yes` puts the state in `/var/lib/private/collect-prices`, which only root can open. `UMask=0077`, and the code writes the cookie jar with mode `0600`.
- Molecule: `deployment_is_dev` is true, so every source that is not manual gets `enabled = false`, and `run_on` is empty. verify.yml runs one collect and one export, then makes sure that `http_requests` has 0 rows and that only one source is enabled. The Slack stand-in listens on 127.0.0.1.
- Converge and bursts: the role stops both timers and waits until no collect, export or setup service runs. The setup unit runs only `init-db` and `load-basket`, which send no request. The role never starts the collect service. On the first converge, the timer has no stamp file, so `Persistent=true` starts nothing at once. On a later converge, a start time missed during the converge gives one normal run with the normal budgets.

## Should fix

### S1. The store list is not in the role yet (roles/collect_prices/defaults/main.yml:43)

Scenario: the defaults have only `statcan`. The orchestrator says the stores move into the role defaults. Until then, the converge enables StatCan only, and the matching phase has no store to search.

Fix: add the stores of the si review: Avril, Maxi 8662, Provigo 8807, IGA 8639 and 8366, Metro 51, Super C 572 enabled, and Super C 6171 disabled. Keep the keys of `config.example.toml`. Then the review of that change is only a diff of the list.

Developer answer: Fixed in 0ca323e of ansible-automation: the role defaults now hold Avril, StatCan, Maxi 8662, Provigo 8807, IGA 8639 and 8366, Metro 51 and Super C 572 enabled, Super C 6171 disabled, and the manual Adonis Verdun, with the keys of config.example.toml.

## Questions

### Q1. The host name of srv1

The role compares the inventory name. The program compares `platform.node()` with `run_on`. Does srv1 return exactly `srv1`, not a full domain name? If the names differ, every group is skipped. That is safe, but nothing is collected. Add an assert on `ansible_hostname`, or run `hostname` on srv1 once.

Developer answer: The hostname role of ansible-automation sets the host name to the inventory name, srv1. Also fixed in 64079cb: the role asserts that ansible_facts['nodename'] (the value of platform.node()) is collect_prices_run_on, so a different name fails the converge instead of skipping every store.

## Matching phase

Section 10.4 counts searches per banner, not per store, because the product codes are the same for all the stores of a banner. With 83 items:

| Group | Banners | Searches | Days at 20 a day | With the cap of 100 per ISO week |
|---|---|---|---|---|
| loblaw | Maxi, Provigo | 166 | 9 | 2 ISO weeks: 100, then 66 |
| sobeys | IGA (2 stores, 1 banner) | 83 | 5 | 1 ISO week |
| metro | Metro, Super C | 166 | 9 | 2 ISO weeks: 100, then 66 |
| avril | none (sitemap, 10.1) | 0 | 0 | 2 or 3 requests |

The three groups search in parallel, each in its own budget. If the phase starts on a Monday, `sobeys` ends on Friday. `loblaw` and `metro` reach 100 on Friday, wait for Monday, and end on the next Thursday: about 11 days. A start later in the week takes longer, because the week cap resets on Monday. All searches go from srv1, at most 20 per group per day, so this is normal traffic.

Plan for the matching phase:

1. Keep `collect_prices_requests_per_run=5`. Run `sudo collect-prices-run match search --source <key> --item <one item>` once per banner. That is 1 request per banner, 2 per group.
2. Read the log and the candidates. If any group has a 403, a 429 or a challenge, stop.
3. Accept a few matches by hand. Let the next timer runs read them, at most 5 requests per group per run.
4. If the first day is clean, converge with `collect_prices_requests_per_run=15` and `collect_prices_discovery_enabled=true`. The timer runs then do the searches within 10.4.
5. When every item has a match, converge with `collect_prices_discovery_enabled=false`. Discovery must not stay on in the weekly routine.

## Spec change

Section 5 now names srv1 as the production host, and section 10.4 gives the real length of the matching phase with the week cap.
