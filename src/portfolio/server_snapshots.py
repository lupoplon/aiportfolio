"""Select configured synthetic snapshots by date, with no client-supplied paths."""

from pathlib import Path

from .preparation import REQUIRED_SOURCES, SOURCES
from .synthetic import DATES


def snapshot_files(root: Path | None, as_of: str) -> dict[str, Path] | None:
    if root is None or as_of not in DATES:
        return None
    folder = root / as_of
    if folder.is_symlink():
        return None
    files = {}
    for kind in SOURCES:
        path = folder / f"{kind}.csv"
        if path.is_symlink():
            return None
        if path.is_file():
            files[kind] = path
    return files if all(kind in files for kind in REQUIRED_SOURCES) else None


def available(root: Path | None) -> list[str]:
    return [as_of for as_of in DATES if snapshot_files(root, as_of) is not None]
