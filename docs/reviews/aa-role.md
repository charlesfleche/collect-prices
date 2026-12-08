# Review of the collect_prices role of ansible-automation

Reviewer: the reviewer agent. Commit reviewed: `d30242a` on the branch `collect-prices` of the worktree `/home/charles/src/ansible-automation-collect-prices` ("Collect grocery prices on srv1 with the collect_prices role"), based on `origin/master` at `cbd783c`. I did not change, commit or push anything in that repository. I also read `deploy/build.sh` and the exit status of `collect` in this repository at `e2a837f`.

Line numbers refer to the files of `roles/collect_prices/` at `d30242a`, unless the path starts with `src/` or `deploy/`.

This review gates the production converge on srv1. My verdict: no finding blocks the converge. Before it, the owner must decide on S1 and Q1, and know about Q2.

## What I checked

- The role against `CLAUDE.md` of `ansible-automation` and against `roles/slack_metrics`, `roles/vouchers` (borgmatic snippet) and `systemd_handlers`.
- The changes outside the role folder: `git diff origin/master...d30242a` touches only `inventory/groups.yml` (the group `collect_prices` with `srv1`) and `playbook.yml` (one play).
- The findings of `docs/reviews/si-role.md`, one by one, in the new role.
- The Molecule scenario of the role: `molecule.yml`, `create.yml`, `destroy.yml`, `converge.yml`, `verify.yml`, and the `create.yml` of the `molecule_libvirt` driver that the scenario imports.
- `group_vars/all/vars.yml` of `origin/master`: it defines no `slack_*` variable.
- `collect-prices-publish` of the role: it is the same file as `deploy/ansible/collect_prices/files/collect-prices-publish` of this repository (the fix of review m7 B2).

## Decisions I agree with

- The single-folder constraint is kept: one play with `systemd_handlers` and `collect_prices`, tagged `collect_prices`, and one inventory group. A README in the role folder tells how to remove it. The README and `CLAUDE.md` of the repository do not list the role, by this constraint.
- The role follows `slack_metrics`: one block with `become`, the same task names, its own `collect-prices changed` handler, `systemd changed`, `flush_handlers`, then the timers. `DynamicUser`, `LoadCredential` for the Slack token, and root work only in `+` lines and in `collect-prices-notify@`.
- The borgmatic snippet follows `roles/vouchers/tasks/backup.yml`, with the path resolved before `include_role`. It saves the daily copy only, never the live database.
- `collect_prices_run_on` and the assert: a second production host refuses to converge.
- The Slack messages use `slack_post_message_url`, `slack_token`, `slack_alerts_channel` and `slack_info_channel`, as `CLAUDE.md` asks. No new token.

The findings of the si-role review:

- B1 (the wait on a running oneshot): fixed (`tasks/main.yml:47-61`). The wait reads `ActiveState`, counts `activating` and `deactivating`, includes the setup service, and fails after 380 tries.
- S1 (a failed install stays broken): fixed (`tasks/main.yml:85-110`). `pip install --require-hashes` runs at each converge. A new `requirements.txt` gets a new venv, so a dropped package goes away. The wheel is in `requirements.txt` with its hash (`deploy/build.sh`).
- S2 (no notification for a block): fixed. If its last run opened an alarm incident, `collect` exits with status 3 (`src/collect_prices/cli.py:395-404`). It counts only the incidents of that run, so a stopped source does not alert 4 times a day. With the Slack variables, `OnFailure` posts the end of the journal to `slack_alerts_channel`, and the export posts a daily summary to `slack_info_channel`.

The upgrade path is correct: stop the timers, wait, install, migrate under the process lock (`init-db`), then start the timers again. A converge never stops a running collect.

Each finding has a rank: **blocking**, **should-fix**, **question** (a decision to justify) or **nit**. No finding is blocking.

---

## Answer: the Molecule scenario cannot touch the owner's VMs

Files: `molecule/default/molecule.yml`, `create.yml`, `destroy.yml`.

I found no path from this scenario to pi1, srv1, vps2, b74 or the `molecule-libvirt` network:

- The only platform is `cp-srv1`. Each task of `destroy.yml` loops on `molecule_yml.platforms`, so it stops, undefines and deletes only `cp-srv1`. It never calls `virt_net`.
- In the driver's `create.yml`, the tasks that create and start the network have `when: item.network_name is not defined`. The platform sets `network_name`, so the scenario uses the running network and never changes it. If the network is not running, `create` fails. It does not create a new network.
- The images go to `~/.local/molecule/default/vms`, the same directory as the VMs of `molecule/default`, because both scenarios are named `default`. `destroy.yml` deletes only `cp-srv1.qcow2`, `cp-srv1-cloud-init.iso` and `.cp-srv1-expanded`, so the other images stay. The VMs of `si` (`pi`, `stream`) are also in that directory, and they stay too.
- Molecule writes its own inventory and `ansible.cfg`, so `hosts: all` in `converge.yml` is `cp-srv1` only. The scenario does not link `inventory/` or `group_vars/`.
- `molecule test`, `molecule destroy` and `molecule destroy --all` run from `roles/collect_prices` see only this scenario. Run from the root of the repository, they see only `molecule/default`, which this branch does not change.

One small risk stays. If someone renames the platform to `srv1`, `destroy.yml` destroys the VM `srv1` of `molecule/default`. A comment on the platform name is enough.

## Answer: the role works on origin/master without the Slack variables

File: `defaults/main.yml:296` (`collect_prices_notify`).

On `origin/master`, `slack_post_message_url` and `slack_token` are not defined, so `collect_prices_notify` is false. The role then writes no token, and the units have no `OnFailure` and no `collect-prices-notify report` line. `collect-prices-notify` gets empty strings for the URL and the channels, and nothing starts it. The converge works. But production has no alert at all (see Q2).

---

## S1. Should-fix: the playbook-wide Molecule converge now needs a collect-prices build

Files: `playbook.yml` (the new play), `inventory/groups.yml`, `tasks/main.yml:14-24`.

Problem: `molecule/default` links `inventory/groups.yml`, and its VM `srv1` is now in the group `collect_prices`. So the owner's usual `uv run molecule converge` also runs this role on the shared `srv1` VM. The role needs `../collect-prices/dist` on the controller. Without it, the assert fails for `srv1`, and Ansible skips `srv1` in the plays after it, `node_exporter` and `alloy` included. The converge then fails.

Failure scenario: a person with only the `ansible-automation` checkout runs `uv run molecule converge`. The converge fails on `srv1` with "Run deploy/build.sh in the collect-prices repository first". Nothing in the README of the repository explains it, because the README does not mention the role.

Suggested fix: in development, if the dist directory is missing, skip the role with a clear message (`ansible.builtin.meta: end_host` after a `debug`, only when `deployment_is_dev`). In production, the assert stays. Another option: say it in the role README, and the owner accepts it.

Developer answer: Fixed in de6a5e4 of ansible-automation: in playbook.yml the collect_prices role has `when: not deployment_is_dev | bool`, with a comment. So the converge of molecule/default skips it on its srv1 VM and needs no collect-prices build. The role's own scenario applies the role directly, so it is unaffected.

---

## Q1. Question: the stores and the first smoke run go to host_vars, outside the role folder

File: `README.md` of the role, "First deployment", step 2, and `defaults/main.yml:236-263`.

`collect_prices_sources` has only StatCan by default. The README says to set the stores and `collect_prices_requests_per_run: 5` in the `host_vars` of srv1. That is a second place outside the role folder, and the constraint allows only the play and the group. Also, `host_vars/` is not linked into Molecule.

Does the owner accept a `host_vars` entry? If not, put the store list in `defaults/main.yml`, as the si role did. The store ids and the API keys are public. For the smoke run, pass `-e collect_prices_requests_per_run=5` on the command line once. Then nothing outside the folder changes.

Developer answer: Fixed in 0ca323e of ansible-automation: the store list is in defaults/main.yml, and the README gives the smoke converge with `-e collect_prices_requests_per_run=5`. Nothing goes to host_vars.

---

## Q2. Question: does the owner accept a production collector with no alert?

Files: `defaults/main.yml:293-296`, `templates/collect-prices-collect.service.j2:6-9`.

On `origin/master`, a blocked site, a tripped breaker, a `wrong_store` incident or a crash on srv1 gives no message. Prometheus scrapes the metrics, but `CLAUDE.md` says that no Grafana alert rule exists yet. The owner learns about a problem only from the report, which stays on srv1. I see three options:

1. Converge on srv1 only after the branch with the Slack variables is merged.
2. Converge now, and the owner reads the incidents each day for the first week: `sudo collect-prices-run query "SELECT * FROM incidents WHERE acknowledged = 0"`.
3. Add a Grafana alert rule on `collect_prices_breaker_open` and on the age of the last successful run. That is outside the role folder.

If the owner agrees, option 2 is enough for the first weeks. Please write the choice in the role README.

Developer answer: For the owner: written in docs/owner-questions.md, question 1.

---

## Q3. Question: should srv1 back up the database before the first collect?

Files: `tasks/main.yml:181-187`, `README.md` of the role ("Backups").

srv1 is not in `backup_sources`, so the snippet is skipped. The daily copy stays on the disk of srv1 only. srv1 holds the borg repositories of the other hosts, but nothing copies its own data to pi1. The README says this clearly. But a failed disk then loses the whole price history, and that history cannot be collected again. Adding srv1 to `backup_sources` is outside the role folder and changes the backups of the whole host. Does the owner accept the risk for now? Today, a weekly `scp` of `/var/lib/private/collect-prices/backup/collect-prices.sqlite` to another machine costs nothing.

Developer answer: For the owner: written in docs/owner-questions.md, question 2.

---

## N1. Nit: small points in the upgrade path and the verify file

Files: `tasks/main.yml:47-61` and `:85-92`, `deploy/build.sh`, `molecule/default/verify.yml`.

- The wait does not see a command of `collect-prices-run`, which runs as a transient `run-u*.service`. If a person runs `match search` by hand during a converge, the role deletes the venv under it when `requirements.txt` changed. Then `init-db` fails on the lock, which is safe. One line in the role README is enough: do not converge during a manual command.
- `deploy/build.sh` writes the path `/opt/collect-prices/dist` into `requirements.txt`. If someone changes `collect_prices_home`, the install fails. A comment next to `collect_prices_home` says it.
- The old wheels stay in `/opt/collect-prices/dist`. The si role removed them.
- The verify file sends a fake alert with `collect-prices-notify@`. It does not test the whole path: a collect that exits with status 3, then `OnFailure`, then Slack. A collect with a manual source cannot open an alarm incident, so this is hard to test in a VM. The unit tests of `last_collect_alarms` cover the program side.

Developer answer: Fixed in de6a5e4: the role README says not to converge during a collect-prices-run command. A comment next to collect_prices_home says that build.sh writes that path. The role now removes the wheels of earlier builds. molecule.yml has a comment that the platform must never take a name of molecule/default. The full alarm path is not tested in the VM, as you say.
