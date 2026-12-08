# Review of the collect_prices role of si

Reviewer: the reviewer agent. Commit reviewed: `60c7f5d` on the local branch `collect-prices` of the owner's repository `si` ("Publish grocery prices at prices.charlesfleche.net"). I did not change, commit or push anything in `si`.

Line numbers refer to the files of `si` at commit `60c7f5d`, unless a path starts with `src/` (this repository, at `650fd91`).

## What I checked

- The role against the conventions of `si`: its README, `playbook.yml`, and the roles `events`, `caddy`, `borgmatic`, `gandi_livedns`, `ntfy` and `common_facts`, and `molecule/default/`.
- The wait for running services: `systemctl is-active` on a transient oneshot service that was running, with systemd 257.
- The dependencies on arm64: the `requirements.txt` that `deploy/build.sh` exports at `650fd91`, with `pip download --only-binary=:all: --require-hashes` for CPython 3.13 on manylinux aarch64 and x86_64. All 20 packages download on both. The packages with native code (`cffi`, `charset-normalizer`, `cryptography`, `curl_cffi`) have aarch64 wheels: `curl_cffi` 0.17.0 as `cp310-abi3-manylinux2014_aarch64`. `openpyxl` and `protego` are pure Python.
- The exit status of `collect-prices collect` (`src/collect_prices/cli.py:394-398`, `src/collect_prices/operations.py:269-327`).
- The permissions: the state directory, the report directory, caddy and borgmatic.
- The Molecule verify file, by reading it. Nobody can run it without the passphrase of the vault.

## Answers to the questions of the orchestrator

- DNS: no new record is needed. `roles/webcam/README.md:39` says that the wildcard record of charlesfleche.net points the subdomains to `pi`. `gandi_livedns` only updates the address.
- uv and hashed wheels on arm64: the method is sound, and every wheel exists for aarch64 (see above). `pi` runs Raspberry Pi OS trixie arm64 (README line 17), so Python 3.13 matches `requires-python`. The Molecule VMs are amd64, so only the first real converge tests the aarch64 install.
- The converge order: correct on paper, but the wait does not work (B1).
- The permissions: correct (see "Decisions I agree with").
- The ntfy notification: it catches crashes only (S2).
- Molecule verify: plausible (see N3).
- The README rows: correct, except the ntfy sentence (S2) and the restore steps (N1).

## Decisions I agree with

- The structure, names and comments follow `roles/events`. Both have a system user, the program in `/usr/local/lib/<name>`, and `site.caddy.j2` with a `.localhost` name. Both use `OnFailure=ntfy-failure@%n.service` and the same hardening block, and run the service once during the converge.
- A static user instead of `DynamicUser`, as in `events`. The state directory is 0700, so the database stays private. The report directory is separate and 0755. The export writes it with `UMask=0022`. caddy can read it, and nothing else is shared.
- borgmatic saves only `/var/lib/collect-prices/backup`. The export writes that copy with `Connection.backup` and an atomic rename, so borg never reads a live SQLite file. Root reads the copy and never opens the database.
- The role leaves `collect_prices` out of `borgmatic_restore`. The restore task of the `borgmatic` role needs a `sqlite_databases` or `postgresql_databases` setting, and the README gives the manual steps instead.
- `deployment_is_dev` from `common_facts` keeps only the manual store in Molecule. The verify file checks that `http_requests` is empty.
- The timers are stopped, never the services. A collect is never killed.
- `uv venv --python /usr/bin/python3` with `UV_PYTHON_DOWNLOADS=never`, and `--require-hashes --only-binary :all:`.
- The report is written with `replace_atomically` (`src/collect_prices/report/__init__.py`), so caddy never serves half of a page.

Each finding has a rank: **blocking**, **should-fix**, **question** (a decision to justify) or **nit**. One finding is blocking.

---

## B1. Blocking: the converge does not wait for a running collect

File: `roles/collect_prices/tasks/main.yml:43-53`.

Problem: the task waits until `systemctl is-active collect-prices-collect.service collect-prices-export.service` fails. The two services are `Type=oneshot`. While a oneshot runs its `ExecStart`, its state is `activating`, not `active`, and `is-active` exits with status 3. So the first try already "succeeds", and the converge continues under a running collect. This is the case that the wait exists for (review m7 S1). Also, `failed_when: false` hides a timeout: after 380 tries, the converge continues anyway.

Failure scenario (reproduced): I started a transient oneshot service (`systemd-run --user -p Type=oneshot sleep 20`). While it ran, `systemctl is-active` printed `activating` and returned 3. The same happens with `collect-prices-collect.service`. A converge at 11:30 during the 11:11 collect then installs the new wheel in the venv of the running process. The setup handler then runs `init-db`. `init-db` takes the process lock and fails, so the converge fails, and the timers stay stopped until someone notices. In a worse case, the old process imports a module of the new version first.

Suggested fix: wait on the state names, and fail at the end of the wait:

```yaml
- name: Wait until no collect-prices service runs
  ansible.builtin.command:
    cmd: >-
      systemctl show --property=ActiveState --value
      collect-prices-collect.service collect-prices-export.service
  register: collect_prices_active
  until: collect_prices_active.stdout_lines | intersect(['active', 'activating', 'deactivating', 'reloading']) | length == 0
  retries: 380
  delay: 30
  changed_when: false
  when: collect_prices_timer.stat.exists
```

A command of `collect-prices-run` (a transient `run-u*.service`) is not in this list. If one runs, `init-db` fails on the lock, which is safe. The converge message can say that.

Developer answer: The role moved: production is srv1, in roles/collect_prices of ansible-automation (worktree branch collect-prices, not pushed yet). Fixed there: the wait reads ActiveState of the collect, export and setup services and waits while one is active, activating, deactivating or reloading. It has no failed_when, so a wait longer than 380 × 30 s fails the converge.

---

## S1. Should-fix: a failed install stays broken, and old dependencies stay

File: `roles/collect_prices/tasks/main.yml:101-129`.

Problem: if the venv, the requirements and the wheel did not change in this converge, the two install tasks do not run. If an install fails, the next converge changes none of them, so it skips the install, and the handler does not run either. Also, `uv pip install` never removes a package that a new `uv.lock` dropped.

Failure scenario: on the first converge, the network of `pi` fails during `uv pip install`. The venv exists, but it is empty. The owner runs the converge again. The copy tasks report "ok", both install tasks are skipped, and the timers start. Each collect then fails with "No such file or directory" for `/usr/local/lib/collect-prices/venv/bin/collect-prices`, and ntfy sends a message 4 times a day.

Suggested fix: run the install at each converge. If nothing changed, uv only checks the venv. Use `uv pip sync --require-hashes --only-binary :all:`, so the venv is exactly the lock. To include the application in the same command, `deploy/build.sh` can add the wheel to the requirements with its hash (`collect-prices @ file:///usr/local/lib/collect-prices/dist/<wheel> --hash=sha256:...`). Set `changed_when` from the output. If the task changed something, notify the handler.

Developer answer: The role moved: production is srv1, in roles/collect_prices of ansible-automation (worktree branch collect-prices, not pushed yet). Fixed there: deploy/build.sh (f66fb85) now lists the wheel with its hash in requirements.txt. Each converge runs pip install --require-hashes --no-deps --only-binary=:all: of that file, so a failed install is repaired by the next converge. A changed requirements.txt removes the venv first, so the venv is exactly the lock.

---

## S2. Should-fix: ntfy says nothing when a store blocks the collector

Files: `roles/collect_prices/templates/collect-prices-collect.service.j2:6`, the README of `si` ("If a collect or an export fails, ntfy sends a notification"), `src/collect_prices/cli.py:394-398`.

Problem: if its run is `partial`, `collect` exits with 0. A tripped breaker, a block, a `wrong_store` incident, a `many_gone` stop and unparsable pages all give a partial run, not a failure. `pi` has no Prometheus, and the configuration of the role writes no metrics file. So the only place where the owner sees these events is the quality page of the report. ntfy notifies only a crash, such as a Python error or a timeout.

Failure scenario: Metro starts to answer with a challenge. The breaker trips, and the source stops for the week. The next week, it trips again, and the source is disabled until a person resets it. In those two weeks, the owner gets no message. The README says that a failure sends a notification, so the owner does not look at the quality page.

Suggested fix: some incidents need a person: `breaker`, `blocked`, `challenge`, `wrong_store`, `many_gone`, or a disabled source. If a run opens one of them, end the run with a distinct exit status, for example 2. That status then fails the unit, and `OnFailure` sends the end of the journal. The log lines of the incidents are already there. Change the README sentence to say which events notify. Also add `OnFailure=ntfy-failure@%n.service` to the setup service: when it fails, the timers stay stopped.

Developer answer: Fixed: collect exits with status 3 when its run opened a breaker, blocked, challenge, wrong_store or many_gone incident (af38a47). In the new role, OnFailure of the collect, export and setup services starts collect-prices-notify@, which posts the end of the journal to slack_alerts_channel. The export posts a daily summary to slack_info_channel. Both use slack_post_message_url and slack_token, and the role sends nothing where they are not defined.

---

## Q1. Question: should the report be public on the address that collects?

File: `roles/collect_prices/templates/site.caddy.j2`.

The report is on the public Internet, and anyone can find it. The requests are anonymous by the owner's policy. But prices.charlesfleche.net resolves to the same home address that sends the requests. The quality page lists the incidents, with the URLs and the signatures of the blocks. A store that sees requests from that address can find a page that names its banner and describes the collector. Search engines can also index it. Does the owner accept this? If not, protect the site with `basic_auth` in caddy, or publish only the price pages and keep the quality page private. A `X-Robots-Tag: noindex` header at least keeps the pages out of search engines.

Developer answer: Moot for now: srv1 has no web server in the playbook, so the report stays in /var/lib/collect-prices-report on srv1 and is not public. Publishing it is the owner's decision.

---

## N1. Nit: the restore steps assume that the inbox directory exists

File: the README of `si`, "Restore the grocery prices".

`borgmatic extract --destination /var/lib/collect-prices/inbox` needs that directory, and the role does not create it. Add one step before the extract: `sudo install -d -o collect-prices -g collect-prices -m 0700 /var/lib/collect-prices/inbox`. The extracted file keeps its owner, `collect-prices`, so `collect-prices-run restore` can read it.

Developer answer: The new role does not restore by itself. Its README.md says that srv1 is not a backup source; the restore steps go there if the owner adds srv1 to backup_sources (the role then adds a borgmatic snippet for /var/lib/private/collect-prices/backup).

---

## N2. Nit: the first run is not in the README of si

File: the README of `si`, "Grocery prices".

The README of this repository now points to the role of `si`. Neither README gives the first steps on `pi` in order. One item of the review of milestone 8 is still open: run `probe --check-store` for PC Express with a store id that does not exist, before the first collect. Add a short list to the README of `si`: the store checks, then `match search` (or wait for the timer), then `match list --candidates` and `match accept`, then the first collect. The comment in `deploy/build.sh` also still says that the server exports to the Google Sheet. The Google packages are installed for nothing.

Developer answer: Fixed: roles/collect_prices/README.md of ansible-automation lists the first deployment in order (build, requests_per_run 5, probe --check-store, match search and accept, then 15). build.sh installs only the curl and xlsx extras now, no Google packages.

---

## N3. Nit: the verify file is plausible, with two small gaps

File: `molecule/default/verify/collect_prices.yml`.

I read the file and found no error. `grep -c '^enabled = true'` gives 1 (only `adonis_verdun`), because the groups have no `enabled` key. The last line of `query` is the count, because `query` prints one header line. The `.localhost` name follows `events`. Two gaps:

- The VMs are amd64, so the verify does not test the aarch64 install. The `pip download` check of review m7 N1, in `deploy/build.sh`, covers it before each converge.
- Nothing checks that the converge waits for a running collect (B1). A verify step can start a long transient oneshot named like the collect service, then converge again. That is heavy, so a unit test of the `until` expression is enough.

Developer answer: The role-scoped Molecule scenario of ansible-automation has its own verify (units, one collect and one export, no request, the backup copy, the two Slack messages to a local stand-in). The arm64 gap is gone: srv1 is x86_64. The wait of B1 is not tested in Molecule.
