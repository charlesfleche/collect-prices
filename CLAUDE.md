# collect-prices

Collects grocery basket prices near Pointe-Saint-Charles, Montreal. Read `docs/brief.md`
and `docs/architecture.md` first. Network rules are in `docs/politeness.md`: they are
mandatory for any code that touches the network.

## Commands

```sh
uv sync                              # create .venv from uv.lock (dev group included)
git config core.hooksPath .githooks  # once per clone: enable the pre-commit hook
uv run ruff check                    # lint
uv run ruff format                   # format (the hook runs --check)
uv run ty check                      # type check
uv run pytest                        # tests and doctests in src/
uv run collect-prices --help         # the command line tool
```

The pre-commit hook runs the four checks on the staged snapshot only, so unstaged work
does not block a commit. Every commit must pass them.

## Layout

- `src/collect_prices/`: the package. One module per component of `docs/architecture.md`.
- `src/collect_prices/sources/`: one adapter per kind of store, in the `ADAPTERS`
  registry (`docs/adding-a-source.md`). `manual.py` (top level) reads the CSV of
  `import-manual`; `matches.py` loads `src/collect_prices/data/matches/<source>.csv`.
- `src/collect_prices/dataset.py`: the tables of the exports and reports (one place for
  the price rules of `docs/architecture.md`, "From observations to prices").
  `export.py` writes them; `http/google_sheets.py` is the only Google code.
- `src/collect_prices/migrations/NNNN_name.sql`: schema migrations, applied in order.
- `tests/`: pytest. Tests never use the network; adapters use recorded responses in
  `tests/fixtures/`.
- `src/collect_prices/data/reference/`: the basket and the StatCan product list
  (research output), shipped in the package and read with `importlib.resources`.
- `config.example.toml`: documented configuration. Local `config.toml` and `state/` are
  ignored by git. `collect` and `probe` refuse to run without a configuration file
  (they must share the service database); `probe` also needs a terminal.

## Conventions

- Python 3.13 (Debian 13). Standard library first; add a runtime dependency only with
  a reason in the commit message. openpyxl (extra `xlsx`) and google-auth with requests
  (extra `gsheet`) are optional: import them inside the function that needs them.
- Money is `Decimal` in code and integer cents in the database (`money.to_cents`,
  half up). Never `float` for money or quantities.
- Sizes go through `units.parse_size`. It refuses what it does not understand; never
  guess a size, skip the product instead.
- Timestamps are UTC text `YYYY-MM-DDTHH:MM:SSZ` (`db.utc_now`, `db.format_timestamp`).
  The schema checks the format.
- Writes go in `with db.transaction(conn):` (the connection is in autocommit mode).
- A schema change is a new migration file. Never edit a committed migration, and never
  put BEGIN or COMMIT in one. One exception: a fix that gives the same result on every
  database where the old migration succeeded, and lets a database where it failed
  upgrade (0003 normalizes the sizes it copies, review m2 S1). The reviewer checks it.
- Network: only `collect_prices.http` may import httpx or another network library,
  sleep, or read the clock for a network decision (ruff `TID251` banned-api in
  `pyproject.toml` and `tests/test_network_isolation.py` enforce it). Everything else gets a `PoliteClient`, a `Clock` and a
  `random.Random`. Tests use `tests/fakes.py` (`FakeClock`, `FakeWeb`), never the
  network. Never run `probe` or `collect` against real sites from a development
  machine.
- Configuration keys are checked: unknown keys are errors. Document new keys in
  `config.example.toml`.
- Code, comments and docs in English. Commit each logical step separately; stage files
  by name, never `git add -A`. Do not stage `docs/politeness.md` or `docs/reviews/`
  unless you own them.
- If a decision of `docs/architecture.md` changes, update that file in the same commit.
