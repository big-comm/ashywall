"""Removing identical copies: which one stays and what follows it."""

import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from conftest import make_image

from ashywall.providers.base import RemoteWallpaper
from ashywall.services.database import connect
from ashywall.services.duplicates import DuplicateCopy, find_duplicates, remove_copies
from ashywall.services.library_index import LibraryIndexer
from ashywall.services.library_repository import LibraryQuery, LibraryRepository


@pytest.fixture
def library(tmp_path: Path, layout: dict[str, Path]):
    """A download copied into a personal folder, and a system copy of another."""
    download = make_image(layout["downloads"] / "wallhaven-abc123.png", (300, 200))
    kept = layout["pictures"] / "moon.png"
    shutil.copyfile(download, kept)
    system = make_image(
        layout["data_dir"] / "backgrounds" / "one.png", (320, 200), color=(9, 9, 9)
    )
    shutil.copyfile(system, layout["pictures"] / "one.png")
    database = tmp_path / "library.sqlite3"
    connection = connect(database)
    repository = LibraryRepository(connection)
    repository.ensure_builtin_sources(layout["downloads"])
    repository.add_folder(layout["pictures"])

    def index() -> None:
        LibraryIndexer(
            connection,
            data_dirs=[layout["data_dir"]],
            user_data_home=layout["user_data_home"],
            downloads_dir=layout["downloads"],
        ).run()

    index()
    yield repository, database, download, kept, index
    connection.close()


def trash_into(folder: Path):
    folder.mkdir()
    return lambda path: shutil.move(path, folder / path.name)


def test_personal_copy_stays_and_system_files_are_never_offered(library) -> None:
    repository, _database, download, kept, _index = library
    copies = find_duplicates(repository)
    assert [(c.path, c.kept) for c in copies] == [(download, kept)]
    assert copies[0].file_size == download.stat().st_size


def test_current_wallpaper_is_not_offered(library) -> None:
    repository, _database, download, _kept, _index = library
    assert find_duplicates(repository, {download}) == []


def test_links_to_one_file_are_not_duplicates(library) -> None:
    repository, _database, download, kept, _index = library
    kept.unlink()
    os.link(download, kept)
    assert find_duplicates(repository) == []
    kept.unlink()
    kept.symlink_to(download)
    assert find_duplicates(repository) == []


def test_favorite_collection_credit_and_history_follow_the_kept_copy(
    library, tmp_path: Path
) -> None:
    repository, database, download, kept, index = library
    by_path = {w.path: w for w in repository.list_wallpapers(LibraryQuery())}
    repository.set_favorite(by_path[download], True)
    collection = repository.create_collection("Night")
    repository.set_in_collection(collection.id, by_path[download], True)
    # Already in the collection: the copies must merge, not clash.
    repository.set_in_collection(collection.id, by_path[kept], True)
    repository.record_download(
        RemoteWallpaper(
            origin="wallhaven",
            remote_id="abc123",
            title="Moon",
            width=300,
            height=200,
            file_size=None,
            media_type=None,
            thumbnail_url="https://th.wallhaven.cc/x.jpg",
            preview_url="https://th.wallhaven.cc/x.jpg",
            original_url="https://w.wallhaven.cc/x.png",
            page_url=None,
        ),
        download,
    )
    repository.push_desktop_history(
        "file:///new.png", f'{{"picture-uri": "{download.as_uri()}"}}'
    )

    summary = remove_copies(
        database, find_duplicates(repository), trash_into(tmp_path / "trash")
    )
    index()

    assert (summary.removed, summary.failed) == (1, ())
    assert not download.exists() and (tmp_path / "trash" / download.name).is_file()
    wallpaper = repository.wallpaper_at(kept)
    assert wallpaper is not None and wallpaper.is_favorite
    assert repository.collections_containing(wallpaper) == {collection.id}
    assert repository.list_collections()[0].count == 1
    assert repository.downloaded_paths("wallhaven") == {"abc123": kept}
    assert kept.as_uri() in repository.peek_desktop_history()[1]
    assert find_duplicates(repository) == []


def test_changed_or_refused_files_are_left_alone(library) -> None:
    repository, database, download, kept, _index = library
    copies = find_duplicates(repository)

    def refuse(_path: Path) -> None:
        raise OSError("no trash here")

    assert remove_copies(database, copies, refuse).failed == (download,)
    make_image(kept, (300, 200), color=(1, 2, 3))
    trashed: list[Path] = []
    assert remove_copies(database, copies, trashed.append).failed == (download,)
    missing = DuplicateCopy(download.with_name("gone.png"), kept, 1)
    assert remove_copies(database, [missing], trashed.append).removed == 0
    assert trashed == [] and download.is_file()


def test_a_vanished_kept_copy_stops_the_removal(library) -> None:
    repository, database, download, kept, _index = library
    copies = find_duplicates(repository)
    kept.unlink()
    trashed: list[Path] = []
    assert remove_copies(database, copies, trashed.append).failed == (download,)
    assert trashed == [] and download.is_file()


def test_a_busy_library_does_not_stop_the_batch(library, monkeypatch) -> None:
    repository, database, download, _kept, _index = library

    def locked(*_args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(LibraryRepository, "replace_path", locked)
    trashed: list[Path] = []
    summary = remove_copies(database, find_duplicates(repository), trashed.append)
    assert (summary.removed, summary.failed, trashed) == (1, (), [download])
