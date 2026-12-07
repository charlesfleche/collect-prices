"""Small pure functions that return inline SVG charts as text.

The charts have no script. Colours come from CSS classes (``s0``, ``s1`` ...) whose
values the page sets for light and dark mode, so a store has the same colour in every
chart. Colour is never the only cue: each store also has its own marker shape, and the
lines and bars carry text labels. Each point has an SVG ``<title>``, which browsers
show on hover. A screen reader reads a chart (``role="img"``) as one image with its
label only, so each page puts a table with the same values under each chart.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html import escape

SHAPES = ("circle", "square", "triangle", "diamond", "down", "cross")


def fmt(value: float) -> str:
    """A coordinate with at most one decimal: short and stable for golden files."""
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def marker(shape: int, x: float, y: float, size: float = 4.0) -> str:
    """The marker of a store: one of ``SHAPES``, centred on (x, y)."""
    name = SHAPES[shape % len(SHAPES)]
    s = size
    if name == "circle":
        return f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(s)}"/>'
    if name == "square":
        return (
            f'<rect x="{fmt(x - s)}" y="{fmt(y - s)}" width="{fmt(2 * s)}" height="{fmt(2 * s)}"/>'
        )
    corners = {
        "triangle": [(0, -1.2), (1.1, 0.9), (-1.1, 0.9)],
        "down": [(0, 1.2), (1.1, -0.9), (-1.1, -0.9)],
        "diamond": [(0, -1.3), (1.3, 0), (0, 1.3), (-1.3, 0)],
        "cross": [
            (-0.4, -1.2), (0.4, -1.2), (0.4, -0.4), (1.2, -0.4), (1.2, 0.4), (0.4, 0.4),
            (0.4, 1.2), (-0.4, 1.2), (-0.4, 0.4), (-1.2, 0.4), (-1.2, -0.4), (-0.4, -0.4),
        ],
    }[name]  # fmt: skip
    points = " ".join(f"{fmt(x + dx * s)},{fmt(y + dy * s)}" for dx, dy in corners)
    return f'<polygon points="{points}"/>'


def legend_marker(shape: int, color: int) -> str:
    """A small inline SVG with the marker of a store, for legends and tables."""
    return (
        f'<svg class="key" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true">'
        f'<g class="mark s{color}">{marker(shape, 6, 6, 4)}</g></svg>'
    )


def nice_ticks(low: float, high: float, count: int = 4) -> list[float]:
    """Round tick values that cover [low, high].

    >>> nice_ticks(1.12, 1.87)
    [1.0, 1.2, 1.4, 1.6, 1.8, 2.0]
    """
    if high <= low:
        high = low + 1
    raw = (high - low) / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    start = math.floor(low / step) * step
    ticks = [round(start, 10)]
    while ticks[-1] < high:
        ticks.append(round(start + len(ticks) * step, 10))
    return ticks


@dataclass(frozen=True, slots=True)
class Bar:
    label: str
    value: float
    value_text: str
    color: int


def bar_chart(bars: Sequence[Bar], *, title: str, width: int = 600) -> str:
    """Horizontal bars from zero, the label above each bar and the value at its end."""
    row = 46
    height = row * len(bars) + 8
    longest = max((bar.value for bar in bars), default=0) or 1
    room = width - 110  # space for the value text after the longest bar
    parts = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img"'
        f' aria-label="{escape(title)}"><title>{escape(title)}</title>'
    ]
    for index, bar in enumerate(bars):
        top = index * row + 4
        length = max(bar.value / longest * room, 1)
        parts.append(
            f'<g class="bar s{bar.color}"><title>{escape(bar.label)}: '
            f"{escape(bar.value_text)}</title>"
            f'<text class="label" x="0" y="{fmt(top + 13)}">{escape(bar.label)}</text>'
            f'<rect x="0" y="{fmt(top + 19)}" width="{fmt(length)}" height="18" rx="2"/>'
            f'<text class="value" x="{fmt(length + 6)}" y="{fmt(top + 33)}">'
            f"{escape(bar.value_text)}</text></g>"
        )
    parts.append("</svg>")
    return "".join(parts)


@dataclass(frozen=True, slots=True)
class Point:
    x: float  # a day number (date.toordinal())
    y: float
    tip: str  # the hover text


@dataclass(frozen=True, slots=True)
class Series:
    label: str
    color: int
    shape: int
    points: list[Point]


@dataclass(frozen=True, slots=True)
class Step:
    """A reference level over a period: a monthly average from day ``start`` to ``end``."""

    start: float
    end: float
    y: float
    tip: str


@dataclass(frozen=True, slots=True)
class LineChart:
    title: str
    series: list[Series]
    x_range: tuple[float, float]
    x_label: Callable[[float], str]
    y_label: Callable[[float], str]
    reference: list[Step] = field(default_factory=list)
    reference_label: str = ""
    width: int = 600
    height: int = 240
    end_labels: bool = False
    # Two points further apart than this (in days) are not joined: a missing week
    # shows as a gap, not as a smooth change (review m6 N2).
    max_gap: float | None = None


def line_chart(chart: LineChart) -> str:
    """Lines with markers on a time axis, an optional dashed reference step line.

    With ``end_labels``, each line ends with the name of its series, so the chart
    reads without the legend.
    """
    left, right = 58, (112 if chart.end_labels else 16)
    top, bottom = 10, 26
    plot_w = chart.width - left - right
    plot_h = chart.height - top - bottom
    x0, x1 = chart.x_range
    if x1 <= x0:
        x0, x1 = x0 - 3, x0 + 3
    values = [p.y for s in chart.series for p in s.points] + [r.y for r in chart.reference]
    low, high = (min(values), max(values)) if values else (0.0, 1.0)
    pad = (high - low) * 0.08 or abs(high) * 0.05 or 1.0
    ticks = nice_ticks(low - pad, high + pad)
    y0, y1 = ticks[0], ticks[-1]

    def sx(x: float) -> float:
        return left + (x - x0) / (x1 - x0) * plot_w

    def sy(y: float) -> float:
        return top + plot_h - (y - y0) / (y1 - y0) * plot_h

    parts = [
        f'<svg class="chart" viewBox="0 0 {chart.width} {chart.height}" role="img"'
        f' aria-label="{escape(chart.title)}"><title>{escape(chart.title)}</title>'
    ]
    for tick in ticks:
        y = sy(tick)
        parts.append(
            f'<line class="grid" x1="{left}" x2="{left + plot_w}" y1="{fmt(y)}" y2="{fmt(y)}"/>'
            f'<text class="tick" x="{left - 6}" y="{fmt(y + 4)}" text-anchor="end">'
            f"{escape(chart.y_label(tick))}</text>"
        )
    for x, anchor in ((x0, "start"), (x1, "end")):
        parts.append(
            f'<text class="tick" x="{fmt(sx(x))}" y="{chart.height - 6}"'
            f' text-anchor="{anchor}">{escape(chart.x_label(x))}</text>'
        )
    if chart.reference:
        steps = [
            (max(step.start, x0), min(step.end, x1), step)
            for step in chart.reference
            if step.end >= x0 and step.start <= x1
        ]
        path = " ".join(f"M{fmt(sx(a))},{fmt(sy(s.y))}H{fmt(sx(b))}" for a, b, s in steps)
        parts.append(f'<path class="ref" d="{path}"/>')
        parts.extend(
            f'<line class="ref-hit" x1="{fmt(sx(a))}" x2="{fmt(sx(b))}" y1="{fmt(sy(s.y))}"'
            f' y2="{fmt(sy(s.y))}"><title>{escape(s.tip)}</title></line>'
            for a, b, s in steps
        )
        if chart.end_labels and steps:
            last = steps[-1]
            parts.append(
                f'<text class="ref-label" x="{fmt(sx(last[1]) + 6)}"'
                f' y="{fmt(sy(last[2].y) + 4)}">{escape(chart.reference_label)}</text>'
            )
    label_ys: list[float] = []
    for series in chart.series:
        if not series.points:
            continue
        points = sorted(series.points, key=lambda p: p.x)
        path = "".join(
            f"{
                'L'
                if i and (chart.max_gap is None or p.x - points[i - 1].x <= chart.max_gap)
                else 'M'
            }{fmt(sx(p.x))},{fmt(sy(p.y))}"
            for i, p in enumerate(points)
        )
        parts.append(f'<g class="series s{series.color}"><path class="line" d="{path}"/>')
        parts.append('<g class="mark">')
        parts.extend(
            f"<g><title>{escape(p.tip)}</title>{marker(series.shape, sx(p.x), sy(p.y))}</g>"
            for p in points
        )
        parts.append("</g>")
        if chart.end_labels:
            y = sy(points[-1].y) + 4
            while any(abs(y - other) < 13 for other in label_ys):
                y += 13  # keep labels of close lines apart
            label_ys.append(y)
            parts.append(
                f'<text class="end-label" x="{fmt(sx(points[-1].x) + 8)}" y="{fmt(y)}">'
                f"{escape(series.label)}</text>"
            )
        parts.append("</g>")
    parts.append("</svg>")
    return "".join(parts)
