"""Review of identical copies before they go to the trash."""

import threading
from pathlib import Path

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from ..i18n import _, ngettext
from ..paths import display_path
from ..services.duplicates import DuplicateCopy, RemovalSummary, remove_copies
from .background_tasks import BackgroundRunner


def move_to_trash(path: Path) -> None:
    try:
        Gio.File.new_for_path(str(path)).trash(None)
    except GLib.Error as error:
        raise OSError(error.message) from error


class DuplicatesDialog(Adw.Dialog):
    __gtype_name__ = "AshyWallDuplicatesDialog"
    __gsignals__ = {
        "removed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "failed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    def __init__(
        self,
        copies: list[DuplicateCopy],
        database_path: Path,
        runner: BackgroundRunner,
    ) -> None:
        super().__init__(
            title=_("Remove Duplicates"), content_width=560, content_height=620
        )
        self._database_path = database_path
        self._runner = runner
        self._cancel = threading.Event()
        self._checks: dict[DuplicateCopy, Gtk.CheckButton] = {}
        self._toolbar = Adw.ToolbarView()
        self._toolbar.add_top_bar(Adw.HeaderBar())
        self.set_child(self._toolbar)
        self.connect("closed", lambda _d: self._cancel.set())
        if not copies:
            self._toolbar.set_content(
                Adw.StatusPage(
                    icon_name="object-select-symbolic",
                    title=_("No Duplicates"),
                    description=_(
                        "There are no copies to remove from your folders and downloads."
                    ),
                )
            )
            return
        self._toolbar.set_content(self._build_list(copies))
        self._button = Gtk.Button(
            halign=Gtk.Align.CENTER, margin_top=12, margin_bottom=12
        )
        self._button.add_css_class("pill")
        self._button.add_css_class("destructive-action")
        self._button.connect("clicked", lambda _b: self._remove())
        self._toolbar.add_bottom_bar(self._button)
        self._update_button()

    def _build_list(self, copies: list[DuplicateCopy]) -> Gtk.Widget:
        group = Adw.PreferencesGroup(
            description=_(
                "These files have exactly the same content as another one, which "
                "stays. Favorites, collections and credits follow it."
            )
        )
        for copy in copies:
            check = Gtk.CheckButton(active=True, valign=Gtk.Align.CENTER)
            check.connect("toggled", lambda _c: self._update_button())
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(display_path(copy.path)),
                subtitle=GLib.markup_escape_text(
                    _("Stays: {path}").format(path=display_path(copy.kept))
                ),
                activatable_widget=check,
            )
            row.add_prefix(check)
            group.add(row)
            self._checks[copy] = check
        page = Adw.PreferencesPage()
        page.add(group)
        return page

    def _selected(self) -> list[DuplicateCopy]:
        return [copy for copy, check in self._checks.items() if check.get_active()]

    def _update_button(self) -> None:
        selected = self._selected()
        self._button.set_sensitive(bool(selected))
        self._button.set_label(
            ngettext(
                "Move {count} File to Trash ({size})",
                "Move {count} Files to Trash ({size})",
                len(selected),
            ).format(
                count=len(selected),
                size=GLib.format_size(sum(copy.file_size for copy in selected)),
            )
        )

    def _remove(self) -> None:
        selected = self._selected()
        self._button.set_sensitive(False)
        self._button.set_child(Adw.Spinner())
        for check in self._checks.values():
            check.set_sensitive(False)

        def done(summary: RemovalSummary) -> None:
            self.emit("removed", summary)
            self.close()

        def failed(error: Exception) -> None:
            self.emit("failed", error)
            self.close()

        self._runner.submit(
            lambda: remove_copies(
                self._database_path, selected, move_to_trash, self._cancel
            ),
            done,
            failed,
        )
