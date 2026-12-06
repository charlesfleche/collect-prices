"""``collect-prices report OUTDIR``: standalone HTML pages (milestone 6).

``pages`` builds the HTML, ``svg`` the charts and ``text`` the words and number
formats. ``demo`` builds a synthetic database for ``demo-report``.
"""

from datetime import datetime
from pathlib import Path

from collect_prices.config import ReportConfig
from collect_prices.dataset import ReportData
from collect_prices.export import replace_atomically
from collect_prices.report.pages import Context, render_all
from collect_prices.report.text import Numbers, labels


def write_report(
    data: ReportData,
    directory: Path,
    now: datetime,
    settings: ReportConfig,
    *,
    demo: bool = False,
) -> list[Path]:
    """Write the pages in ``directory`` (created if missing); return their paths."""
    ctx = Context(
        data, now, labels(settings.language), Numbers(settings.number_format), demo,
        settings.min_coverage,
    )  # fmt: skip
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, html in render_all(ctx).items():
        path = directory / name

        def write(target: Path, html: str = html) -> None:
            target.write_text(html, encoding="utf-8")

        replace_atomically(path, write)
        written.append(path)
    return written
