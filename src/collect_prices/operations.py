"""The network commands: collect, probe and source reset.

The command line parses arguments and calls these functions. Tests call them with a
fake clock and a fake transport.
"""

import json
import logging
import platform
import random
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from collect_prices import (
    db,
    discovery,
    matches,
    matching,
    metrics,
    probe,
    runs,
    scheduler,
    sources,
    storecheck,
)
from collect_prices.config import Config, SourceConfig, require_file
from collect_prices.errors import UsageError
from collect_prices.http import Clock, PoliteClient, SystemClock, Transport, raw, site_group
from collect_prices.http.clock import iso_week
from collect_prices.sources import records

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Environment:
    """What a network command needs besides the configuration; tests replace it."""

    clock: Clock = field(default_factory=SystemClock)
    rng: random.Random = field(default_factory=random.Random)
    transport: Transport | None = None
    # The machine; a site group with another run_on is skipped (politeness 5).
    hostname: str = field(default_factory=platform.node)


NO_RUN = 0


def _end_of_run(
    conn: sqlite3.Connection,
    config: Config,
    run_id: int,
    env: Environment,
    started: float,
    *,
    success: bool,
    write_metrics: bool,
) -> None:
    now = env.clock.now()
    runs.log_summary(conn, run_id)
    deleted = raw.prune(
        config.raw_dir,
        now,
        timedelta(days=config.network.raw_retention_days),
        config.network.raw_max_bytes,
    )
    if deleted:
        log.info("raw-pruned files=%d", len(deleted))
    # Only `collect` writes the metrics: the alerts watch the timer (review m2, Q2).
    if write_metrics and config.metrics_textfile is not None:
        info = metrics.RunInfo(now, env.clock.monotonic() - started, success)
        metrics.write_textfile(config.metrics_textfile, metrics.render(conn, info))


def _error_text(error: BaseException) -> str:
    if isinstance(error, (SystemExit, KeyboardInterrupt)):
        return "interrupted"
    return f"{type(error).__name__}: {error}"


def collect(config: Config, env: Environment, *, dry_run: bool = False) -> int:
    """One scheduled run over the enabled sources. Return the number of tasks run.

    A dry run prints the plan and changes nothing: no request, no ``runs`` row, no
    metrics file, so it cannot hide a broken timer (review of milestone 2, Q2).
    """
    with runs.process_lock(config.state_dir):
        conn = db.open_database(config.database)
        try:
            if dry_run:
                _dry_run(conn, config, env)
                return 0
            return _collect(conn, config, env)
        finally:
            conn.close()


# Incidents that need a person: a block or a stop of a source (review si-role S2).
ALARM_KINDS = ("breaker", "blocked", "challenge", "wrong_store", "many_gone", "timeouts")


def last_collect_alarms(config: Config) -> list[str]:
    """The incidents of ``ALARM_KINDS`` that the last ``collect`` run opened, as
    "source kind: signature" lines. ``collect`` exits with status 3 when there is one,
    so the unit fails and its OnFailure notification goes out."""
    conn = db.open_database(config.database)
    try:
        rows = conn.execute(
            """SELECT source, kind, signature FROM incidents
               WHERE run_id = (SELECT max(id) FROM runs WHERE command = 'collect')
                 AND kind IN (SELECT value FROM json_each(?)) ORDER BY id""",
            (json.dumps(ALARM_KINDS),),
        ).fetchall()
    finally:
        conn.close()
    return [f"{row[0]} {row[1]}: {row[2]}" for row in rows]


def _prepare_source(
    conn: sqlite3.Connection,
    config: Config,
    source: SourceConfig,
    client: PoliteClient,
    run_id: int,
    *,
    dry_run: bool = False,
) -> scheduler.SourceJob | None:
    """Store the source row, load its matches file, and build its job (no request)."""
    adapter = sources.ADAPTERS.get(source.adapter)
    if adapter is None:
        log.error("no-adapter source=%s adapter=%s", source.key, source.adapter)
        return None
    source_id = records.ensure_source(conn, source)
    path = matches.matches_file(config.matches_dir, source.key)
    if not adapter.uses_network:
        # A source without network gets its matches from its import (import-manual).
        # A file would remove them (review m3 S4).
        if path.exists():
            log.warning("matches source=%s: %s is ignored, the source has no network",
                        source.key, path)  # fmt: skip
        context = sources.SourceContext(conn, config, source, source_id, run_id, client)
        return adapter.job(context)
    sync = matches.sync_matches_in_transaction if dry_run else matches.sync_matches
    result = matches.SyncResult(0, 0, 0)
    seeded = conn.execute(
        "SELECT matches_seeded_at FROM sources WHERE id = ?", (source_id,)
    ).fetchone()[0]
    # The file is a seed, loaded once and only adding matches (review m8 S4); then
    # the match commands change the matches in the database.
    found = None
    if seeded is None:
        found = matches.read_matches(
            path,
            needs_url=adapter.uses_network,
            is_product_url=adapter.is_product_url,
            product_id_from_url=adapter.product_id_from_url,
        )
    if found is not None:
        now = client.clock.now()
        result = sync(conn, source_id, found, now, seed=True)
        conn.execute(
            "UPDATE sources SET matches_seeded_at = ? WHERE id = ?",
            (db.format_timestamp(now), source_id),
        )
    if result.added or result.updated or result.removed:
        log.info(
            "matches source=%s added=%d updated=%d removed=%d",
            source.key,
            result.added,
            result.updated,
            result.removed,
        )
    context = sources.SourceContext(conn, config, source, source_id, run_id, client)
    return adapter.job(context)


def _discover(
    conn: sqlite3.Connection,
    config: Config,
    env: Environment,
    run_id: int,
    *,
    only: str | None = None,
    items: set[str] | None = None,
    again: bool = False,
) -> list[tuple[str, discovery.DiscoveryResult]]:
    """The discovery searches of the sources whose adapter can search, one banner
    once, on the machine of their group. ``items`` limits the searches to these
    items. An item already searched for the banner is searched again only with
    ``again``: the matching phase spent its budget on such repeats."""
    results = []
    with PoliteClient(
        conn, config, run_id, clock=env.clock, rng=env.rng, transport=env.transport,
        purpose="search",
    ) as client:  # fmt: skip
        seen: set[str] = set()
        for source in _enabled(config, only):
            adapter = sources.ADAPTERS.get(source.adapter)
            if adapter is None or not hasattr(adapter, "search"):
                continue
            key = discovery.banner_key(source)
            spec = adapter.spec_for(source)  # ty: ignore[missing-attribute]
            groups = {site_group(host) for host in spec.hosts}
            other = [g for g in sorted(groups) if config.group(g).run_on not in {"", env.hostname}]
            if key in seen or other:
                continue
            seen.add(key)
            kept = discovery.forget(conn, source, items, env.clock.now()) if items and again else []
            result = discovery.run_discovery(conn, config, client, source, adapter, items=items)  # ty: ignore[invalid-argument-type]
            result.kept = kept
            log.info(
                "discovery source=%s searched=%d failed=%d left=%d stopped_by=%s",
                source.key, result.searched, result.failed, result.left, result.stopped_by,
            )  # fmt: skip
            results.append((source.key, result))
    return results


def run_search(
    config: Config,
    env: Environment,
    key: str,
    items: set[str] | None = None,
    *,
    again: bool = False,
) -> list[tuple[str, discovery.DiscoveryResult]]:
    """``match search``: the discovery searches of one source now, within the budget."""
    require_file(config, "match search")
    source = config.sources.get(key)
    if source is None or not source.enabled:
        raise UsageError(f"[sources.{key}] is not enabled in the configuration")
    with runs.process_lock(config.state_dir):
        conn = db.open_database(config.database)
        try:
            run_id = runs.start_run(conn, "match-search", env.clock.now())
            status = "failed"
            try:
                found = _discover(conn, config, env, run_id, only=key, items=items, again=again)
                status = "ok"
            finally:
                runs.finish_run(conn, run_id, env.clock.now(), status=status,
                                observations=0, errors=0, error_text=None)  # fmt: skip
            return found
        finally:
            conn.close()


def _other_machine(
    config: Config, job: scheduler.SourceJob, hostname: str
) -> tuple[str, str] | None:
    """(group, machine) if a site group of the job runs on another machine."""
    for group in sorted({site_group(host) for host in job.spec.hosts}):
        run_on = config.group(group).run_on
        if run_on and run_on != hostname:
            return group, run_on
    return None


def _enabled(config: Config, only: str | None = None) -> list[SourceConfig]:
    return [
        source
        for key, source in sorted(config.sources.items())
        if source.enabled and (only is None or key == only)
    ]


def _dry_run(conn: sqlite3.Connection, config: Config, env: Environment) -> None:
    # run_id 0 is no run: the client only reads (budgets, delays) in a dry run.
    with PoliteClient(
        conn, config, NO_RUN, clock=env.clock, rng=env.rng, transport=env.transport
    ) as client:
        for source in _enabled(config):
            with db.rolled_back(conn):
                job = _prepare_source(conn, config, source, client, NO_RUN, dry_run=True)
                if job is None:
                    continue
                the_plan = scheduler.preview_in_transaction(
                    conn,
                    client,
                    job,
                    timer_starts=config.timer_starts,
                    rng=env.rng,
                    week_budget=config.network.requests_per_week,
                )
            _print_plan(client, job, the_plan)
        _print_discovery(conn, config)


def _collect(
    conn: sqlite3.Connection,
    config: Config,
    env: Environment,
    *,
    only: str | None = None,
    command: str = "collect",
) -> int:
    started = env.clock.monotonic()
    run_id = runs.start_run(conn, command, env.clock.now())
    done = observations = errors = 0
    success = False
    error_text: str | None = None
    try:
        with PoliteClient(
            conn, config, run_id, clock=env.clock, rng=env.rng, transport=env.transport
        ) as client:
            enabled = _enabled(config, only)
            for position, source in enumerate(enabled):
                try:
                    job = _prepare_source(conn, config, source, client, run_id)
                except (matches.MatchError, records.StoreChanged) as error:
                    # A broken matches file or a changed store stops its source only.
                    log.error("source=%s %s", source.key, error)
                    errors += 1
                    continue
                if job is None:
                    continue
                if (other := _other_machine(config, job, env.hostname)) is not None:
                    log.info(
                        "skip source=%s reason=run_on group=%s machine=%s",
                        source.key,
                        *other,
                    )
                    continue
                result = scheduler.run_source(
                    conn,
                    client,
                    job,
                    timer_starts=config.timer_starts,
                    rng=env.rng,
                    week_budget=config.network.requests_per_week,
                    # Stores of one banner share its host and its budgets (review m3 Q2).
                    budget_share=1
                    + sum(s.adapter == source.adapter for s in enabled[position + 1 :]),
                )
                done += result.done
                observations += result.observed
                errors += result.failed
        if command == "collect" and only is None and config.discovery.enabled:
            # After the price run, which comes first (politeness 10.4). Only when
            # [discovery] enabled = true: never a search nobody asked for (smoke B1).
            _discover(conn, config, env, run_id)
        success = True
    except BaseException as error:
        error_text = _error_text(error)
        raise
    finally:
        status = "failed" if not success else ("partial" if errors else "ok")
        runs.finish_run(
            conn,
            run_id,
            env.clock.now(),
            status=status,
            observations=observations,
            errors=errors,
            error_text=error_text,
        )
        write = command == "collect"
        _end_of_run(conn, config, run_id, env, started, success=success, write_metrics=write)
    return done


def collect_source(config: Config, env: Environment, key: str, *, command: str) -> int:
    """Run the due work of one source now, with the same scheduler, quota and budgets
    as the timer (``import-statcan`` without ``--file``)."""
    source = config.sources.get(key)
    if source is None or not source.enabled:
        raise UsageError(f"[sources.{key}] is not enabled in the configuration")
    with runs.process_lock(config.state_dir):
        conn = db.open_database(config.database)
        try:
            return _collect(conn, config, env, only=key, command=command)
        finally:
            conn.close()


def _print_plan(client: PoliteClient, job: scheduler.SourceJob, the_plan: scheduler.Plan) -> None:
    """--dry-run: show the plan of one source."""
    print(
        f"{the_plan.source}: week {the_plan.week}, {the_plan.pending} pending,"
        f" {the_plan.runs_left} runs left, budget {the_plan.budget_left},"
        f" quota {the_plan.quota}"
    )
    for host in sorted(job.spec.hosts):
        earliest = db.format_timestamp(client.earliest_request(host))
        print(f"  earliest request to {host}: {earliest} (plus jitter)")
    for task in the_plan.tasks:
        print(f"  {task.url}")


def _print_discovery(conn: sqlite3.Connection, config: Config) -> None:
    """--dry-run: the searches that ``collect`` would add after the price run."""
    if not config.discovery.enabled:
        print("discovery: off ([discovery] enabled = false), no search")
        return
    seen: set[str] = set()
    for source in _enabled(config):
        adapter = sources.ADAPTERS.get(source.adapter)
        key = discovery.banner_key(source)
        if adapter is None or not hasattr(adapter, "search") or key in seen:
            continue
        seen.add(key)
        left = len(discovery.pending_items(conn, source))
        planned = min(left, config.discovery.searches_per_run)
        print(f"discovery {source.key}: up to {planned} searches, {left} items not searched")


def run_accept(
    config: Config,
    env: Environment,
    *,
    confirm: Callable[[storecheck.Checked], bool],
    candidate: int | None = None,
    product: tuple[str, str, str] | None = None,
    product_id: str | None = None,
    source_key: str | None = None,
    by: str | None = None,
    confidence: str = "exact",
) -> matching.Accepted | None:
    """``match accept``: read the product once at the store of the source, show it,
    and accept it if ``confirm`` says yes (smoke test 1, B2, B3, B8). ``candidate``:
    a candidate id; ``product``: (item, source, URL) found by a person."""
    with runs.process_lock(config.state_dir):
        conn = db.open_database(config.database)
        try:
            if candidate is not None:
                row, source = matching.candidate_target(conn, config, candidate, source_key)
                url, wanted, item = row["url"], row["source_product_id"], row["item_id"]
            elif product is not None:
                item, key, url = product
                source, wanted = matching.product_target(config, key, url, product_id)
            else:
                raise UsageError("give CANDIDATE_ID, or ITEM SOURCE URL")
            matching.check_item(conn, item)
            if candidate is not None and _recent(row["found_at"], env.clock.now()):
                checked = storecheck.from_candidate(row)
            else:
                checked = _check_product(conn, config, env, source, url=url, product_id=wanted)
            if not confirm(checked):
                return None
            now = env.clock.now()
            if candidate is not None:
                done = matching.accept_candidate(
                    conn, config, candidate, now, source_key=source.key, by=by,
                    confidence=confidence, url=checked.url,
                )  # fmt: skip
            else:
                done = matching.accept_product(
                    conn, config, item, source.key, checked.url, now=now, product_id=wanted,
                    by=by, confidence=confidence, product_name=checked.info.name,
                )  # fmt: skip
            _keep_reading(conn, source, checked)
            return done
        finally:
            conn.close()


def _keep_reading(
    conn: sqlite3.Connection, source: SourceConfig, checked: storecheck.Checked
) -> bool:
    """Record the price that ``match accept`` read as an observation, and the task of
    the week as done, so the collect does not read the product again this week
    (review testdrive S1). Not if the answer names another store than the source."""
    reading, read_at = checked.reading, checked.read_at
    if reading is None or read_at is None or checked.run_id is None:
        return False
    if source.store_id and reading.store_id and reading.store_id != source.store_id:
        log.warning("accept-reading-not-kept source=%s store=%s", source.key, reading.store_id)
        return False
    row = conn.execute(
        """SELECT p.id, p.url FROM products p JOIN sources s ON s.id = p.source_id
           WHERE s.key = ? AND p.source_product_id = ?""",
        (source.key, checked.info.source_product_id),
    ).fetchone()
    if row is None:
        return False
    stamp = db.format_timestamp(read_at)
    with db.transaction(conn):
        records.update_product(conn, row["id"], checked.info, read_at)
        records.record_observation(
            conn, run_id=checked.run_id, product_id=row["id"], observed_at=read_at,
            reading=reading, size_text=checked.info.size_text, size=checked.info.size,
        )  # fmt: skip
        conn.execute(
            """INSERT INTO tasks (source, iso_week, product_id, url, state, reason, updated_at)
               VALUES (?, ?, ?, ?, 'done', 'read by match accept', ?)
               ON CONFLICT (source, iso_week, url) DO UPDATE SET state = 'done',
                 reason = excluded.reason, updated_at = excluded.updated_at
               WHERE state = 'pending'""",
            (source.key, iso_week(read_at), row["id"], row["url"] or checked.url, stamp),
        )
    log.info("accept-reading-kept source=%s product=%s", source.key, row["id"])
    return True


# A candidate younger than this is accepted from the stored search result, without
# a request (politeness 10.4 after the Cloudflare challenge of 2026-12-08).
CANDIDATE_FRESH_FOR = timedelta(days=7)


def _recent(found_at: str, now: datetime) -> bool:
    return now - db.parse_timestamp(found_at) < CANDIDATE_FRESH_FOR


def _check_product(
    conn: sqlite3.Connection,
    config: Config,
    env: Environment,
    source: SourceConfig,
    *,
    url: str,
    product_id: str,
) -> storecheck.Checked:
    adapter = sources.ADAPTERS[source.adapter]
    for group in sorted({site_group(host) for host in adapter.spec_for(source).hosts}):  # ty: ignore[missing-attribute]
        run_on = config.group(group).run_on
        if run_on and run_on != env.hostname:
            # One machine per company (politeness 5), also for this one request.
            raise UsageError(f"group {group} runs on {run_on}: accept the match there")
    started = env.clock.monotonic()
    run_id = runs.start_run(conn, "match-accept", env.clock.now())
    success = False
    error_text: str | None = None
    try:
        source_id = records.ensure_source(conn, source)
        with PoliteClient(
            conn, config, run_id, clock=env.clock, rng=env.rng, transport=env.transport,
            max_retries=0,
        ) as client:  # fmt: skip
            context = sources.SourceContext(conn, config, source, source_id, run_id, client)
            checked = storecheck.read_product(context, adapter, url, product_id)
        success = True
        return replace(checked, run_id=run_id, read_at=env.clock.now())
    except BaseException as error:
        error_text = _error_text(error)
        raise
    finally:
        status = "ok" if success else "failed"
        runs.finish_run(conn, run_id, env.clock.now(), status=status, error_text=error_text)
        _end_of_run(conn, config, run_id, env, started, success=success, write_metrics=False)


def run_check_store(
    config: Config, env: Environment, key: str, product: str, store: str | None = None
) -> list[str]:
    """``probe --check-store``: one request for one product; the store of the answer."""
    source = config.sources.get(key)
    if source is None:
        raise UsageError(f"no [sources.{key}] in the configuration")
    adapter = sources.ADAPTERS.get(source.adapter)
    if adapter is None or not adapter.uses_network:
        raise UsageError(f"{key}: adapter {source.adapter} reads no website")
    with runs.process_lock(config.state_dir):
        conn = db.open_database(config.database)
        started = env.clock.monotonic()
        run_id = runs.start_run(conn, "check-store", env.clock.now())
        success = False
        error_text: str | None = None
        try:
            source_id = records.ensure_source(conn, source)  # the configured store
            with PoliteClient(
                conn, config, run_id, clock=env.clock, rng=env.rng, transport=env.transport,
                max_retries=0,
            ) as client:  # fmt: skip
                checked = storecheck.with_store(source, store)
                context = sources.SourceContext(conn, config, checked, source_id, run_id, client)
                lines = storecheck.check_store(context, adapter, product)
            success = True
            return lines
        except BaseException as error:
            error_text = _error_text(error)
            raise
        finally:
            status = "ok" if success else "failed"
            runs.finish_run(conn, run_id, env.clock.now(), status=status, error_text=error_text)
            _end_of_run(conn, config, run_id, env, started, success=success, write_metrics=False)
            conn.close()


def run_probe(
    config: Config, env: Environment, sites: Sequence[str] = (), *, force: bool = False
) -> list[probe.ProbeResult]:
    """Probe the candidate sites once each: the given keys, or by default every site
    that is not an enabled source (the service already reads those; politeness 13.5)."""
    enabled = {
        name
        for source in config.sources.values()
        if source.enabled
        for name in (source.key, source.adapter)
    }
    if sites:
        chosen = [site for site in probe.SITES if site.key in sites]
    else:
        chosen = [site for site in probe.SITES if site.key not in enabled]
        for site in probe.SITES:
            if site.key in enabled:
                log.info("probe-skip site=%s reason=enabled-source (name it to probe it)", site.key)
    unknown = set(sites) - {site.key for site in probe.SITES}
    if unknown:
        raise UsageError(f"unknown site: {', '.join(sorted(unknown))}")
    results = []
    with runs.process_lock(config.state_dir):
        conn = db.open_database(config.database)
        started = env.clock.monotonic()
        run_id = runs.start_run(conn, "probe", env.clock.now())
        success = False
        error_text: str | None = None
        try:
            with PoliteClient(
                conn,
                config,
                run_id,
                clock=env.clock,
                rng=env.rng,
                transport=env.transport,
                fetch_robots=True,  # probe reads robots.txt as a hint (politeness 4)
                max_retries=0,
                min_gap_between_requests=probe.MIN_GAP_SECONDS,
            ) as client:
                for site in chosen:
                    results.append(probe.probe_site(conn, client, run_id, site, force=force))
            success = True
        except BaseException as error:
            error_text = _error_text(error)
            raise
        finally:
            status = "ok" if success else "failed"
            runs.finish_run(conn, run_id, env.clock.now(), status=status, error_text=error_text)
            _end_of_run(conn, config, run_id, env, started, success=success, write_metrics=False)
            conn.close()
    return results


def reset_source(
    conn: sqlite3.Connection,
    key: str,
    ask: Callable[[str], str],
    show: Callable[[str], None],
    now_text: str,
) -> bool:
    """Show the open incidents of a source, then close its breaker after a "yes"."""
    row = conn.execute("SELECT * FROM source_state WHERE source = ?", (key,)).fetchone()
    incidents = conn.execute(
        "SELECT at, kind, host, url, status, signature, raw_path FROM incidents"
        " WHERE source = ? AND acknowledged = 0 ORDER BY at",
        (key,),
    ).fetchall()
    if row is None and not incidents:
        show(f"{key}: no breaker state and no open incident; nothing to reset")
        return False
    if row is not None:
        show(f"{key}: breaker {row['breaker']} since {row['opened_at']} ({row['reason']})")
    for incident in incidents:
        show(
            f"  {incident['at']} {incident['kind']} {incident['host']} {incident['url']}"
            f" status={incident['status']} signature={incident['signature']}"
            f" raw={incident['raw_path']}"
        )
    answer = ask(
        f"Close the breaker of {key} and acknowledge {len(incidents)} incident(s)? Type yes: "
    )
    if answer.strip().lower() != "yes":
        show("Nothing changed.")
        return False
    with db.transaction(conn):
        conn.execute(
            """UPDATE source_state SET breaker = 'closed', reason = ?, trip_weeks_in_row = 0,
               unparsable_in_row = 0 WHERE source = ?""",
            (f"reset by a person at {now_text}", key),
        )
        conn.execute("UPDATE incidents SET acknowledged = 1 WHERE source = ?", (key,))
        groups = conn.execute(
            "UPDATE group_state SET blocked_by = NULL WHERE blocked_by = ? RETURNING site_group",
            (key,),
        ).fetchall()
    show(f"{key}: breaker closed.")
    for (group,) in groups:
        show(f"{group}: site group block cleared.")
    return True
