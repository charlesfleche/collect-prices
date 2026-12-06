"""docs/politeness.md section 12: only the http package reaches the network or sleeps.

Two checks enforce the rule: ruff's banned-api rule (TID251, in pyproject.toml), which
runs in the pre-commit hook, and this AST test, which also bans whole modules and
checks itself against known ways around it (review of milestone 2, S4).
"""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "collect_prices"
HTTP_PACKAGE = PACKAGE / "http"
# Importing any of these outside http is an error, whatever is used from them.
FORBIDDEN_MODULES = {
    "httpx", "requests", "urllib.request", "urllib3", "socket", "ssl", "http.client",
    "aiohttp", "playwright", "selenium", "curl_cffi", "tls_client", "pycurl", "time",
    "asyncio", "threading", "subprocess", "multiprocessing", "concurrent",
}  # fmt: skip
# Fully qualified functions that read the clock, sleep or load a module by name.
FORBIDDEN_CALLS = {
    "datetime.datetime.now", "datetime.datetime.utcnow", "datetime.datetime.today",
    "datetime.date.today", "importlib.import_module", "os.system", "os.popen", "__import__",
}  # fmt: skip
CLOCK_CALLS = {"datetime.datetime.now", "datetime.datetime.utcnow", "datetime.datetime.today"}
# Modules outside http that may read the clock for bookkeeping, never for network decisions.
CLOCK_ALLOWED = {PACKAGE / "db.py"}


def _python_files() -> list[Path]:
    return [path for path in PACKAGE.rglob("*.py") if HTTP_PACKAGE not in path.parents]


def _is_forbidden_module(name: str) -> bool:
    return any(name == module or name.startswith(module + ".") for module in FORBIDDEN_MODULES)


def _qualified(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """``t.sleep`` with ``import time as t`` gives ``time.sleep``."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(aliases.get(node.id, node.id))
    return ".".join(reversed(parts))


def violations(source: str, *, clock_allowed: bool = False) -> set[str]:
    """The forbidden imports and calls of a module, with aliases resolved."""
    tree = ast.parse(source)
    aliases: dict[str, str] = {}
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[(alias.asname or alias.name).split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
                if _is_forbidden_module(alias.name):
                    found.add(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                aliases[alias.asname or alias.name] = full
                if _is_forbidden_module(node.module) or _is_forbidden_module(full):
                    found.add(f"from {node.module} import {alias.name}")
    allowed = CLOCK_CALLS if clock_allowed else set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _qualified(node.func, aliases)
            if name in FORBIDDEN_CALLS - allowed:
                found.add(f"call {name}")
    return found


@pytest.mark.parametrize("path", _python_files(), ids=lambda p: str(p.relative_to(PACKAGE)))
def test_no_network_outside_http(path: Path) -> None:
    found = violations(path.read_text(encoding="utf-8"), clock_allowed=path in CLOCK_ALLOWED)
    assert not found, f"{path.name}: {found}: only collect_prices.http may"


def test_the_check_sees_the_http_package() -> None:
    found = violations((HTTP_PACKAGE / "client.py").read_text(encoding="utf-8"))
    assert "import httpx" in found


@pytest.mark.parametrize(
    "sample",
    [
        "from time import sleep\nsleep(5)",
        "import time as t\nt.sleep(5)",
        "import datetime\ndatetime.datetime.now()",
        "from datetime import datetime as dt\ndt.now()",
        "from datetime import date\ndate.today()",
        "import asyncio\nasyncio.sleep(1)",
        "import threading\nthreading.Event().wait(5)",
        "import subprocess\nsubprocess.run(['curl', 'https://avril.ca/'])",
        "import ssl",
        "import importlib\nimportlib.import_module('httpx')",
        "from importlib import import_module as load\nload('httpx')",
        "__import__('httpx')",
        "import os\nos.system('wget https://avril.ca/')",
        "import urllib.request",
        "from http import client",
        "from concurrent.futures import ThreadPoolExecutor",
    ],
)
def test_the_check_catches_known_ways_around_it(sample: str) -> None:
    assert violations(sample)


@pytest.mark.parametrize(
    "sample",
    [
        "from datetime import UTC, datetime, time, timedelta\ndatetime(2026, 1, 1, tzinfo=UTC)",
        "from urllib.parse import urlsplit\nurlsplit('https://avril.ca/')",
        "import signal",
        "from datetime import datetime\ndatetime.strptime('2026', '%Y')",
    ],
)
def test_the_check_allows_harmless_code(sample: str) -> None:
    assert not violations(sample)


def test_db_may_read_the_clock() -> None:
    sample = "from datetime import UTC, datetime\ndatetime.now(UTC)"
    assert violations(sample)
    assert not violations(sample, clock_allowed=True)
