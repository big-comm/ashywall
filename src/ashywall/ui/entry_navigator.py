"""Moving from one wallpaper to the next, in the order the gallery shows them."""

from collections.abc import Callable

from gi.repository import Gdk, Gtk

from ..i18n import _
from .gallery_model import GalleryModel
from .thumbnail_loader import GalleryEntry

# Online results load in pages; ask for more this close to the end.
LOAD_AHEAD = 6


class EntryNavigator:
    """The current entry and its neighbors in the gallery's live model.

    The gallery may refresh meanwhile (indexing, a favorite removed): the
    entry is looked up again each time, and one no longer listed keeps the
    place it had.
    """

    def __init__(
        self,
        model: GalleryModel,
        entry: GalleryEntry,
        load_more: Callable[[], None] = lambda: None,
    ) -> None:
        self._model = model
        self._load_more = load_more
        self._position = model.position_of(entry) or 0
        self.current = entry

    def _neighbor(self, delta: int) -> tuple[int, GalleryEntry] | None:
        found = self._model.position_of(self.current)
        if found is not None:
            self._position = found
            position = found + delta
        else:
            # The next entry has moved into the place of the missing one.
            position = self._position + (delta if delta < 0 else delta - 1)
        while 0 <= position < self._model.get_n_items():
            entry = self._model.entry_at(position)
            if entry is not None:
                return position, entry
            position += 1 if delta > 0 else -1  # Deleted since it was listed.
        return None

    def peek(self, delta: int) -> GalleryEntry | None:
        neighbor = self._neighbor(delta)
        return neighbor[1] if neighbor is not None else None

    def move(self, delta: int) -> GalleryEntry | None:
        """Make the neighbor current; None (and no change) at either end."""
        neighbor = self._neighbor(delta)
        if neighbor is None:
            return None
        self._position, self.current = neighbor
        if delta > 0 and self._position + LOAD_AHEAD >= self._model.get_n_items():
            self._load_more()
        return self.current


def arrow_step(widget: Gtk.Widget, keyval: int, state: Gdk.ModifierType) -> int:
    """-1 or 1 when a plain arrow should change the wallpaper, else 0."""
    if state & Gtk.accelerator_get_default_mod_mask():
        return 0
    focus = widget.get_root().get_focus() if widget.get_root() is not None else None
    if focus is not None and (
        isinstance(focus, Gtk.Editable)
        or focus.get_ancestor(Gtk.Popover) is not None
    ):
        return 0
    step = {
        Gdk.KEY_Left: -1,
        Gdk.KEY_KP_Left: -1,
        Gdk.KEY_Right: 1,
        Gdk.KEY_KP_Right: 1,
    }.get(keyval, 0)
    return -step if widget.get_direction() is Gtk.TextDirection.RTL else step


def step_button(delta: int) -> Gtk.Button:
    """A round button over the image, at the side the arrow points to."""
    button = Gtk.Button(
        icon_name="go-previous-symbolic" if delta < 0 else "go-next-symbolic",
        tooltip_text=_("Previous Wallpaper") if delta < 0 else _("Next Wallpaper"),
        halign=Gtk.Align.START if delta < 0 else Gtk.Align.END,
        valign=Gtk.Align.CENTER,
        margin_start=8,
        margin_end=8,
    )
    button.add_css_class("osd")
    button.add_css_class("circular")
    return button
