"""Removing downloaded wallpapers and what the library remembers of them."""

import json
import shutil
from pathlib import Path

import pytest
from conftest import make_image

from ashywall.providers.base import RemoteWallpaper
from ashywall.services.database import connect
from ashywall.services.duplicates import find_duplicates, remove_copies
from ashywall.services.library_index import LibraryIndexer
from ashywall.services.library_repository import (
    LibraryQuery,
    LibraryRepository,
    Section,
)
from ashywall.services.trash import trash_files


def remote(remote_id: str) -> RemoteWallpaper:
    return RemoteWallpaper(
        origin="wallhaven",
        remote_id=remote_id,
        title=remote_id,
        width=300,
        height=200,
        file_size=None,
        media_type=None,
        thumbnail_url="https://example.org/t.jpg",
        preview_url="https://example.org/p.jpg",
        original_url="https://example.org/i.png",
        page_url="https://example.org/page",
    )


@pytest.fixture
def library(tmp_path: Path, layout: dict[str, Path]):
    """One file in downloads, one download kept in a folder, one plain picture."""
    plain = make_image(layout["downloads"] / "a.png", (300, 200))
    moved = make_image(layout["downloads"] / "b.png", (300, 200), color=(1, 2, 3))
    kept = layout["pictures"] / "b-kept.png"
    shutil.copyfile(moved, kept)
    make_image(layout["pictures"] / "mine.png", (300, 200), color=(7, 7, 7))
    database = tmp_path / "library.sqlite3"
    connection = connect(database)
    repository = LibraryRepository(connection)
    repository.ensure_builtin_sources(layout["downloads"])
    repository.add_folder(layout["pictures"])
    repository.record_download(remote("a"), plain)
    repository.record_download(remote("b"), moved)

    def index() -> None:
        LibraryIndexer(
            connection,
            data_dirs=[layout["data_dir"]],
            user_data_home=layout["user_data_home"],
            downloads_dir=layout["downloads"],
        ).run()

    index()
    trash = tmp_path / "trash"
    trash.mkdir()

    def move(path: Path) -> None:
        shutil.move(path, trash / path.name)

    remove_copies(database, find_duplicates(repository), move)
    index()
    yield repository, database, plain, kept, trash, move, index
    connection.close()


def downloads(repository: LibraryRepository) -> set[Path]:
    query = LibraryQuery(section=Section.DOWNLOADS)
    return {w.path for w in repository.list_wallpapers(query)}


def test_a_download_kept_in_a_folder_is_still_a_download(library) -> None:
    repository, _database, plain, kept, *_rest = library
    assert downloads(repository) == {plain, kept}
    counts = repository.count_by_section()
    assert counts[Section.DOWNLOADS] == 2
    assert counts[Section.FOLDERS] == 2
    assert counts[Section.ALL] == 3


def test_a_folder_that_contains_the_downloads_is_counted_once(
    library, layout: dict[str, Path]
) -> None:
    repository, _database, plain, kept, _trash, _move, index = library
    repository.add_folder(layout["downloads"])
    index()
    assert downloads(repository) == {plain, kept}
    assert repository.count_by_section()[Section.DOWNLOADS] == 2


def test_trashed_download_leaves_and_returns_when_restored(library) -> None:
    repository, database, plain, kept, trash, move, index = library
    wallpaper = next(
        w
        for w in repository.list_wallpapers(LibraryQuery(section=Section.DOWNLOADS))
        if w.path == kept
    )
    repository.set_favorite(wallpaper, True)
    size = kept.stat().st_size
    assert repository.total_size([wallpaper.id]) == size
    assert repository.total_size([]) == 0

    summary = trash_files(database, [kept], move)
    assert (summary.removed, summary.freed, summary.failed) == (1, size, ())
    assert (trash / kept.name).is_file()
    assert downloads(repository) == {plain}
    assert repository.count_by_section()[Section.FAVORITES] == 0
    assert kept not in repository.downloaded_paths("wallhaven").values()

    shutil.move(trash / kept.name, kept)
    index()
    assert downloads(repository) == {plain, kept}
    assert repository.count_by_section()[Section.FAVORITES] == 1


def test_refused_file_stays_in_the_library(library) -> None:
    repository, database, plain, kept, *_rest = library

    def refuse(_path: Path) -> None:
        raise OSError("no trash here")

    summary = trash_files(database, [plain], refuse)
    assert (summary.removed, summary.failed) == (0, (plain,))
    assert plain.is_file()
    assert downloads(repository) == {plain, kept}


def test_history_does_not_bring_back_a_trashed_file(library) -> None:
    repository, database, plain, kept, _trash, move, _index = library
    for path in (kept, plain):
        state = json.dumps({"picture-uri": path.as_uri()})
        repository._conn.execute(
            "INSERT INTO desktop_history (applied_at, applied_uri, previous_state) "
            "VALUES (0, 'file:///x', ?)",
            (state,),
        )
    repository._conn.commit()
    trash_files(database, [plain], move)
    entry = repository.peek_desktop_history()
    assert entry is not None and kept.as_uri() in entry[1]
