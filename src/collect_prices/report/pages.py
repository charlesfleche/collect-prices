"""The four HTML pages of ``collect-prices report``, as text.

Each page is standalone: inline CSS, inline SVG, no script. They share one layout,
one style sheet and one colour and marker per store (by the order of the store keys).
The numbers come from ``dataset``, so they are the numbers of the exports.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from html import escape

from collect_prices.dataset import (
    DEFAULT_MIN_COVERAGE,
    ReportData,
    Store,
    basket_index,
    latest_choices,
    weekly_basket,
    weekly_choices,
)
from collect_prices.http.clock import iso_week, local
from collect_prices.report import svg
from collect_prices.report.text import Numbers, short_date

PAGES = ("index", "items", "evolution", "quality")
PALETTE_LIGHT = (
    "#0072b2",
    "#c84b00",
    "#007a5a",
    "#b04f8c",
    "#8a6200",
    "#4b4b9b",
    "#5f5f5f",
    "#1f1f1f",
)
PALETTE_DARK = (
    "#56b4e9",
    "#f0884a",
    "#3dd6a6",
    "#e8a6cb",
    "#f0b840",
    "#a5a5f0",
    "#b8b8b8",
    "#f2f2f2",
)


def _style() -> str:
    light = "".join(f"--s{i}:{c};" for i, c in enumerate(PALETTE_LIGHT))
    dark = "".join(f"--s{i}:{c};" for i, c in enumerate(PALETTE_DARK))
    colors = "".join(
        f".s{i} .line{{stroke:var(--s{i})}}.s{i} .mark,.bar.s{i} rect,.mark.s{i}"
        f"{{fill:var(--s{i})}}.s{i} .end-label{{fill:var(--s{i})}}"
        for i in range(len(PALETTE_LIGHT))
    )
    return (
        ":root{color-scheme:light dark;--bg:#fff;--fg:#1b1b1b;--muted:#5c5c5c;--grid:#dedede;"
        "--best:#e3f2e6;--warn:#fff3d6;" + light + "}"
        "@media (prefers-color-scheme:dark){:root{--bg:#141414;--fg:#ececec;--muted:#a8a8a8;"
        "--grid:#363636;--best:#1d3a26;--warn:#3a3016;" + dark + "}}"
        "*{box-sizing:border-box}"
        "body{margin:0;background:var(--bg);color:var(--fg);"
        "font:16px/1.45 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}"
        "header,main,footer{max-width:980px;margin:0 auto;padding:0 1rem}"
        "header{padding-top:1rem}nav{display:flex;flex-wrap:wrap;gap:.25rem 1rem;"
        "margin:.5rem 0 1rem}nav a{color:inherit}nav a[aria-current]{font-weight:700;"
        "text-decoration:none}h1{font-size:1.5rem;margin:.2rem 0}h2{font-size:1.2rem;"
        "margin-top:2rem}h3{font-size:1rem;margin:.2rem 0}"
        ".muted,small{color:var(--muted)}.demo{background:var(--warn);padding:.5rem .75rem;"
        "border-radius:4px}"
        "table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}"
        "th,td{padding:.35rem .5rem;border-bottom:1px solid var(--grid);text-align:left;"
        "vertical-align:top}td.num,th.num{text-align:right;white-space:nowrap}"
        ".scroll{overflow-x:auto}.scroll th:first-child{position:sticky;left:0;"
        "background:var(--bg)}"
        "td.best{background:var(--best);font-weight:600}"
        ".badge{display:inline-block;font-size:.75rem;font-weight:400;border:1px solid;"
        "border-radius:3px;padding:0 .3rem;margin-left:.2rem}"
        ".chart{width:100%;height:auto;font-size:13px;font-variant-numeric:tabular-nums}"
        ".chart text{fill:var(--fg)}.chart .tick{fill:var(--muted);font-size:12px}"
        ".grid{stroke:var(--grid)}.line{fill:none;stroke-width:2.2}"
        ".ref{fill:none;stroke:var(--muted);stroke-width:1.6;stroke-dasharray:6 4}"
        ".ref-hit{stroke:transparent;stroke-width:10}.ref-label{fill:var(--muted)}"
        ".multiples{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));"
        "gap:1.25rem}.multiples figure{margin:0}.key{vertical-align:-1px;margin-right:.3rem}"
        ".legend{display:flex;flex-wrap:wrap;gap:.25rem 1rem;padding:0;list-style:none}"
        "details summary{cursor:pointer}"
        "footer{margin-top:2rem;padding-bottom:2rem;font-size:.9rem}" + colors
    )


@dataclass(frozen=True, slots=True)
class Context:
    """What every page needs besides the data."""

    data: ReportData
    now: datetime
    text: Mapping[str, str]
    numbers: Numbers
    demo: bool = False
    min_coverage: Decimal = DEFAULT_MIN_COVERAGE

    def color(self, key: str) -> int:
        keys = [store.key for store in self.data.stores]
        return keys.index(key) if key in keys else len(keys)

    def store(self, key: str) -> Store:
        return next((s for s in self.data.stores if s.key == key), Store(key, key, key))

    def store_label(self, key: str) -> str:
        index = self.color(key)
        marker = svg.legend_marker(index, index % len(PALETTE_LIGHT))
        return f"{marker}{escape(self.store(key).name)}"

    def unit(self, unit: str) -> str:
        return self.text.get(f"unit_{unit}", unit)


def week_start(week: str) -> date:
    year, number = week.split("-W")
    return date.fromisocalendar(int(year), int(number), 1)


def layout(ctx: Context, page: str, title: str, body: str) -> str:
    t = ctx.text
    nav = "".join(
        f'<a href="{name}.html"{' aria-current="page"' if name == page else ""}>'
        f"{escape(t['nav_' + name])}</a>"
        for name in PAGES
    )
    demo = f'<p class="demo">{escape(t["demo"])}</p>' if ctx.demo else ""
    generated = t["generated"].format(date=local(ctx.now).date().isoformat())
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)} \N{EM DASH} {escape(t['site_title'])}</title>"
        f"<style>{_style()}</style></head><body>"
        f'<header><p class="muted">{escape(t["site_title"])}</p><h1>{escape(title)}</h1>'
        f'<nav aria-label="Pages">{nav}</nav>{demo}</header>'
        f"<main>{body}</main>"
        f'<footer class="muted">{escape(generated)}</footer></body></html>\n'
    )


def _legend(ctx: Context) -> str:
    items = "".join(f"<li>{ctx.store_label(s.key)}</li>" for s in ctx.data.stores)
    return f'<ul class="legend">{items}</ul>'


def _table(head: Sequence[tuple[str, bool]], rows: Sequence[Sequence[str]]) -> str:
    """A table; ``head`` gives each column name and whether it holds numbers."""
    cells = "".join(f"<th{' class=num' if num else ''}>{name}</th>" for name, num in head)
    body = "".join(
        "<tr>"
        + "".join(
            f"<td{' class=num' if head[i][1] else ''}>{cell}</td>" for i, cell in enumerate(row)
        )
        + "</tr>"
        for row in rows
    )
    return (
        f'<div class="scroll"><table><thead><tr>{cells}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


# ---------------------------------------------------------------------- index


def index_page(ctx: Context) -> str:
    t, n, data = ctx.text, ctx.numbers, ctx.data
    weekly = weekly_basket(data.readings, len(data.items), ctx.min_coverage)
    rows = [dict(zip(weekly.columns, row, strict=True)) for row in weekly.rows]
    body = []
    if not rows:
        body.append(f"<p>{escape(t['no_data'])}</p>")
    else:
        week = max(row["week"] for row in rows)
        this_week = [row for row in rows if row["week"] == week]
        compared = sorted(
            (row for row in this_week if row["compared"]), key=lambda r: r["comparable_cost"]
        )
        partial = [row for row in this_week if not row["compared"]]
        body.append(f"<h2>{escape(t['week_basket'].format(week=week))}</h2>")
        threshold = n.number(ctx.min_coverage * 100, 0)
        if len(compared) < 2:
            body.append(f"<p>{escape(t['no_comparison'].format(coverage=threshold))}</p>")
        else:
            note = t["week_basket_note"].format(
                items=compared[0]["comparable_items"], stores=len(compared)
            )
            body.append(f"<p>{escape(note)}</p>")
        if compared:
            bars = [
                svg.Bar(
                    ctx.store(row["source"]).name,
                    float(row["comparable_cost"]),
                    n.money(row["comparable_cost"]),
                    ctx.color(row["source"]) % len(PALETTE_LIGHT),
                )
                for row in compared
            ]
            body.append(svg.bar_chart(bars, title=t["chart_bars"]))
            body.append(
                _table(
                    [(t["store"], False), (t["comparable_cost"], True),
                     (t["items_priced"], True), (t["full_cost"], True)],
                    [
                        [ctx.store_label(row["source"]), n.money(row["comparable_cost"]),
                         f"{row['items_priced']} / {row['items_in_basket']}",
                         n.money(row["cost_of_priced_items"])]
                        for row in compared
                    ],
                )
            )  # fmt: skip
        if partial:
            body.append(f"<h3>{escape(t['partial_title'])}</h3>")
            body.append(f"<p>{escape(t['partial_note'].format(coverage=threshold))}</p>")
            body.append(
                _table(
                    [(t["store"], False), (t["items_priced"], True), (t["partial_cost"], True)],
                    [
                        [ctx.store_label(row["source"]),
                         f"{row['items_priced']} / {row['items_in_basket']}",
                         n.money(row["cost_of_priced_items"])]
                        for row in sorted(partial, key=lambda r: r["source"])
                    ],
                )
            )  # fmt: skip
    body.append(f"<h2>{escape(t['freshness'])}</h2>")
    today = local(ctx.now).date()
    current = iso_week(ctx.now)
    last: dict[str, str] = {}
    this_week_items: dict[str, set[str]] = defaultdict(set)
    for reading in data.readings:
        last[reading.source] = max(last.get(reading.source, ""), reading.date)
        if reading.week == current:
            this_week_items[reading.source].add(reading.item_id)
    fresh_rows = []
    for store in data.stores:
        seen = last.get(store.key)
        days = "" if seen is None else str((today - date.fromisoformat(seen)).days)
        fresh_rows.append(
            [
                ctx.store_label(store.key),
                seen or "\N{EM DASH}",
                days,
                str(len(this_week_items[store.key])),
            ]
        )
    body.append(
        _table(
            [
                (t["store"], False),
                (t["last_reading"], False),
                (t["days_ago"], True),
                (t["readings_week"], True),
            ],
            fresh_rows,
        )
    )
    return layout(ctx, "index", t["site_title"], "".join(body))


# ---------------------------------------------------------------------- items


def _category(name: str) -> str:
    return name.replace("_", " ").capitalize()


def _benchmark_latest(ctx: Context) -> dict[str, tuple[str, Decimal]]:
    """item_id -> (month, price per normalization unit) of the latest Quebec month."""
    table = ctx.data.benchmark
    found: dict[str, tuple[str, Decimal]] = {}
    for row in table.rows:
        values = dict(zip(table.columns, row, strict=True))
        if values["geography"] != "Quebec" or values["normalized_price"] is None:
            continue
        if values["item_id"] not in found or values["month"] > found[values["item_id"]][0]:
            found[values["item_id"]] = (values["month"], values["normalized_price"])
    return found


def items_page(ctx: Context) -> str:
    t, n, data = ctx.text, ctx.numbers, ctx.data
    latest = latest_choices(data.readings)
    bench = _benchmark_latest(ctx)
    body = [f"<p>{escape(t['items_note'])}</p>", _legend(ctx)]
    categories: dict[str, list] = defaultdict(list)
    for item in data.items:
        categories[item.category].append(item)
    head = [(t["item"], False)] + [(ctx.store_label(s.key), True) for s in data.stores]
    head.append((escape(t["statcan_qc"]), True))
    for category, items in categories.items():
        rows = []
        for item in items:
            prices: dict[str, Decimal] = {}
            for s in data.stores:
                found = latest.get((s.key, item.item_id))
                if found is not None and found.normalized_price is not None:
                    prices[s.key] = found.normalized_price
            lowest = min(prices.values()) if len(prices) > 1 else None
            unit = ctx.unit(item.normalization_unit)
            row = [
                f"{escape(item.name)}<br><small>{escape(item.name_en)} \N{MIDDLE DOT}"
                f" {escape(t['reference'])} {escape(item.reference)}</small>"
            ]
            for store in data.stores:
                reading = latest.get((store.key, item.item_id))
                if reading is None:
                    row.append(f'<span class="muted">{escape(t["no_price"])}</span>')
                    continue
                price = reading.normalized_price
                main = (
                    n.per_unit(price, unit) if price is not None else n.money(reading.shelf_price)
                )
                badges = ""
                if price is not None and price == lowest:
                    badges += f'<span class="badge">{escape(t["lowest"])}</span>'
                if reading.on_sale:
                    badges += f'<span class="badge">{escape(t["sale"])}</span>'
                if reading.confidence == "approx":
                    badges += f'<span class="badge">{escape(t["substitute"])}</span>'
                cell = (
                    f"{main}{badges}<br><small>{escape(reading.product)}</small>"
                    f"<br><small>{reading.date}</small>"
                )
                if price is not None and price == lowest:
                    cell = f"\x00best\x00{cell}"
                row.append(cell)
            if item.item_id in bench:
                month, value = bench[item.item_id]
                row.append(f"{n.per_unit(value, unit)}<br><small>{month}</small>")
            else:
                row.append('<span class="muted">\N{EM DASH}</span>')
            rows.append(row)
        table = _table(head, rows).replace("<td class=num>\x00best\x00", '<td class="num best">')
        body.append(f"<h2>{escape(_category(category))}</h2>{table}")
    return layout(ctx, "items", t["items_title"], "".join(body))


# ------------------------------------------------------------------ evolution


def _x_label(ctx: Context):
    return lambda x: short_date(date.fromordinal(round(x)), ctx.text)


def evolution_page(ctx: Context) -> str:
    t, n, data = ctx.text, ctx.numbers, ctx.data
    weeks = sorted({r.week for r in data.readings})
    body = [f"<h2>{escape(t['index_title'])}</h2>"]
    if len(weeks) < 2:
        body.append(f"<p>{escape(t['index_need_two'])}</p>")
    x_range = (
        (float(week_start(weeks[0]).toordinal()), float(week_start(weeks[-1]).toordinal()))
        if weeks
        else (0.0, 1.0)
    )
    if len(weeks) >= 2:
        series = []
        for key, points in basket_index(data.readings).items():
            name = ctx.store(key).name
            series.append(
                svg.Series(
                    name,
                    ctx.color(key) % len(PALETTE_LIGHT),
                    ctx.color(key),
                    [
                        svg.Point(
                            week_start(w).toordinal(),
                            float(v),
                            f"{name} \N{MIDDLE DOT} {w} \N{MIDDLE DOT} {n.number(v, 1)}",
                        )
                        for w, v in points
                    ],
                )
            )
        chart = svg.LineChart(
            t["chart_index"],
            series,
            x_range,
            _x_label(ctx),
            lambda y: n.number(Decimal(str(y)), 1),
            end_labels=True,
            height=280,
        )
        body.append(svg.line_chart(chart))
        body.append(f'<p class="muted">{escape(t["index_note"])}</p>')
    body.append(f"<h2>{escape(t['per_item_title'])}</h2>")
    body.append(f"<p>{escape(t['per_item_note'])}</p>{_legend(ctx)}")
    weekly = weekly_choices(data.readings)
    by_item: dict[str, dict[str, list[svg.Point]]] = defaultdict(lambda: defaultdict(list))
    for (week, source, item_id), reading in weekly.items():
        if reading.normalized_price is None:
            continue
        unit = ctx.unit(reading.normalization_unit)
        by_item[item_id][source].append(
            svg.Point(
                week_start(week).toordinal(),
                float(reading.normalized_price),
                f"{ctx.store(source).name} \N{MIDDLE DOT} {week} \N{MIDDLE DOT}"
                f" {n.per_unit(reading.normalized_price, unit)} \N{MIDDLE DOT} {reading.product}",
            )
        )
    reference: dict[str, list[svg.Step]] = defaultdict(list)
    table = data.benchmark
    for row in table.rows:
        values = dict(zip(table.columns, row, strict=True))
        if values["geography"] != "Quebec" or values["normalized_price"] is None:
            continue
        year, month = (int(part) for part in values["month"].split("-"))
        start = date(year, month, 1)
        end = date(year + month // 12, month % 12 + 1, 1)
        unit = ctx.unit(values["normalization_unit"])
        reference[values["item_id"]].append(
            svg.Step(
                start.toordinal(),
                end.toordinal(),
                float(values["normalized_price"]),
                f"{t['statcan_qc']} \N{MIDDLE DOT} {values['month']} \N{MIDDLE DOT}"
                f" {n.per_unit(values['normalized_price'], unit)}",
            )
        )
    missing = []
    categories: dict[str, list[str]] = defaultdict(list)
    for item in data.items:
        if item.item_id not in by_item:
            missing.append(item.name)
            continue
        unit = ctx.unit(item.normalization_unit)
        series = [
            svg.Series(
                ctx.store(key).name,
                ctx.color(key) % len(PALETTE_LIGHT),
                ctx.color(key),
                by_item[item.item_id][key],
            )
            for key in [s.key for s in data.stores]
            if key in by_item[item.item_id]
        ]
        chart = svg.LineChart(
            t["chart_item"].format(unit=unit, item=item.name),
            series,
            x_range,
            _x_label(ctx),
            lambda y: n.money(Decimal(str(y))),
            reference=reference.get(item.item_id, []),
            reference_label=t["statcan_qc"],
            width=320,
            height=180,
        )
        categories[item.category].append(
            f"<figure><h3>{escape(item.name)} <small>({escape(t['per'])} {escape(unit)})"
            f"</small></h3>{svg.line_chart(chart)}</figure>"
        )
    for category, figures in categories.items():
        body.append(
            f'<details open><summary><h3 style="display:inline">{escape(_category(category))}'
            f'</h3></summary><div class="multiples">{"".join(figures)}</div></details>'
        )
    if missing:
        body.append(f"<h2>{escape(t['no_readings'])}</h2><p>{escape(', '.join(missing))}</p>")
    return layout(ctx, "evolution", t["evolution_title"], "".join(body))


# -------------------------------------------------------------------- quality


def quality_page(ctx: Context) -> str:
    t, data = ctx.text, ctx.data
    body = [f"<h2>{escape(t['runs'])}</h2>"]
    body.append(
        _table(
            [
                (t["command"], False),
                (t["started"], False),
                (t["status"], False),
                (t["observations"], True),
                (t["errors"], True),
            ],
            [
                [
                    escape(r["command"]),
                    r["started_at"],
                    escape(r["status"])
                    + (f"<br><small>{escape(r['error_text'])}</small>" if r["error_text"] else ""),
                    str(r["observations_count"]),
                    str(r["errors_count"]),
                ]
                for r in data.runs
            ],
        )
    )
    body.append(f"<h2>{escape(t['incidents'])}</h2>")
    if not data.incidents:
        body.append(f"<p>{escape(t['no_incidents'])}</p>")
    else:
        body.append(
            _table(
                [
                    (t["when"], False),
                    (t["source"], False),
                    (t["kind"], False),
                    (t["detail"], False),
                ],
                [
                    [
                        r["at"],
                        escape(r["source"]),
                        escape(r["kind"]),
                        escape(
                            " ".join(
                                str(v)
                                for v in (r["status"], r["signature"], r["url"])
                                if v is not None
                            )
                        ),
                    ]
                    for r in data.incidents
                ],
            )
        )
    body.append(f"<h2>{escape(t['unmatched'])}</h2>")
    names = {item.item_id: item.name for item in data.items}
    for store in data.stores:
        missing = data.unmatched.get(store.key, [])
        count = t["unmatched_count"].format(count=len(missing), total=len(data.items))
        listed = escape(", ".join(names[i] for i in missing)) or "\N{EM DASH}"
        body.append(
            f"<details><summary>{ctx.store_label(store.key)} \N{EN DASH} {escape(count)}"
            f"</summary><p>{listed}</p></details>"
        )
    return layout(ctx, "quality", t["quality_title"], "".join(body))


def render_all(ctx: Context) -> dict[str, str]:
    """File name -> HTML text of every page."""
    return {
        "index.html": index_page(ctx),
        "items.html": items_page(ctx),
        "evolution.html": evolution_page(ctx),
        "quality.html": quality_page(ctx),
    }
