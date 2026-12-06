"""docs/politeness.md section 12: only the http package reaches the network or sleeps."""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "collect_prices"
HTTP_PACKAGE = PACKAGE / "http"
FORBIDDEN_MODULES = {
    "httpx", "requests", "urllib.request", "urllib3", "socket", "http.client", "aiohttp",
    "playwright", "selenium", "curl_cffi", "tls_client", "pycurl",
}  # fmt: skip
FORBIDDEN_CALLS = {"time.sleep", "time.time", "time.monotonic", "datetime.now", "datetime.utcnow"}
# Modules outside http that may read the clock for bookkeeping, never for network decisions.
CLOCK_ALLOWED = {PACKAGE / "db.py"}


def _python_files() -> list[Path]:
    return [path for path in PACKAGE.rglob("*.py") if HTTP_PACKAGE not in path.parents]


def _imports(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _calls(tree: ast.AST) -> set[str]:
    calls = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            value = node.func.value
            if isinstance(value, ast.Name):
                calls.add(f"{value.id}.{node.func.attr}")
    return calls


@pytest.mark.parametrize("path", _python_files(), ids=lambda p: str(p.relative_to(PACKAGE)))
def test_no_network_outside_http(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = _imports(tree)
    bad = {name for name in imported for module in FORBIDDEN_MODULES
           if name == module or name.startswith(module + ".")}  # fmt: skip
    assert not bad, f"{path.name} imports {bad}: only collect_prices.http may"
    if path not in CLOCK_ALLOWED:
        assert not _calls(tree) & FORBIDDEN_CALLS, f"{path.name} reads the clock or sleeps"


def test_the_check_sees_the_http_package() -> None:
    tree = ast.parse((HTTP_PACKAGE / "client.py").read_text(encoding="utf-8"))
    assert "httpx" in _imports(tree)
