"""Moving wallpaper files to the trash; nothing here deletes a file outright."""

import logging
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from gi.repository import Gio, GLib

from .database import connect
from .library_repository import LibraryRepository

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RemovalSummary:
    removed: int = 0
    freed: int = 0
    # Changed, missing or refused by the trash; these files were left alone.
    failed: tuple[Path, ...] = ()


def move_to_trash(path: Path) -> None:
    try:
        Gio.File.new_for_path(str(path)).trash(None)
    except GLib.Error as error:
        raise OSError(error.message) from error


def trash_files(
    database_path: Path, files: Iterable[Path], trash: Callable[[Path], None]
) -> RemovalSummary:
    """Move ``files`` to the trash. Blocking; runs in a worker thread.

    Favorites, collections and credits are kept: they apply again if a file
    is restored to the same place.
    """
    removed = freed = 0
    failed: list[Path] = []
    connection = connect(database_path)
    try:
        repository = LibraryRepository(connection)
        for path in files:
            try:
                size = path.stat().st_size
                trash(path)
            except OSError:
                failed.append(path)
                continue
            try:
                repository.forget_file(path)
            except sqlite3.Error:
                # Already in the trash: the next indexing drops its old entry.
                log.warning("Could not drop the library entry of %s", path)
            removed += 1
            freed += size
    finally:
        connection.close()
    return RemovalSummary(removed, freed, tuple(failed))
