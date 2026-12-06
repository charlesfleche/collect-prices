import gzip
from datetime import timedelta
from pathlib import Path

from fakes import START

from collect_prices.http import raw


def test_save_is_gzip_and_unique(tmp_path: Path) -> None:
    first = raw.save(tmp_path, "avril", week="2026-W50", host="avril.ca", moment=START, body=b"a")
    second = raw.save(tmp_path, "avril", week="2026-W50", host="avril.ca", moment=START, body=b"b")
    assert first != second
    assert gzip.decompress(first.read_bytes()) == b"a"
    assert first.parent == tmp_path / "avril" / "2026-W50"


def test_prune_by_age(tmp_path: Path) -> None:
    old = raw.save(tmp_path, "s", week="w", host="h", moment=START, body=b"x")
    new = raw.save(tmp_path, "s", week="w2", host="h", moment=START + timedelta(days=20), body=b"y")
    deleted = raw.prune(tmp_path, START + timedelta(days=31), timedelta(days=30), 10**9)
    assert deleted == [old]
    assert new.exists()
    assert not (tmp_path / "s" / "w").exists()  # empty directories go too


def test_prune_by_total_size(tmp_path: Path) -> None:
    paths = [
        raw.save(tmp_path, "s", week="w", host="h", moment=START + timedelta(hours=i),
                 body=bytes(range(256)) * 40)
        for i in range(5)
    ]  # fmt: skip
    size = paths[0].stat().st_size
    deleted = raw.prune(tmp_path, START + timedelta(days=1), timedelta(days=30), size * 2)
    assert deleted == paths[:3]  # the oldest go first
    assert all(path.exists() for path in paths[3:])


def test_prune_missing_directory(tmp_path: Path) -> None:
    assert raw.prune(tmp_path / "none", START, timedelta(days=30), 1) == []
