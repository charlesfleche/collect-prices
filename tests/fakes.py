"""Fake clock and fake web sites for the network tests. Nothing here uses the network."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

START = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)  # Monday 10:00 in Montreal


class FakeClock:
    """Time moves only when someone sleeps, or when a test calls ``advance``."""

    def __init__(self, start: datetime = START) -> None:
        self._now = start
        self._monotonic = 0.0
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._monotonic

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.advance(seconds)

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)
        self._monotonic += seconds

    def step(self, seconds: float) -> None:
        """Move the wall clock only, as an NTP step does; the monotonic clock stays."""
        self._now += timedelta(seconds=seconds)


Handler = Callable[[httpx.Request], httpx.Response]
Route = httpx.Response | list[httpx.Response] | Handler


class FakeWeb:
    """A transport that answers from a table of URLs and records every request."""

    def __init__(self, clock: FakeClock, routes: dict[str, Route] | None = None) -> None:
        self.clock = clock
        self.routes: dict[str, Route] = dict(routes or {})
        self.requests: list[httpx.Request] = []
        self.times: list[datetime] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.times.append(self.clock.now())
        route = self.routes.get(str(request.url))
        if route is None:
            return httpx.Response(404, text="not found")
        if isinstance(route, list):
            return route.pop(0) if len(route) > 1 else route[0]
        if isinstance(route, httpx.Response):
            return route
        return route(request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]


def html(
    text: str = "<html><title>Lait 2 %</title><p>4,99 $</p></html>", **kwargs
) -> httpx.Response:
    headers = {"content-type": "text/html; charset=utf-8", **kwargs.pop("headers", {})}
    return httpx.Response(kwargs.pop("status_code", 200), headers=headers, text=text, **kwargs)


def robots(text: str = "User-agent: *\nDisallow: /catalogsearch/\n", **kwargs) -> httpx.Response:
    headers = {"content-type": "text/plain", **kwargs.pop("headers", {})}
    return httpx.Response(kwargs.pop("status_code", 200), headers=headers, text=text, **kwargs)
