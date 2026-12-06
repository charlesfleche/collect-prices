"""Time for network decisions: the only place that reads the real clock or sleeps.

Tests inject a fake clock whose sleep moves the time forward, so a simulated week
runs in milliseconds (docs/politeness.md section 12).
"""

import time
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

# Day and week budgets, ISO weeks and timer starts use the local time of the stores.
MONTREAL = ZoneInfo("America/Montreal")


class Clock(Protocol):
    def now(self) -> datetime:
        """The current time, timezone-aware."""
        ...

    def monotonic(self) -> float:
        """Seconds from an arbitrary origin, for durations."""
        ...

    def sleep(self, seconds: float) -> None:
        """Wait. A fake clock moves its time forward instead."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


def local(moment: datetime) -> datetime:
    return moment.astimezone(MONTREAL)


def iso_week(moment: datetime) -> str:
    """ISO week of ``moment`` in Montreal time, as ``YYYY-Www``."""
    year, week, _ = local(moment).isocalendar()
    return f"{year}-W{week:02d}"


def day_start(moment: datetime) -> datetime:
    """Midnight in Montreal of the day of ``moment``, in UTC."""
    start = local(moment).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(UTC)


def week_start(moment: datetime) -> datetime:
    """Monday midnight in Montreal of the ISO week of ``moment``, in UTC."""
    today = local(moment).replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - timedelta(days=today.weekday())
    # Rebuild the local time, so a DST change during the week does not shift midnight.
    return monday.replace(tzinfo=None).replace(tzinfo=MONTREAL).astimezone(UTC)


def week_end(moment: datetime) -> datetime:
    """Next Monday midnight in Montreal, in UTC."""
    monday = local(week_start(moment)).replace(tzinfo=None)
    return (monday + timedelta(days=7)).replace(tzinfo=MONTREAL).astimezone(UTC)


def previous_iso_week(moment: datetime) -> str:
    return iso_week(week_start(moment) - timedelta(days=1))
