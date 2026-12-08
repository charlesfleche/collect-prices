"""The four HTML pages of ``collect-prices report``, as text.

Each page is standalone: inline CSS, inline SVG, no script. They share one layout,
one style sheet and one colour and marker per store (by the order of the store keys).
The numbers come from ``dataset``, so they are the numbers of the exports.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from html import escape

from collect_prices.config import ReportConfig
from collect_prices.dataset import (
    MIN_COMMON_ITEMS,
    MIN_PAIR_ITEMS,
    CommonItems,
    Item,
    Reading,
    ReportData,
    Store,
    common_items,
    latest_choices,
    price_index,
    product_changes,
    weekly_basket,
    weekly_choices,
)
from collect_prices.http.clock import iso_week, local
from collect_prices.report import svg
from collect_prices.report.text import Numbers, short_date

PAGES = ("index", "items", "evolution", "quality")
WEEKS_SHOWN = 52
CHANGES_WEEKS = 8
PALETTE_LIGHT = (
    "#0072b2",
    "#c84b00",
    "#007a5a",
    "#b04f8c",
    "#8a6200",
    "#4b4b9b",
    "#00788a",
    "#a8323e",
)
PALETTE_DARK = (
    "#56b4e9",
    "#f0884a",
    "#3dd6a6",
    "#e8a6cb",
    "#f0b840",
    "#a5a5f0",
    "#4fd0e0",
    "#ff8e98",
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
        "td.best{background:var(--best);font-weight:600}.old{color:var(--muted)}"
        "details.data{margin:.5rem 0 1rem}details.data table{font-size:.9rem}"
        ".badge{display:inline-block;font-size:.75rem;font-weight:400;border:1px solid;"
        "border-radius:3px;padding:0 .3rem;margin-left:.2rem}"
        ".chart{width:100%;max-width:520px;height:auto;font-size:16px;"
        "font-variant-numeric:tabular-nums}.multiples .chart{max-width:none;font-size:13px}"
        ".chart text{fill:var(--fg)}.chart .tick{fill:var(--muted);font-size:13px}"
        ".multiples .chart .tick{font-size:12px}.scroll td:first-child{min-width:8rem}"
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
    settings: ReportConfig = field(default_factory=ReportConfig)

    @property
    def min_coverage(self) -> Decimal:
        return self.settings.min_coverage

    @property
    def current_week(self) -> str:
        return iso_week(self.now)

    def shown_weeks(self) -> list[str]:
        """The complete weeks drawn on the evolution page: the last 52 (review m6 N2)."""
        first = iso_week(self.now - timedelta(weeks=WEEKS_SHOWN))
        weeks = {r.week for r in self.data.readings}
        return sorted(w for w in weeks if first < w < self.current_week)

    def is_old(self, reading: Reading) -> bool:
        """Older than ``max_age_days``: never "lowest", shown greyed (review m6 S4)."""
        age = local(self.now).date() - date.fromisoformat(reading.date)
        return age.days > self.settings.max_age_days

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

    def stopped(self, key: str) -> str | None:
        """Why the source reads nothing now: its breaker, or the breaker of its site
        group, open this ISO week or disabled; None if it runs (review testdrive S6)."""
        status = self.data.statuses.get(key)
        if status is None:
            return None
        since = (status.opened_at or "")[:10] or "?"
        by = ""
        if status.blocked_by is not None:
            by = " " + self.text["blocked_by"].format(source=self.store(status.blocked_by).name)
        if status.breaker == "disabled":
            return self.text["state_disabled"].format(since=since) + by
        if status.opened_week == self.current_week:
            monday = week_start(self.current_week) + timedelta(weeks=1)
            return self.text["state_open"].format(since=since, until=monday.isoformat()) + by
        return None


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


def french(text: str) -> str:
    """French words in an English page, read with French rules (review m6 N1)."""
    return f'<span lang="fr">{escape(text)}</span>'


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


def _comparison(ctx: Context, extended: bool) -> list[str]:
    """The comparable basket of the last complete week: the NNFB, or the extended
    basket (the NNFB and the extra items)."""
    t, n, data = ctx.text, ctx.numbers, ctx.data
    items = [item for item in data.items if extended or item.basket == "nnfb"]
    names = {item.item_id for item in items}
    found = [r for r in data.readings if r.item_id in names]
    weekly = weekly_basket(found, len(items), ctx.min_coverage, approx=ctx.settings.compare_approx)
    rows = [dict(zip(weekly.columns, row, strict=True)) for row in weekly.rows]
    body = []
    current = ctx.current_week
    complete = [row["week"] for row in rows if row["week"] < current]
    if not rows:
        body.append(f"<p>{escape(t['no_data'])}</p>")
    else:
        # The last complete week; the current one only before any week is complete
        # (review m6 S3).
        week = max(complete) if complete else current
        this_week = [row for row in rows if row["week"] == week]
        compared = sorted(
            (row for row in this_week if row["compared"]), key=lambda r: r["comparable_cost"]
        )
        partial = [row for row in this_week if not row["compared"]]
        heading = "week_basket" if week < current else "week_basket_in_progress"
        if extended:
            heading = "extended_" + heading
        body.append(f"<h2>{escape(t[heading].format(week=week))}</h2>")
        if extended:
            body.append(f"<p>{escape(t['extended_note'].format(items=len(items)))}</p>")
        if complete and not extended:
            body.append(f"<p>{escape(t['current_week_note'].format(week=current))}</p>")
        threshold = n.number(ctx.min_coverage * 100, 0)
        if len(compared) < 2:
            note = t["no_comparison"].format(coverage=threshold, stores=len(compared))
            body.append(f"<p><strong>{escape(note)}</strong></p>")
        else:
            note = t["week_basket_note"].format(
                items=compared[0]["comparable_items"], stores=len(compared)
            )
            body.append(f"<p>{escape(note)}</p>")
        if len(compared) >= 2 and not extended:
            bars = [
                svg.Bar(
                    ctx.store(row["source"]).name,
                    float(row["comparable_cost"]),
                    n.money(row["comparable_cost"]),
                    ctx.color(row["source"]) % len(PALETTE_LIGHT),
                )
                for row in compared
            ]
            body.append(svg.bar_chart(bars, title=t["chart_bars"], width=400))
        if compared:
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
            body.extend(_same_prices(ctx, {r["source"]: r["comparable_cost"] for r in compared}))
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
            body.extend(
                _same_prices(ctx, {r["source"]: r["cost_of_priced_items"] for r in partial})
            )
    return body


def index_page(ctx: Context) -> str:
    t, data = ctx.text, ctx.data
    # The NNFB is the main comparison; the extended basket is a second view.
    body = _comparison(ctx, extended=False)
    if any(item.basket != "nnfb" for item in data.items):
        body.extend(_comparison(ctx, extended=True))
    body.extend(_common_items(ctx))
    current = ctx.current_week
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
                escape(ctx.stopped(store.key) or t["state_running"]),
            ]
        )
    body.append(
        _table(
            [
                (t["store"], False),
                (t["last_reading"], False),
                (t["days_ago"], True),
                (t["readings_week"].format(week=current), True),
                (t["state"], False),
            ],
            fresh_rows,
        )
    )
    return layout(ctx, "index", t["index_title_page"], "".join(body))


def _common_items(ctx: Context) -> list[str]:
    """Common items (review testdrive A4): the items that every compared store
    priced, latest price within ``max_age_days``. Not the basket. Shown below the
    ranking, and alone when the ranking is not possible."""
    t, n, data = ctx.text, ctx.numbers, ctx.data
    days = ctx.settings.max_age_days
    common = common_items(
        data.readings, [s.key for s in data.stores], local(ctx.now).date(), days,
        approx=ctx.settings.compare_approx,
    )  # fmt: skip
    body = [f"<h2>{escape(t['common_title'])}</h2>"]
    if not common.stores:
        body.append(f"<p>{escape(t['common_none'].format(items=MIN_COMMON_ITEMS))}</p>")
    else:
        names = {item.item_id: item.name for item in data.items}
        note = t["common_note"].format(items=len(common.items), stores=len(common.stores),
                                       days=days)  # fmt: skip
        body.append(f"<p><strong>{escape(note)}</strong></p>")
        cheapest = common.costs[common.stores[0]]
        rows = []
        for key in common.stores:
            cost = common.costs[key]
            more = (cost / cheapest - 1) * 100 if cheapest else Decimal(0)
            rows.append([
                ctx.store_label(key), n.money(cost), str(len(common.items)),
                "\N{EM DASH}" if key == common.stores[0] else f"+{n.number(more, 1)} %",
            ])  # fmt: skip
        body.append(_table(
            [(t["store"], False), (t["common_cost"], True), (t["items_priced"], True),
             (t["common_more"], True)],
            rows,
        ))  # fmt: skip
        body.extend(_same_prices(ctx, common.costs))
        listed = ", ".join(french(names.get(i, i)) for i in common.items)
        body.append(f"<p><small>{escape(t['common_items'])} {listed}</small></p>")
    left_out = []
    for key in sorted({*common.dropped, *common.without}):
        reason = ctx.stopped(key)
        if reason is None:
            reason = (
                t["common_dropped"].format(items=common.dropped[key])
                if key in common.dropped
                else t["common_without"].format(days=days)
            )
        left_out.append(f"<li>{ctx.store_label(key)}: {escape(reason)}</li>")
    if left_out:
        body.append(f"<p>{escape(t['common_left_out'])}</p><ul>{''.join(left_out)}</ul>")
    body.extend(_pair_matrix(ctx, common))
    body.extend(_approx_apart(ctx))
    return body


def _approx_apart(ctx: Context) -> list[str]:
    """The approximate matches, listed apart from the comparisons (review testdrive
    S4): an organic product is not the ordinary item of the basket."""
    if ctx.settings.compare_approx:
        return []
    t, n = ctx.text, ctx.numbers
    names = {item.item_id: item.name for item in ctx.data.items}
    by_store: dict[str, list[Reading]] = defaultdict(list)
    for (source, _item), reading in sorted(latest_choices(ctx.data.readings).items()):
        if reading.confidence != "exact" and not ctx.is_old(reading):
            by_store[source].append(reading)
    if not by_store:
        return []
    body = [f"<h3>{escape(t['approx_title'])}</h3><p>{escape(t['approx_note'])}</p>"]
    for key, found in sorted(by_store.items()):
        listed = ", ".join(
            f"{french(names.get(r.item_id, r.item_id))}: {french(r.product)}"
            f" ({n.money(r.shelf_price)})"
            for r in found
        )
        body.append(
            f"<details><summary>{ctx.store_label(key)} \N{EN DASH}"
            f" {escape(t['approx_count'].format(count=len(found)))}</summary>"
            f"<p>{listed}</p></details>"
        )
    return body


def _same_prices(ctx: Context, costs: Mapping[str, Decimal | None]) -> list[str]:
    """A note under stores of one banner with the same cost: IGA shows one online
    price for its stores (review testdrive A2, S6)."""
    by_banner: dict[str, list[str]] = defaultdict(list)
    for key in costs:
        by_banner[ctx.store(key).banner].append(key)
    notes = []
    for banner, keys in sorted(by_banner.items()):
        if len(keys) > 1 and len({costs[k] for k in keys}) == 1:
            notes.append(ctx.text["same_prices"].format(banner=banner, stores=len(keys)))
    return [f"<p>{escape(note)}</p>" for note in notes]


def _pair_matrix(ctx: Context, common: CommonItems) -> list[str]:
    """Each cell: how much more (or less) the row store costs than the column store,
    on the items both priced (geometric mean of the ratios), with the item count."""
    t, n = ctx.text, ctx.numbers
    keys = sorted({key for pair in common.pairs for key in pair})
    if len(keys) < 2:
        return []
    rows = []
    for key in keys:
        row = [ctx.store_label(key)]
        for other in keys:
            pair = common.pairs.get((key, other))
            if pair is None:
                row.append('<span class="muted">\N{EM DASH}</span>')
                continue
            ratio, count = pair
            diff = (ratio - 1) * 100
            sign = "+" if diff > 0 else ""
            row.append(f"{sign}{n.number(diff, 1)} %<br><small>{count} {t['items_short']}</small>")
        rows.append(row)
    head = [(t["store"], False)] + [(escape(ctx.store(k).name), True) for k in keys]
    note = t["pairs_note"].format(items=MIN_PAIR_ITEMS, days=ctx.settings.max_age_days)
    return [f"<h3>{escape(t['pairs_title'])}</h3><p>{escape(note)}</p>", _table(head, rows)]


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


def _lowest(
    ctx: Context, item: Item, latest: Mapping[tuple[str, str], Reading]
) -> tuple[Decimal | None, int]:
    """The lowest current price per unit of a row and the number of banners that
    compete, or (None, n). An old price (review m6 S4) and an out-of-stock price
    (review testdrive S3) never compete. Below ``min_lowest_stores`` banners, no
    price is the lowest (S2). Stores of one banner count once: IGA shows one online
    price for its stores (A2)."""
    competing = [
        found
        for s in ctx.data.stores
        if (found := latest.get((s.key, item.item_id))) is not None
        and found.normalized_price is not None
        and found.available
        and (found.confidence == "exact" or ctx.settings.compare_approx)  # S4
        and not ctx.is_old(found)
    ]
    banners = len({found.banner for found in competing})
    if banners < max(2, ctx.settings.min_lowest_stores):
        return None, banners
    return min(found.normalized_price for found in competing if found.normalized_price), banners


def _item_cell(
    ctx: Context, reading: Reading, lowest: tuple[Decimal | None, int], unit: str
) -> str:
    t, n = ctx.text, ctx.numbers
    price = reading.normalized_price
    main = n.per_unit(price, unit) if price is not None else n.money(reading.shelf_price)
    old = ctx.is_old(reading)
    best = price is not None and price == lowest[0] and not old and reading.available
    badges = ""
    if best:
        label = t["lowest_of"].format(stores=lowest[1])
        badges += f'<span class="badge">{escape(label)}</span>'
    if not reading.available:
        badges += f'<span class="badge">{escape(t["out_of_stock"])}</span>'
    if reading.on_sale:
        badges += f'<span class="badge">{escape(t["sale"])}</span>'
    if reading.confidence == "approx":
        badges += f'<span class="badge">{escape(t["substitute"])}</span>'
    when = t["old_price"].format(date=reading.date) if old else reading.date
    cell = (
        f"{main}{badges}<br><small>{french(reading.product)}</small>"
        f"<br><small>{escape(when)}</small>"
    )
    if old:
        return f'<span class="old">{cell}</span>'
    return f"\x00best\x00{cell}" if best else cell


def items_page(ctx: Context) -> str:
    t, n, data = ctx.text, ctx.numbers, ctx.data
    latest = latest_choices(data.readings)
    bench = _benchmark_latest(ctx)
    note = t["items_note"].format(
        days=ctx.settings.max_age_days, stores=max(2, ctx.settings.min_lowest_stores)
    )
    body = [f"<p>{escape(note)}</p>", _legend(ctx)]
    categories: dict[str, list] = defaultdict(list)
    for item in data.items:
        categories[item.category].append(item)
    head = [(t["item"], False)] + [(ctx.store_label(s.key), True) for s in data.stores]
    head.append((escape(t["statcan_qc"]), True))
    for category, items in categories.items():
        rows = []
        for item in items:
            lowest = _lowest(ctx, item, latest)
            unit = ctx.unit(item.normalization_unit)
            extra = (
                "" if item.basket == "nnfb" else f'<span class="badge">{escape(t["extra"])}</span>'
            )
            row = [
                f"{french(item.name)}{extra}<br><small>{escape(item.name_en)} \N{MIDDLE DOT}"
                f" {escape(t['reference'])} {escape(item.reference)}</small>"
            ]
            for store in data.stores:
                reading = latest.get((store.key, item.item_id))
                if reading is None:
                    row.append(f'<span class="muted">{escape(t["no_price"])}</span>')
                else:
                    row.append(_item_cell(ctx, reading, lowest, unit))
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


def _data_table(ctx: Context, head: Sequence[tuple[str, bool]], rows: list[list[str]]) -> str:
    """The values of a chart, for screen readers and exact numbers (review m6 S5)."""
    return (
        f'<details class="data"><summary>{escape(ctx.text["chart_data"])}</summary>'
        f"{_table(head, rows)}</details>"
    )


def evolution_page(ctx: Context) -> str:
    t, data = ctx.text, ctx.data
    weeks = ctx.shown_weeks()
    shown = set(weeks)
    found = [r for r in data.readings if r.week in shown]
    x_range = (
        (float(week_start(weeks[0]).toordinal()), float(week_start(weeks[-1]).toordinal()))
        if weeks
        else (0.0, 1.0)
    )
    body = [_index_section(ctx, found, x_range)]
    body.append(f"<h2>{escape(t['per_item_title'])}</h2>")
    body.append(f"<p>{escape(t['per_item_note'])}</p>{_legend(ctx)}")
    body.extend(_item_charts(ctx, found, weeks, x_range))
    return layout(ctx, "evolution", t["evolution_title"], "".join(body))


def _index_section(ctx: Context, found: list[Reading], x_range: tuple[float, float]) -> str:
    t, n, data = ctx.text, ctx.numbers, ctx.data
    body = [f"<h2>{escape(t['index_title'])}</h2>"]
    index = {
        key: series
        for key, series in price_index(
            found, len(data.items), ctx.min_coverage, ctx.settings.min_index_items
        ).items()
        if series.points
    }
    if not any(len(series.points) >= 2 for series in index.values()):
        coverage = n.number(ctx.min_coverage * 100, 0)
        body.append(f"<p>{escape(t['index_need_two'].format(coverage=coverage))}</p>")
    else:
        series = []
        table_rows = []
        for key, found_series in index.items():
            name = ctx.store(key).name
            points = []
            for w, v, count in found_series.points:
                tip = f"{name} \N{MIDDLE DOT} {w} \N{MIDDLE DOT} {n.number(v, 1)}"
                points.append(svg.Point(week_start(w).toordinal(), float(v), tip))
                table_rows.append([w, ctx.store_label(key), n.number(v, 1), str(count)])
            color = ctx.color(key)
            series.append(svg.Series(name, color % len(PALETTE_LIGHT), color, points))
        chart = svg.LineChart(
            t["chart_index"],
            series,
            x_range,
            _x_label(ctx),
            lambda y: n.number(Decimal(str(y)), 1),
            width=400,
            height=260,
            end_labels=True,
            max_gap=7,
        )
        body.append(svg.line_chart(chart))
        body.append(
            _data_table(
                ctx,
                [(t["week"], False), (t["store"], False), (t["index"], True),
                 (t["items_compared"], True)],
                sorted(table_rows, key=lambda row: row[0]),
            )
        )  # fmt: skip
        note = t["index_note"].format(items=ctx.settings.min_index_items)
        body.append(f'<p class="muted">{escape(note)}</p>')
        for key, found_series in index.items():
            for week in found_series.bases[1:]:
                rebase = t["index_rebase"].format(store=ctx.store(key).name, week=week)
                body.append(f"<p>{escape(rebase)}</p>")
    return "".join(body)


def _item_charts(
    ctx: Context, found: list[Reading], weeks: list[str], x_range: tuple[float, float]
) -> list[str]:
    """One small chart per item, with the StatCan step line and a data table."""
    t, n, data = ctx.text, ctx.numbers, ctx.data
    body = []
    weekly = weekly_choices(found)
    by_item: dict[str, dict[str, list[svg.Point]]] = defaultdict(lambda: defaultdict(list))
    item_rows: dict[str, list[list[str]]] = defaultdict(list)
    for (week, source, item_id), reading in sorted(weekly.items()):
        if reading.normalized_price is None:
            continue
        unit = ctx.unit(reading.normalization_unit)
        price = n.per_unit(reading.normalized_price, unit)
        by_item[item_id][source].append(
            svg.Point(
                week_start(week).toordinal(),
                float(reading.normalized_price),
                f"{ctx.store(source).name} \N{MIDDLE DOT} {week} \N{MIDDLE DOT}"
                f" {price} \N{MIDDLE DOT} {reading.product}",
            )
        )
        # The store name without its marker: these tables are many (page size, N2)
        item_rows[item_id].append([week, escape(ctx.store(source).name), price])
    reference: dict[str, list[svg.Step]] = defaultdict(list)
    reference_rows: dict[str, list[list[str]]] = defaultdict(list)
    table = data.benchmark
    for row in table.rows:
        values = dict(zip(table.columns, row, strict=True))
        if values["geography"] != "Quebec" or values["normalized_price"] is None:
            continue
        year, month = (int(part) for part in values["month"].split("-"))
        start = date(year, month, 1)
        end = date(year + month // 12, month % 12 + 1, 1)
        if weeks and end < week_start(weeks[0]):
            continue
        unit = ctx.unit(values["normalization_unit"])
        price = n.per_unit(values["normalized_price"], unit)
        reference[values["item_id"]].append(
            svg.Step(
                start.toordinal(),
                end.toordinal(),
                float(values["normalized_price"]),
                f"{t['statcan_qc']} \N{MIDDLE DOT} {values['month']} \N{MIDDLE DOT} {price}",
            )
        )
        reference_rows[values["item_id"]].append([values["month"], escape(t["statcan_qc"]), price])
    missing = []
    categories: dict[str, list[str]] = defaultdict(list)
    for item in data.items:
        if item.item_id not in by_item:
            missing.append(item)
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
            max_gap=7,
        )
        rows = item_rows[item.item_id] + reference_rows.get(item.item_id, [])
        details = _data_table(
            ctx, [(t["week"], False), (t["store"], False), (t["price"], True)], rows
        )
        categories[item.category].append(
            f"<figure><h3>{french(item.name)} <small>({escape(t['per'])} {escape(unit)})"
            f"</small></h3>{svg.line_chart(chart)}{details}</figure>"
        )
    for category, figures in categories.items():
        body.append(
            f'<details open><summary><h3 style="display:inline">{escape(_category(category))}'
            f'</h3></summary><div class="multiples">{"".join(figures)}</div></details>'
        )
    # Review testdrive N1: an item without a chart may have readings in the current
    # week. List only the items without any reading, and say when no week is complete.
    if not weeks:
        body.append(f"<p>{escape(t['no_complete_week'])}</p>")
    read = {r.item_id for r in data.readings}
    never = [item for item in missing if item.item_id not in read]
    if never:
        names = ", ".join(french(item.name) for item in never)
        body.append(f"<h2>{escape(t['no_readings'])}</h2><p>{names}</p>")
    return body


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
    body.append(f"<h2>{escape(t['source_state'])}</h2>")
    body.append(
        _table(
            [(t["store"], False), (t["state"], False)],
            [
                [ctx.store_label(s.key), escape(ctx.stopped(s.key) or t["state_running"])]
                for s in data.stores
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
    body.append(f"<h2>{escape(t['product_changes'])}</h2>")
    first = iso_week(ctx.now - timedelta(weeks=CHANGES_WEEKS))
    changes = [c for c in product_changes(data.readings) if c[0] > first]
    if not changes:
        body.append(f"<p>{escape(t['no_product_changes'])}</p>")
    else:
        body.append(f"<p>{escape(t['product_changes_note'])}</p>")
        n = ctx.numbers

        def product(reading: Reading) -> str:
            price = reading.normalized_price
            unit = ctx.unit(reading.normalization_unit)
            shown = n.money(reading.shelf_price) if price is None else n.per_unit(price, unit)
            return f"{french(reading.product)}<br><small>{shown}</small>"

        body.append(
            _table(
                [(t["week"], False), (t["store"], False), (t["item"], False),
                 (t["before"], False), (t["after"], False)],
                [
                    [week, ctx.store_label(source), french(after.item_name), product(before),
                     product(after)]
                    for week, source, before, after in reversed(changes)
                ],
            )
        )  # fmt: skip
    body.append(f"<h2>{escape(t['unmatched'])}</h2>")
    names = {item.item_id: item.name for item in data.items}
    for store in data.stores:
        missing = data.unmatched.get(store.key, [])
        count = t["unmatched_count"].format(count=len(missing), total=len(data.items))
        listed = ", ".join(french(names[i]) for i in missing) or "\N{EM DASH}"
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
