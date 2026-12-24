"""Queries and small writes on the catalog used by the interface."""

import json
import os
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from ..models.resolution import SQUARE_TOLERANCE, Orientation, ResolutionTier
from ..models.wallpaper import (
    LOCAL_ORIGIN,
    Collection,
    Source,
    SourceKind,
    Wallpaper,
)
from ..providers.base import ProviderError, RemoteWallpaper
from .database import transaction

SYSTEM_SOURCE_PATH = ""


class Section(StrEnum):
    ALL = "all"
    SYSTEM = "system"
    FOLDERS = "folders"
    DOWNLOADS = "downloads"
    FAVORITES = "favorites"
    COLLECTION = "collection"


class SortOrder(StrEnum):
    TITLE = "title"
    NEWEST = "newest"
    LARGEST = "largest"


class CollectionError(Exception):
    """A collection name is empty, too long or already used."""


class FolderProblem(StrEnum):
    NOT_A_FOLDER = "not-a-folder"
    ALREADY_COVERED = "already-covered"
    CONTAINS_EXISTING = "contains-existing"


class FolderError(Exception):
    """A folder cannot be added to the library."""

    def __init__(
        self, problem: FolderProblem, folder: Path, other: Path | None = None
    ) -> None:
        super().__init__(
            f"{problem.value}: {folder}" + (f" ({other})" if other else "")
        )
        self.problem = problem
        self.folder = folder
        self.other = other


@dataclass(frozen=True, slots=True)
class DownloadRecord:
    """Where a downloaded file came from, kept for attribution."""

    origin: str
    remote_id: str
    path: Path
    page_url: str | None
    source_url: str | None
    uploader: str | None
    license: str | None
    author: str | None = None
    license_url: str | None = None
    title: str | None = None


@dataclass(frozen=True, slots=True)
class LibraryQuery:
    section: Section = Section.ALL
    text: str = ""
    orientation: Orientation | None = None
    min_tier: ResolutionTier | None = None
    sort: SortOrder = SortOrder.TITLE
    collection_id: int | None = None
    # Automatic change can leave out portrait pictures, whatever the orientation filter.
    skip_portrait: bool = False

    @property
    def has_filters(self) -> bool:
        return (
            bool(self.text.strip())
            or self.orientation is not None
            or self.min_tier is not None
        )


_SECTION_KINDS: dict[Section, tuple[str, ...]] = {
    Section.ALL: ("system", "folder", "downloads"),
    Section.SYSTEM: ("system",),
    Section.FOLDERS: ("folder",),
    Section.DOWNLOADS: ("folder", "downloads"),
    Section.FAVORITES: ("system", "folder", "downloads"),
    Section.COLLECTION: ("system", "folder", "downloads"),
}

COLLECTION_NAME_LIMIT = 80
# Below SQLite's limit on bound parameters.
_ID_BATCH = 500

# A download stays one when its file is in a personal folder: Remove Duplicates
# keeps that copy, and the record of the download follows it. Compared by path
# because a file listed by two sources is shown from either row.
_DOWNLOADED_SQL = (
    "(s.kind = 'downloads' OR w.path IN (SELECT path FROM downloads) OR EXISTS ("
    "SELECT 1 FROM wallpapers w3 JOIN sources s3 ON s3.id = w3.source_id "
    "WHERE w3.path = w.path AND s3.kind = 'downloads'))"
)

_ORIENTATION_SQL: dict[Orientation, str] = {
    Orientation.LANDSCAPE: f"w.width > w.height * {SQUARE_TOLERANCE}",
    Orientation.PORTRAIT: f"w.height > w.width * {SQUARE_TOLERANCE}",
    Orientation.SQUARE: (
        f"w.width <= w.height * {SQUARE_TOLERANCE} AND w.height <= w.width * {SQUARE_TOLERANCE}"
    ),
}

# Downloads show the title their source gave them rather than the file name.
_TITLE_SQL = (
    "COALESCE((SELECT d.title FROM downloads d WHERE d.path = w.path "
    "AND d.title IS NOT NULL ORDER BY d.downloaded_at DESC LIMIT 1), w.title)"
)

_ORDER_SQL: dict[SortOrder, str] = {
    SortOrder.TITLE: f"{_TITLE_SQL} COLLATE NOCASE, w.path",
    SortOrder.NEWEST: "w.mtime_ns DESC, w.path",
    SortOrder.LARGEST: "w.width * w.height DESC, w.path",
}

_WALLPAPER_COLUMNS = f"""
    w.id, w.source_id, s.kind AS source_kind, s.label AS source_label, w.path,
    {_TITLE_SQL} AS title,
    w.width, w.height, w.file_size, w.mtime_ns, w.image_format, w.dark_path,
    w.picture_options, (f.item_key IS NOT NULL) AS is_favorite
"""

# CROSS JOIN keeps SQLite scanning wallpapers once and looking sources up by
# key; letting it start from sources visits wallpapers in random order.
_WALLPAPER_JOINS = f"""
    FROM wallpapers w
    CROSS JOIN sources s ON s.id = w.source_id
    LEFT JOIN favorites f ON f.origin = '{LOCAL_ORIGIN}' AND f.item_key = w.path
"""


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _where_clause(query: LibraryQuery) -> tuple[str, list[object]]:
    kinds = _SECTION_KINDS[query.section]
    placeholders = ", ".join("?" for _ in kinds)
    clauses = [
        # Unary plus: almost every row is 'ok', so reading them through the
        # status index would only add random lookups to a full scan.
        "+w.status = 'ok'",
        f"s.kind IN ({placeholders})",
    ]
    params: list[object] = list(kinds)
    # Cheap filters come first so the costlier checks below see fewer rows.
    if query.orientation is not None:
        clauses.append(_ORIENTATION_SQL[query.orientation])
    if query.min_tier is not None:
        clauses.append("MAX(w.width, w.height) >= ? AND MIN(w.width, w.height) >= ?")
        params += [query.min_tier.long_side, query.min_tier.short_side]
    if query.skip_portrait:
        clauses.append(f"NOT ({_ORIENTATION_SQL[Orientation.PORTRAIT]})")
    if query.section is Section.DOWNLOADS:
        clauses.append(_DOWNLOADED_SQL)
    if query.section is Section.FAVORITES:
        clauses.append("f.item_key IS NOT NULL")
    if query.section is Section.COLLECTION:
        clauses.append(
            "w.path IN (SELECT item_key FROM collection_items "
            f"WHERE collection_id = ? AND origin = '{LOCAL_ORIGIN}')"
        )
        params.append(query.collection_id if query.collection_id is not None else -1)
    if text := query.text.strip():
        # The path is checked first: it is a plain column, the title a subquery.
        clauses.append(
            f"(w.path LIKE ? ESCAPE '\\' OR {_TITLE_SQL} LIKE ? ESCAPE '\\')"
        )
        pattern = f"%{_escape_like(text)}%"
        params += [pattern, pattern]
    # The same file can belong to several sources (e.g. a personal folder
    # that overlaps a system folder); show it once, from its first row.
    clauses.append(
        f"""NOT EXISTS (
            SELECT 1 FROM wallpapers w2 CROSS JOIN sources s2 ON s2.id = w2.source_id
            WHERE w2.path = w.path AND w2.id < w.id AND w2.status = 'ok'
              AND s2.kind IN ({placeholders}))"""
    )
    params += kinds
    return " AND ".join(clauses), params


def _wallpaper_from_row(row: sqlite3.Row) -> Wallpaper:
    return Wallpaper(
        id=row["id"],
        source_id=row["source_id"],
        source_kind=SourceKind(row["source_kind"]),
        source_label=row["source_label"],
        path=Path(row["path"]),
        title=row["title"],
        width=row["width"],
        height=row["height"],
        file_size=row["file_size"],
        mtime_ns=row["mtime_ns"],
        image_format=row["image_format"],
        dark_path=Path(row["dark_path"]) if row["dark_path"] else None,
        picture_options=row["picture_options"],
        is_favorite=bool(row["is_favorite"]),
    )


def _source_from_row(row: sqlite3.Row) -> Source:
    return Source(
        id=row["id"],
        kind=SourceKind(row["kind"]),
        path=Path(row["path"]) if row["path"] else None,
        label=row["label"],
    )


class LibraryRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # Sources -------------------------------------------------------------

    def ensure_builtin_sources(self, downloads_dir: Path) -> None:
        now = int(time.time())
        with transaction(self._conn):
            self._conn.execute(
                "INSERT OR IGNORE INTO sources (kind, path, label, added_at) VALUES ('system', ?, 'System', ?)",
                (SYSTEM_SOURCE_PATH, now),
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO sources (kind, path, label, added_at) VALUES ('downloads', ?, 'Downloads', ?)",
                (str(downloads_dir), now),
            )

    def list_sources(self, kind: SourceKind | None = None) -> list[Source]:
        sql = "SELECT id, kind, path, label FROM sources"
        params: tuple[str, ...] = ()
        if kind is not None:
            sql += " WHERE kind = ?"
            params = (kind.value,)
        rows = self._conn.execute(sql + " ORDER BY label COLLATE NOCASE, path", params)
        return [_source_from_row(row) for row in rows]

    def add_folder(self, folder: Path) -> Source:
        folder = Path(os.path.normpath(os.path.abspath(folder)))
        if not folder.is_absolute() or not folder.is_dir():
            raise FolderError(FolderProblem.NOT_A_FOLDER, folder)
        for existing in self.list_sources(SourceKind.FOLDER):
            assert existing.path is not None
            if folder == existing.path or folder.is_relative_to(existing.path):
                raise FolderError(FolderProblem.ALREADY_COVERED, folder, existing.path)
            if existing.path.is_relative_to(folder):
                raise FolderError(
                    FolderProblem.CONTAINS_EXISTING, folder, existing.path
                )
        with transaction(self._conn):
            cursor = self._conn.execute(
                "INSERT INTO sources (kind, path, label, added_at) VALUES ('folder', ?, ?, ?)",
                (str(folder), folder.name or str(folder), int(time.time())),
            )
        return Source(
            id=cursor.lastrowid or 0,
            kind=SourceKind.FOLDER,
            path=folder,
            label=folder.name,
        )

    def remove_folder(self, source_id: int) -> None:
        """Forget a personal folder. Files on disk are never touched."""
        with transaction(self._conn):
            self._conn.execute(
                "DELETE FROM sources WHERE id = ? AND kind = 'folder'", (source_id,)
            )

    # Wallpapers ----------------------------------------------------------

    def list_wallpapers(self, query: LibraryQuery) -> list[Wallpaper]:
        where, params = _where_clause(query)
        sql = f"SELECT {_WALLPAPER_COLUMNS} {_WALLPAPER_JOINS} WHERE {where} ORDER BY {_ORDER_SQL[query.sort]}"
        return [_wallpaper_from_row(row) for row in self._conn.execute(sql, params)]

    def wallpaper_ids(self, query: LibraryQuery) -> list[int]:
        """The matching ids in display order; the gallery loads rows as they scroll into view."""
        where, params = _where_clause(query)
        cursor = self._conn.cursor()
        # Plain tuples: much cheaper than Row objects for large libraries.
        cursor.row_factory = None
        cursor.execute(
            f"SELECT w.id {_WALLPAPER_JOINS} WHERE {where} ORDER BY {_ORDER_SQL[query.sort]}",
            params,
        )
        return [row[0] for row in cursor]

    def wallpapers_by_ids(self, ids: list[int]) -> dict[int, Wallpaper]:
        """Rows for ``ids`` that still exist, keyed by id."""
        found: dict[int, Wallpaper] = {}
        for start in range(0, len(ids), _ID_BATCH):
            batch = ids[start : start + _ID_BATCH]
            placeholders = ", ".join("?" for _ in batch)
            rows = self._conn.execute(
                f"SELECT {_WALLPAPER_COLUMNS} {_WALLPAPER_JOINS} WHERE w.id IN ({placeholders})",
                batch,
            )
            found.update((row["id"], _wallpaper_from_row(row)) for row in rows)
        return found

    def wallpaper_paths(self, query: LibraryQuery, ordered: bool = True) -> list[Path]:
        """Paths of the matching wallpapers, in display order unless ``ordered`` is False."""
        where, params = _where_clause(query)
        order = f" ORDER BY {_ORDER_SQL[query.sort]}" if ordered else ""
        cursor = self._conn.cursor()
        cursor.row_factory = None
        cursor.execute(f"SELECT w.path {_WALLPAPER_JOINS} WHERE {where}{order}", params)
        return [Path(path) for (path,) in cursor]

    def count_by_section(self) -> dict[Section, int]:
        # Kept to a few passes over indexes: this runs after every library change.
        counts = dict.fromkeys((s for s in Section if s is not Section.COLLECTION), 0)
        counts[Section.ALL] = self._conn.execute(
            "SELECT COUNT(DISTINCT path) FROM wallpapers WHERE status = 'ok'"
        ).fetchone()[0]
        # A path is unique within the system source, and personal folders never
        # overlap (add_folder refuses it), so rows count per kind.
        kinds = {
            SourceKind.SYSTEM.value: Section.SYSTEM,
            SourceKind.FOLDER.value: Section.FOLDERS,
        }
        for kind, count in self._conn.execute(
            "SELECT s.kind, COUNT(*) FROM wallpapers w CROSS JOIN sources s "
            "ON s.id = w.source_id WHERE +w.status = 'ok' GROUP BY s.kind"
        ):
            if kind in kinds:
                counts[kinds[kind]] = count
        counts[Section.DOWNLOADS] = self._conn.execute(
            "SELECT COUNT(DISTINCT w.path) FROM wallpapers w "
            "CROSS JOIN sources s ON s.id = w.source_id WHERE +w.status = 'ok' "
            f"AND s.kind IN ('folder', 'downloads') AND {_DOWNLOADED_SQL}"
        ).fetchone()[0]
        counts[Section.FAVORITES] = self._conn.execute(
            "SELECT (SELECT COUNT(DISTINCT w.path) FROM wallpapers w JOIN favorites f "
            "ON f.origin = ? AND f.item_key = w.path WHERE w.status = 'ok') "
            "+ (SELECT COUNT(*) FROM favorites WHERE origin != ? AND metadata IS NOT NULL)",
            (LOCAL_ORIGIN, LOCAL_ORIGIN),
        ).fetchone()[0]
        return counts

    def count_invalid(self) -> int:
        return self._conn.execute(
            "SELECT COUNT(DISTINCT path) FROM wallpapers WHERE status = 'invalid'"
        ).fetchone()[0]

    def get_wallpaper(self, wallpaper_id: int) -> Wallpaper | None:
        row = self._conn.execute(
            f"SELECT {_WALLPAPER_COLUMNS} {_WALLPAPER_JOINS} WHERE w.id = ?",
            (wallpaper_id,),
        ).fetchone()
        return _wallpaper_from_row(row) if row else None

    def wallpaper_at(self, path: Path) -> Wallpaper | None:
        row = self._conn.execute(
            f"SELECT {_WALLPAPER_COLUMNS} {_WALLPAPER_JOINS} "
            "WHERE w.path = ? AND w.status = 'ok' ORDER BY w.id LIMIT 1",
            (str(path),),
        ).fetchone()
        return _wallpaper_from_row(row) if row else None

    def duplicates_of(self, wallpaper: Wallpaper) -> list[Path]:
        """Other paths with byte-identical content (SHA-256 confirmed)."""
        rows = self._conn.execute(
            """
            SELECT DISTINCT other.path FROM wallpapers me
            JOIN wallpapers other ON other.content_hash = me.content_hash
            WHERE me.id = ? AND me.content_hash IS NOT NULL
              AND other.path != me.path AND other.status = 'ok'
            ORDER BY other.path
            """,
            (wallpaper.id,),
        )
        return [Path(row["path"]) for row in rows]

    def duplicate_groups(self) -> list[list[tuple[Path, int]]]:
        """Personal files with the same content, the copy to keep first.

        Personal folders come before downloads, then the older file.
        """
        rows = self._conn.execute(
            """
            SELECT w.path, w.file_size, w.content_hash FROM wallpapers w
            JOIN sources s ON s.id = w.source_id
            WHERE w.content_hash IS NOT NULL AND w.status = 'ok'
              AND s.kind IN ('folder', 'downloads')
            ORDER BY w.content_hash, s.kind = 'downloads', w.mtime_ns, w.path
            """
        )
        groups: dict[str, dict[Path, int]] = {}
        for row in rows:
            group = groups.setdefault(row["content_hash"], {})
            group.setdefault(Path(row["path"]), row["file_size"])
        return [list(group.items()) for group in groups.values() if len(group) > 1]

    def replace_path(self, old: Path, new: Path) -> None:
        """Point what is known about ``old`` at ``new``, a copy that stays."""
        before, after = str(old), str(new)
        with transaction(self._conn):
            for table in ("favorites", "collection_items"):
                self._conn.execute(
                    f"UPDATE OR IGNORE {table} SET item_key = ? "
                    "WHERE origin = ? AND item_key = ?",
                    (after, LOCAL_ORIGIN, before),
                )
                self._conn.execute(
                    f"DELETE FROM {table} WHERE origin = ? AND item_key = ?",
                    (LOCAL_ORIGIN, before),
                )
            self._conn.execute(
                "UPDATE downloads SET path = ? WHERE path = ?", (after, before)
            )
            self._conn.execute("DELETE FROM wallpapers WHERE path = ?", (before,))
            # "Restore Previous Wallpaper" must not bring back a missing file.
            self._conn.execute(
                "UPDATE desktop_history "
                "SET previous_state = REPLACE(previous_state, ?, ?)",
                (json.dumps(old.as_uri()), json.dumps(new.as_uri())),
            )

    def forget_file(self, path: Path) -> None:
        """Drop a file that is gone; what the user said about it is kept."""
        with transaction(self._conn):
            self._conn.execute("DELETE FROM wallpapers WHERE path = ?", (str(path),))
            # "Restore Previous Wallpaper" must not bring back a missing file.
            self._conn.execute(
                "DELETE FROM desktop_history WHERE instr(previous_state, ?) > 0",
                (json.dumps(path.as_uri()),),
            )

    def total_size(self, ids: Iterable[int]) -> int:
        """Bytes taken by the files of the wallpapers ``ids``."""
        wanted, total = list(ids), 0
        for start in range(0, len(wanted), _ID_BATCH):
            batch = wanted[start : start + _ID_BATCH]
            placeholders = ", ".join("?" for _ in batch)
            total += self._conn.execute(
                "SELECT COALESCE(SUM(file_size), 0) FROM wallpapers "
                f"WHERE id IN ({placeholders})",
                batch,
            ).fetchone()[0]
        return total

    def mark_invalid(self, wallpaper_id: int, error: str) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE wallpapers SET status = 'invalid', error = ? WHERE id = ?",
                (error[:500], wallpaper_id),
            )

    # Favorites -----------------------------------------------------------

    def set_favorite(self, wallpaper: Wallpaper, favorite: bool) -> None:
        origin, key = wallpaper.favorite_key
        with transaction(self._conn):
            if favorite:
                self._conn.execute(
                    "INSERT OR IGNORE INTO favorites (origin, item_key, title, added_at) VALUES (?, ?, ?, ?)",
                    (origin, key, wallpaper.title, int(time.time())),
                )
            else:
                self._conn.execute(
                    "DELETE FROM favorites WHERE origin = ? AND item_key = ?",
                    (origin, key),
                )

    def set_remote_favorite(self, item: RemoteWallpaper, favorite: bool) -> None:
        origin, key = item.favorite_key
        with transaction(self._conn):
            if favorite:
                self._conn.execute(
                    "INSERT OR REPLACE INTO favorites (origin, item_key, title, added_at, metadata) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (origin, key, item.title, int(time.time()), item.to_json()),
                )
            else:
                self._conn.execute(
                    "DELETE FROM favorites WHERE origin = ? AND item_key = ?",
                    (origin, key),
                )

    def remote_favorite_ids(self, origin: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT item_key FROM favorites WHERE origin = ?", (origin,)
        )
        return {row["item_key"] for row in rows}

    def with_local_state(self, items: list[RemoteWallpaper]) -> list[RemoteWallpaper]:
        """Mark favorites and existing downloads, whatever provider listed the items."""
        favorites: dict[str, set[str]] = {}
        downloads: dict[str, dict[str, Path]] = {}
        marked = []
        for item in items:
            if item.origin not in favorites:
                favorites[item.origin] = self.remote_favorite_ids(item.origin)
                downloads[item.origin] = self.downloaded_paths(item.origin)
            marked.append(
                item.with_state(
                    is_favorite=item.remote_id in favorites[item.origin],
                    local_path=downloads[item.origin].get(item.remote_id),
                )
            )
        return marked

    def remote_favorites(self) -> list[RemoteWallpaper]:
        """Remote favorites, most recent first, from their stored listings."""
        return self._remote_items(
            "SELECT metadata FROM favorites WHERE origin != ? AND metadata IS NOT NULL "
            "ORDER BY added_at DESC",
            (LOCAL_ORIGIN,),
        )

    def _remote_items(
        self, sql: str, params: tuple[object, ...]
    ) -> list[RemoteWallpaper]:
        items = []
        for row in self._conn.execute(sql, params):
            try:
                items.append(RemoteWallpaper.from_json(row["metadata"]))
            except (ProviderError, ValueError, TypeError):
                continue
        return items

    # Collections ---------------------------------------------------------

    def _validated_name(self, name: str, exclude_id: int | None = None) -> str:
        name = " ".join(name.split())
        if not name or len(name) > COLLECTION_NAME_LIMIT:
            raise CollectionError(name)
        clash = self._conn.execute(
            "SELECT id FROM collections WHERE name = ? COLLATE NOCASE AND id != ?",
            (name, exclude_id if exclude_id is not None else -1),
        ).fetchone()
        if clash is not None:
            raise CollectionError(name)
        return name

    def create_collection(self, name: str) -> Collection:
        name = self._validated_name(name)
        with transaction(self._conn):
            cursor = self._conn.execute(
                "INSERT INTO collections (name, created_at) VALUES (?, ?)",
                (name, int(time.time())),
            )
        return Collection(id=cursor.lastrowid or 0, name=name, count=0)

    def rename_collection(self, collection_id: int, name: str) -> None:
        name = self._validated_name(name, exclude_id=collection_id)
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE collections SET name = ? WHERE id = ?", (name, collection_id)
            )

    def delete_collection(self, collection_id: int) -> None:
        """Remove the collection only; its wallpapers stay where they are."""
        with transaction(self._conn):
            self._conn.execute("DELETE FROM collections WHERE id = ?", (collection_id,))

    def list_collections(self) -> list[Collection]:
        rows = self._conn.execute(
            f"""
            SELECT c.id, c.name,
                (SELECT COUNT(DISTINCT w.path) FROM collection_items ci
                 JOIN wallpapers w ON w.path = ci.item_key AND w.status = 'ok'
                 WHERE ci.collection_id = c.id AND ci.origin = '{LOCAL_ORIGIN}')
              + (SELECT COUNT(*) FROM collection_items ci
                 WHERE ci.collection_id = c.id AND ci.origin != '{LOCAL_ORIGIN}'
                   AND ci.metadata IS NOT NULL) AS count
            FROM collections c ORDER BY c.name COLLATE NOCASE
            """
        )
        return [Collection(row["id"], row["name"], row["count"]) for row in rows]

    def set_in_collection(
        self,
        collection_id: int,
        entry: Wallpaper | RemoteWallpaper,
        member: bool,
    ) -> None:
        origin, key = entry.favorite_key
        metadata = entry.to_json() if isinstance(entry, RemoteWallpaper) else None
        with transaction(self._conn):
            if member:
                self._conn.execute(
                    "INSERT OR REPLACE INTO collection_items "
                    "(collection_id, origin, item_key, title, metadata, added_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        collection_id,
                        origin,
                        key,
                        entry.title,
                        metadata,
                        int(time.time()),
                    ),
                )
            else:
                self._conn.execute(
                    "DELETE FROM collection_items "
                    "WHERE collection_id = ? AND origin = ? AND item_key = ?",
                    (collection_id, origin, key),
                )

    def collections_containing(self, entry: Wallpaper | RemoteWallpaper) -> set[int]:
        origin, key = entry.favorite_key
        rows = self._conn.execute(
            "SELECT collection_id FROM collection_items WHERE origin = ? AND item_key = ?",
            (origin, key),
        )
        return {row["collection_id"] for row in rows}

    def remote_collection_items(self, collection_id: int) -> list[RemoteWallpaper]:
        return self._remote_items(
            "SELECT metadata FROM collection_items WHERE collection_id = ? "
            "AND origin != ? AND metadata IS NOT NULL ORDER BY added_at DESC",
            (collection_id, LOCAL_ORIGIN),
        )

    # Downloads -----------------------------------------------------------

    def record_download(self, item: RemoteWallpaper, path: Path) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "INSERT OR REPLACE INTO downloads (origin, remote_id, path, page_url, "
                "source_url, uploader, license, author, license_url, title, downloaded_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item.origin,
                    item.remote_id,
                    str(path),
                    item.page_url,
                    item.source_url,
                    item.uploader,
                    item.license,
                    item.author,
                    item.license_url,
                    item.title,
                    int(time.time()),
                ),
            )

    def downloaded_paths(self, origin: str) -> dict[str, Path]:
        """Remote id -> local file, for downloads whose file still exists."""
        rows = self._conn.execute(
            "SELECT remote_id, path FROM downloads WHERE origin = ?", (origin,)
        )
        paths = {row["remote_id"]: Path(row["path"]) for row in rows}
        return {key: path for key, path in paths.items() if path.is_file()}

    def download_record_for(self, path: Path) -> DownloadRecord | None:
        row = self._conn.execute(
            "SELECT * FROM downloads WHERE path = ? ORDER BY downloaded_at DESC LIMIT 1",
            (str(path),),
        ).fetchone()
        if row is None:
            return None
        return DownloadRecord(
            origin=row["origin"],
            remote_id=row["remote_id"],
            path=Path(row["path"]),
            page_url=row["page_url"],
            source_url=row["source_url"],
            uploader=row["uploader"],
            license=row["license"],
            author=row["author"],
            license_url=row["license_url"],
            title=row["title"],
        )

    def title_for_path(self, path: Path) -> str | None:
        """The title to show for a file: its online listing if downloaded, else the library's."""
        record = self.download_record_for(path)
        if record is not None and record.title:
            return record.title
        if record is not None:
            # Downloads recorded before titles were kept: use a stored listing.
            for table in ("favorites", "collection_items"):
                row = self._conn.execute(
                    f"SELECT metadata FROM {table} WHERE origin = ? AND item_key = ? "
                    "AND metadata IS NOT NULL LIMIT 1",
                    (record.origin, record.remote_id),
                ).fetchone()
                if row is not None:
                    try:
                        return RemoteWallpaper.from_json(row["metadata"]).title
                    except (ProviderError, ValueError, TypeError):
                        pass
        row = self._conn.execute(
            "SELECT title FROM wallpapers WHERE path = ? LIMIT 1", (str(path),)
        ).fetchone()
        return row["title"] if row else None

    # Settings ------------------------------------------------------------

    def get_setting(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def set_setting(self, key: str, value: str | None) -> None:
        with transaction(self._conn):
            if value is None:
                self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                self._conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )

    # Desktop history -----------------------------------------------------

    def push_desktop_history(self, applied_uri: str, previous_state: str) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO desktop_history (applied_at, applied_uri, previous_state) VALUES (?, ?, ?)",
                (int(time.time()), applied_uri, previous_state),
            )

    def peek_desktop_history(self) -> tuple[int, str] | None:
        row = self._conn.execute(
            "SELECT id, previous_state FROM desktop_history ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return (row["id"], row["previous_state"]) if row else None

    def drop_desktop_history(self, entry_id: int) -> None:
        with transaction(self._conn):
            self._conn.execute("DELETE FROM desktop_history WHERE id = ?", (entry_id,))
