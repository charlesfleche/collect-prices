"""Raw response bodies, for debugging only (docs/politeness.md section 10.3).

Files are gzip in ``<state>/raw/<source>/<iso-week>/``. Reports and exports never
read them. ``prune`` bounds them by age and by total size.
"""

import gzip
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def save(
    raw_dir: Path, source: str, *, week: str, host: str, moment: datetime, body: bytes
) -> Path:
    directory = raw_dir / _UNSAFE.sub("_", source) / week
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{moment.strftime('%Y%m%dT%H%M%S')}-{_UNSAFE.sub('_', host)}"
    path = directory / f"{stem}.gz"
    counter = 1
    while path.exists():
        path = directory / f"{stem}-{counter}.gz"
        counter += 1
    path.write_bytes(gzip.compress(body))
    # The file time is the response time, so retention follows the (injected) clock.
    os.utime(path, (moment.timestamp(), moment.timestamp()))
    return path


def prune(raw_dir: Path, now: datetime, max_age: timedelta, max_total_bytes: int) -> list[Path]:
    """Delete files older than ``max_age``, then the oldest until the total fits."""
    if not raw_dir.is_dir():
        return []
    files = sorted(
        ((path.stat().st_mtime, path.stat().st_size, path) for path in raw_dir.rglob("*.gz")),
        key=lambda item: item[0],
    )
    oldest_allowed = (now - max_age).timestamp()
    total = sum(size for _, size, _ in files)
    deleted = []
    for mtime, size, path in files:
        if mtime >= oldest_allowed and total <= max_total_bytes:
            break
        path.unlink()
        total -= size
        deleted.append(path)
    for directory in sorted(raw_dir.rglob("*"), reverse=True):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    return deleted
