"""The Ansible role of deploy/: its templates render to valid units and configuration.

deploy/systemd/ holds the units rendered with the role defaults, for a reader
without Ansible. Regenerate them with UPDATE_GOLDEN=1 after a template change.
The rendering follows Ansible's template module: trim_blocks, trailing newline.
"""

import os
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import jinja2
import pytest
import yaml

from collect_prices.config import parse_config

ROOT = Path(__file__).parents[1]
ROLE = ROOT / "deploy" / "ansible" / "collect_prices"
UNITS = ROOT / "deploy" / "systemd"
NAMES = [
    "collect-prices-setup.service",
    "collect-prices-collect.service",
    "collect-prices-collect.timer",
    "collect-prices-export.service",
    "collect-prices-export.timer",
    "collect-prices-run",
]
HOST = {"inventory_hostname": "srv1"}


def role_vars(**extra: Any) -> dict[str, Any]:
    """The defaults, with their Jinja expressions resolved as Ansible does."""
    values = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))
    values = values | HOST | extra
    environment = jinja2.Environment(autoescape=False)  # not HTML
    for key, value in values.items():
        if isinstance(value, str) and "{{" in value and "playbook_dir" not in value:
            values[key] = environment.from_string(value).render(values)
    return values


def render(name: str, **extra: Any) -> str:
    environment = jinja2.Environment(
        loader=jinja2.FileSystemLoader(ROLE / "templates"),
        trim_blocks=True,
        keep_trailing_newline=True,
        undefined=jinja2.StrictUndefined,
        autoescape=False,  # systemd units and TOML, not HTML
    )
    return environment.get_template(f"{name}.j2").render(role_vars(**extra))


@pytest.mark.parametrize("name", NAMES)
def test_rendered_units_are_current(name: str) -> None:
    text = render(name)
    path = UNITS / name
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text, f"{path} changed: see the docstring"


def test_collect_timer_follows_politeness() -> None:
    """docs/politeness.md 6.1: the timer of the deployment."""
    politeness = (ROOT / "docs" / "politeness.md").read_text(encoding="utf-8")
    expected = re.search(r"### 6.1.*?```ini\n(.*?)```", politeness, re.S)
    assert expected is not None
    wanted = {
        line for line in expected[1].splitlines() if "=" in line and "Description" not in line
    }
    timer = set(render("collect-prices-collect.timer").splitlines())
    assert wanted <= timer
    service = render("collect-prices-collect.service")
    assert "Type=oneshot" in service and "TimeoutStartSec=3h" in service
    # docs/politeness.md 14.6
    for line in ("CPUQuota=100%", "TasksMax=1024", "Nice=10", "IOSchedulingClass=idle",
                 "KillMode=control-group", "MemoryMax=2560M"):  # fmt: skip
        assert line in service.splitlines()
    pi = render("collect-prices-collect.service", inventory_hostname="pi1")
    assert "MemoryHigh=1228M" in pi and "MemoryMax=1536M" in pi


def test_configuration_matches_the_timer(tmp_path: Path) -> None:
    sources = {
        "statcan": {"enabled": True, "banner": "Statistique Canada"},
        "avril": {"enabled": True, "banner": "Avril", "store_name": 'Avril "Griffintown"'},
        "adonis_verdun": {"enabled": True, "adapter": "manual", "banner": "Adonis"},
    }
    text = render("config.toml", collect_prices_sources=sources)
    config = parse_config(tomllib.loads(text), base_dir=tmp_path, environ={})
    assert config.network.keep_raw is False
    assert all(config.sources[key].enabled for key in sources)
    assert config.sources["avril"].store_name == 'Avril "Griffintown"'
    timer = render("collect-prices-collect.timer")
    starts = re.findall(r"OnCalendar=\*-\*-\* (\d\d:\d\d):00", timer)
    assert list(config.timer_starts) == starts
    assert config.gsheet.spreadsheet_id is None
    assert config.metrics_textfile is not None
    assert config.metrics_textfile.parent == Path("/var/lib/collect-prices/metrics")


def test_development_sends_no_request(tmp_path: Path) -> None:
    """Molecule: only the manual sources stay enabled, and no Google export."""
    sources = {
        "statcan": {"enabled": True},
        "avril": {"enabled": True},
        "adonis_verdun": {"enabled": True, "adapter": "manual"},
    }
    text = render(
        "config.toml",
        collect_prices_sources=sources,
        collect_prices_gsheet_spreadsheet_id="1AbC_d-" + "x" * 30,
        deployment_is_dev=True,
    )
    config = parse_config(tomllib.loads(text), base_dir=tmp_path, environ={})
    enabled = sorted(key for key, source in config.sources.items() if source.enabled)
    assert enabled == ["adonis_verdun"]
    export = render(
        "collect-prices-export.service",
        collect_prices_gsheet_spreadsheet_id="1AbC_d-" + "x" * 30,
        deployment_is_dev=True,
    )
    assert "gsheet" not in export
    production = render(
        "collect-prices-export.service", collect_prices_gsheet_spreadsheet_id="1AbC_d-" + "x" * 30
    )
    assert (
        "export gsheet" in production and "LoadCredential=google-service-account.json" in production
    )


def test_room_for_a_browser() -> None:
    """Milestone 7: a later browser backend gets more time, memory and system calls."""
    plain = render("collect-prices-collect.service")
    assert "RestrictNamespaces=true" in plain and "RestrictNamespaces=false" not in plain
    browser = render("collect-prices-collect.service", collect_prices_browser_enabled=True)
    assert not [line for line in browser.splitlines() if "--no-sandbox" in line.split("#")[0]]
    assert browser.index("RestrictNamespaces=false") > browser.index("RestrictNamespaces=true")


@pytest.mark.parametrize("path", sorted(ROLE.glob("*/*.yml")), ids=lambda p: p.parent.name)
def test_role_files_are_yaml(path: Path) -> None:
    assert yaml.safe_load(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------ collect-prices-publish

PUBLISH = ROLE / "files" / "collect-prices-publish"


def _publish(tmp_path: Path, *args: str) -> None:
    """Run the script as this user: a fake chown stands for the root one."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "chown").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "chown").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    subprocess.run(["sh", str(PUBLISH), *args], check=True, env=env)


def test_publish_never_follows_a_link(tmp_path: Path) -> None:
    """Review m7 B2: a link in the state directory never reaches the files of root."""
    victim = tmp_path / "victim"
    victim.write_text("secret")
    victim.chmod(0o600)
    state, textfile, www = tmp_path / "state", tmp_path / "textfile", tmp_path / "www"
    (state / "metrics").mkdir(parents=True)
    (state / "report").mkdir()
    textfile.mkdir()
    (state / "metrics" / "collect_prices.prom").write_text("x 1\n")
    (state / "metrics" / "evil.prom").symlink_to(victim)
    (state / "report" / "index.html").write_text("<p>")
    (state / "report" / "evil.html").symlink_to(victim)

    _publish(tmp_path, "metrics", str(state), str(textfile))
    _publish(tmp_path, "report", str(state), str(www))

    assert victim.stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in textfile.iterdir()) == ["collect_prices.prom"]
    assert (textfile / "collect_prices.prom").stat().st_mode & 0o777 == 0o644
    assert sorted(p.name for p in www.iterdir()) == ["index.html"]
    assert (www / "index.html").stat().st_mode & 0o777 == 0o644
    assert not list((state / "metrics").iterdir())


def test_export_backs_up_and_browser_has_a_home() -> None:
    """Review m7 S2 and Q2."""
    export = render("collect-prices-export.service").splitlines()
    backup = next(i for i, line in enumerate(export) if line.endswith("collect-prices backup"))
    report = next(i for i, line in enumerate(export) if " report %S" in line)
    assert backup < report
    collect = render("collect-prices-collect.service")
    assert "Environment=HOME=%S/collect-prices" in collect.splitlines()
