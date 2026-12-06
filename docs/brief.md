# Project brief

This file records the goals and the constraints that the owner gave at the start of the project. All team members read it before they work.

## Goal

The project collects the prices of a typical grocery basket at the major supermarkets in or near Pointe-Saint-Charles, Montreal. It compares the stores and tracks the prices over time.

## Requirements

- The basket comes from a normalized list, ideally from a government source, so that the comparison is fair.
- The collector stores the shelf price and the unit price of each product.
- The reports normalize the prices to a common unit (per kg, per L, per unit, per dozen).
- A new source (a new store or a new banner) must be easy to add.
- The data must export to CSV and to an Excel workbook. An update of an existing Google Sheet is the preferred target.
- A report must show the evolution of the prices over time.

## Technical constraints

- Python, managed with uv. Lint and format with ruff. Type check with ty.
- SQLite database.
- A Debian 13 server runs the collector through a systemd timer. The deployment is an Ansible role in the owner's `ansible-automation` repository, which follows the `slack_metrics` role pattern (`DynamicUser`, `LoadCredential`, `StateDirectory`).
- The collector reads all prices at most once a week. It can spread its requests over the whole week.
- The collector must be a polite client: it must never get the server banned by a supermarket web server.
- Reports are standalone HTML pages with inline SVG. No JavaScript libraries.

## Team workflow

The orchestrator (the main Claude session) plans the work and assigns tasks. Three agents do the implementation:

1. The developer writes the code and commits each logical step.
2. The reviewer reads each commit, challenges the decisions of the developer, and writes the review in `docs/reviews/`. The developer answers each point with a fix or a reason.
3. The good-citizen agent owns the network behavior: rate limits, robots.txt, identification, caching, retry and backoff, and the spread of the load over the week. It reviews every change that touches the network, and writes `docs/politeness.md`.
