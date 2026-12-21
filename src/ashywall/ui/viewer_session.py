"""Full-screen browsing: gallery entries turned into images for the viewer."""

from collections.abc import Callable
from pathlib import Path

from ..providers.base import RemoteWallpaper
from ..services.remote_images import OriginalCache, RemoteThumbnailCache
from .detail_widgets import CROPPING_OPTIONS
from .entry_navigator import EntryNavigator
from .image_viewer import ViewerImage
from .remote_detail_page import REMOTE_PREVIEW_SIZE, loads_original_automatically
from .thumbnail_loader import GalleryEntry


class ViewerSession:
    """Implements ``ViewerSource`` over an :class:`EntryNavigator`."""

    def __init__(
        self,
        navigator: EntryNavigator,
        remote_thumbnails: RemoteThumbnailCache,
        originals: OriginalCache,
        auto_original: Callable[[str], bool],
        apply_unavailable_reason: str | None,
        on_apply: Callable[[GalleryEntry, str], None],
        on_closed: Callable[[], None],
    ) -> None:
        self.apply_unavailable_reason = apply_unavailable_reason
        self._navigator = navigator
        self._remote_thumbnails = remote_thumbnails
        self._originals = originals
        self._auto_original = auto_original
        self._on_apply = on_apply
        self._on_closed = on_closed

    def current(self) -> ViewerImage:
        return self._image(self._navigator.current)

    def peek(self, delta: int) -> ViewerImage | None:
        entry = self._navigator.peek(delta)
        return self._image(entry) if entry is not None else None

    def move(self, delta: int) -> ViewerImage | None:
        entry = self._navigator.move(delta)
        return self._image(entry) if entry is not None else None

    def apply(self, mode: str) -> None:
        self._on_apply(self._navigator.current, mode)

    def closed(self) -> None:
        self._on_closed()

    def _image(self, entry: GalleryEntry) -> ViewerImage:
        if not isinstance(entry, RemoteWallpaper):
            return ViewerImage(
                entry.title,
                entry.width,
                entry.height,
                entry.picture_options in CROPPING_OPTIONS,
                entry.path,
            )
        path = entry.local_path or self._originals.cached(entry)
        automatic = loads_original_automatically(
            entry, self._auto_original(entry.origin)
        )

        def reduced() -> Path:
            return self._remote_thumbnails.ensure(
                entry.preview_url, REMOTE_PREVIEW_SIZE
            )

        return ViewerImage(
            entry.title,
            entry.width,
            entry.height,
            True,
            path,
            reduced=reduced,
            fetch=(lambda cancel: self._originals.ensure(entry, cancel=cancel))
            if automatic
            else None,
        )
