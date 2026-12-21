"""Extra copies of the same picture: finding them and moving them to the trash.

Only the user's own files are candidates (personal folders and downloads);
system wallpapers belong to packages. The bytes are compared again right
before a file is moved, and favorites, collections and attribution follow
the copy that stays. Nothing is ever deleted outright.
"""

import logging
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from .database import connect
from .hashing import HashCancelled, content_sha256
from .library_repository import LibraryRepository

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DuplicateCopy:
    """``path`` can go: ``kept`` has the same content and stays."""

    path: Path
    kept: Path
    file_size: int


@dataclass(frozen=True, slots=True)
class RemovalSummary:
    removed: int = 0
    freed: int = 0
    # Changed, missing or refused by the trash; these files were left alone.
    failed: tuple[Path, ...] = ()


def find_duplicates(
    repository: LibraryRepository, in_use: Collection[Path] = ()
) -> list[DuplicateCopy]:
    """Copies that can be removed, leaving one file of each picture.

    A copy in a personal folder is kept over a download: the user put it
    there. Files in ``in_use`` (the current wallpaper) are never offered.
    """
    copies = []
    for group in repository.duplicate_groups():
        kept = group[0][0]
        for path, file_size in group[1:]:
            if path not in in_use and not _same_file(path, kept):
                copies.append(DuplicateCopy(path, kept, file_size))
    return copies


def _same_file(first: Path, second: Path) -> bool:
    """One file seen through two names (links): removing one could lose both."""
    try:
        return first.is_symlink() or second.is_symlink() or first.samefile(second)
    except OSError:
        return True  # Missing: nothing to compare, so nothing to remove.


def remove_copies(
    database_path: Path,
    copies: Iterable[DuplicateCopy],
    trash: Callable[[Path], None],
    cancel: threading.Event | None = None,
) -> RemovalSummary:
    """Move ``copies`` to the trash. Blocking; runs in a worker thread."""
    removed = freed = 0
    failed: list[Path] = []
    hashes: dict[Path, str] = {}
    connection = connect(database_path)
    try:
        repository = LibraryRepository(connection)
        for copy in copies:
            try:
                if not copy.kept.is_file():
                    failed.append(copy.path)  # The copy meant to stay is gone.
                    continue
                if copy.kept not in hashes:
                    hashes[copy.kept] = content_sha256(copy.kept, cancel)
                if (
                    _same_file(copy.path, copy.kept)
                    or content_sha256(copy.path, cancel) != hashes[copy.kept]
                ):
                    failed.append(copy.path)
                    continue
                trash(copy.path)
            except HashCancelled:
                break
            except OSError:
                failed.append(copy.path)
                continue
            try:
                repository.replace_path(copy.path, copy.kept)
            except sqlite3.Error:
                # Already in the trash: the next indexing drops its old entry.
                log.warning("Could not move the library entry of %s", copy.path)
            removed += 1
            freed += copy.file_size
    finally:
        connection.close()
    return RemovalSummary(removed, freed, tuple(failed))
