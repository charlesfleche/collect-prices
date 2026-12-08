# Role collect_prices of si: politeness review

Reviewer: good-citizen agent. Repository si, local branch `collect-prices`, commit 60c7f5d, read only. The rules are in `docs/politeness.md`.

Result: no blocking finding. The role is safe to converge on `pi`. The first converge starts the timer, so the first real run is a full run (15 requests per group). If the owner wants the smoke test of at most 5 requests per company first, do S1 before the converge.

## Checked, no finding

- Timer (6.1): `OnCalendar` 01:23, 06:47, 11:11 and 14:37 America/Montreal, `RandomizedDelaySec=50min`, `FixedRandomDelay=false`, `Persistent=true`. The same list goes to `timer_starts` of the configuration file. The service is a oneshot with `TimeoutStartSec=3h`.
- Limits on `pi` (14.6): `MemoryHigh=1228M`, `MemoryMax=1536M`, `CPUQuota=100%`, `TasksMax=1024`, `Nice=10`, `IOSchedulingClass=idle`, `KillMode=control-group`. They match the table.
- Hosts: the play `servers` has only `pi`. Each group gets `run_on = "pi"`.
- Groups: `metro` uses curl_cffi with `chrome152`. The other four groups use httpx. No budget is in the file, so the defaults of section 2.2 apply (15, 40, 250).
- Sources: avril, statcan, Maxi 8662, Provigo 8807, IGA 8639 and 8366, Metro 51 and Super C 572 are enabled. Super C 6171 is disabled. Adonis is manual. The two API keys are the public keys of the websites' scripts.
- State directory and cookie jar: `StateDirectory=collect-prices`, `StateDirectoryMode=0700`, `UMask=0077`, and the code writes the jar with mode `0600`.
- Molecule: converge.yml sets `deployment_is_dev` to true. With it, the template sets `enabled = false` for every source that is not manual. verify.yml makes sure that only one source is enabled, runs a collect, and makes sure that `http_requests` has 0 rows. That is the right test.
- Converge and bursts: the role stops both timers, then waits until no collect service runs. `collect-prices-setup.service` runs only `init-db` and `load-basket`, which send no request. The role starts the export service once, which sends no request. The role never starts `collect-prices-collect.service`. When the timers start again and a start time passed during the converge, `Persistent=true` starts one normal run. That run has the normal per-run budgets, so it is not a burst.
- `ProtectHostname=yes` does not change the name that `platform.node()` returns, so `run_on` still works.

## Should fix

### S1. The configuration cannot set the smoke-test budget (roles/collect_prices/templates/config.toml.j2:8)

Scenario: the `[network]` table has only `keep_raw`. The owner wants a first run of at most 5 requests per company. A hand edit of `/etc/collect-prices/config.toml` goes away at the next converge, and the converge itself starts the timer. So the first real run from the household line is a full run of up to 15 requests per group, with searches.

Fix: add a variable `collect_prices_requests_per_run` (default 15) and render it as `requests_per_run` in `[network]`. For the first converge on `pi`, set it to 5. Set it back to 15 after the owner reads the first run.

Developer answer: Fixed in the new role: collect_prices_requests_per_run (default 15) renders [network] requests_per_run. The README of the role says to set 5 for the first converge.

### S2. `run_on` is the name of each host that gets the role (roles/collect_prices/templates/config.toml.j2:20)

Scenario: today only `pi` gets the role. If a person adds pi1 or srv1 to `servers` later, that machine renders `run_on = "pi1"` for every group. Then two machines read the same companies from the same household line, each with its own database and its own budgets. That doubles the load, and section 5 forbids it.

Fix: add a variable `collect_prices_run_on: pi` and render it for every group, not `inventory_hostname`. Also add an assert that the converge host is `collect_prices_run_on`, or that the person set a different value for that host on purpose.

Developer answer: Fixed in the new role: collect_prices_run_on: srv1 renders run_on in every [groups.*] table, and an assert refuses a production converge of another host. In development, run_on is empty and only manual sources are enabled.

## Questions

### Q1. The host name of `pi`

`run_on` is `pi`, and the program compares it with `platform.node()`. Does `pi` return `pi`, not `pi.local` or `raspberrypi`? If the names differ, every group is skipped, which is safe but collects nothing. One `hostname` on `pi` answers it.

Developer answer: Moot: production is srv1. The hostname role of ansible-automation sets the host name to the inventory name, srv1, which run_on uses.

## Nits

### N1. The wrapper has fewer limits than the service (roles/collect_prices/templates/collect-prices-run.j2)

`collect-prices-run` has no `UMask=0077` and no memory limits. A file that a manual command creates is still private, because the directory is `0700`. Add `-p UMask=0077` and the memory limits of the service, so that a manual `collect` or `match search` is the same as a timer run.

Developer answer: Fixed in the new role: collect-prices-run sets UMask=0077 and the memory, CPU, tasks, nice and IO limits of the collect service.

## Incident record

The metro.ca test leak of 2026-12-07 was only in the message of commit c9e085c and in `m8-politeness.md`. It is now in `docs/politeness.md` section 12.1, an incident log that keeps one entry for each real request sent by mistake.
