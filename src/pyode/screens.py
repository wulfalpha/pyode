# SPDX-License-Identifier: GPL-2.0-or-later
"""Modal dialogs and list tables for the pyode interface."""

from __future__ import annotations

from dataclasses import dataclass, field

from rich.text import Text
from textual import events, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DataTable, Input, Label, Static

from pyode.browser import RadioBrowser, RadioBrowserError
from pyode.history import TrackHistory
from pyode.keys import help_text, table_action
from pyode.stations import Station, StationLibrary
from pyode.themes import ThemeEntry


class NavigationTable(DataTable):
    """Handle list motions locally, leaving Input editing untouched."""

    def on_key(self, event: events.Key) -> None:
        action = table_action(event.key, self.app.keymap, search=self.id != "station-table")
        if action is None:
            return
        event.stop()
        event.prevent_default()
        if action == "cursor_up":
            self.action_cursor_up()
        elif action == "cursor_down":
            self.action_cursor_down()
        elif action == "play":
            self.app.action_play()
        elif action == "stop":
            self.app.action_stop()


class HelpScreen(ModalScreen):
    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="help-box"):
            yield Static(help_text(self.app.keymap), markup=False)


class HistoryScreen(ModalScreen):
    """Recently heard tracks, newest first."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close", show=False),
        Binding("c", "copy", "Copy", show=False),
    ]

    def __init__(self, history: TrackHistory) -> None:
        super().__init__()
        self._tracks = history.recent()

    def compose(self) -> ComposeResult:
        with Vertical(id="history-box"):
            yield Label("TRACK HISTORY", classes="eyebrow")
            yield NavigationTable(id="history", cursor_type="row")
            yield Static("", id="history-status", markup=False)

    def on_mount(self) -> None:
        table = self.query_one("#history", DataTable)
        table.add_columns("Time", "Title", "Station")
        for track in self._tracks:
            # Wrap dynamic strings in Text so brackets in ICY titles never parse as Rich markup.
            table.add_row(Text(track.when()), Text(track.title), Text(track.station))
        self.query_one("#history-status", Static).update(
            "Enter or c copies the highlighted title. Escape closes."
            if self._tracks
            else "No tracks yet. Titles appear here as stations announce them."
        )
        table.focus()

    def action_copy(self) -> None:
        row = self.query_one("#history", DataTable).cursor_row
        if 0 <= row < len(self._tracks):
            self.app.copy_title(self._tracks[row].title)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.action_copy()


@dataclass
class _Level:
    """One level of the directory dialog: what the table is showing."""

    title: str
    kind: str  # "menu", "stations", "tags" or "countries"
    items: list = field(default_factory=list)
    cursor: int = 0  # restored when coming back to this level


# The dialog's opening menu: label and what choosing it does.
BROWSE_MENU = (
    ("Popular stations", "popular"),
    ("Top voted", "voted"),
    ("By genre…", "tags"),
    ("By country…", "countries"),
)

DIRECTORY_LIMIT = 60  # stations per list; enough to choose from, quick to fetch
GENRE_LIMIT = 100


class SearchScreen(ModalScreen[int]):
    """Browse or search the directory and add stations to the library.

    The table shows one level at a time, kept on a stack: the menu at the
    bottom, then whatever was opened from it.  Enter opens a level or adds a
    station, and Escape goes back one level before it closes the dialog.
    Space plays the highlighted station as a preview; the app decides what to
    play once the dialog closes (see `PyodeApp.end_preview`).
    """

    BINDINGS = [
        Binding("escape", "back", "Back", show=False),
        Binding("down", "focus_results", show=False),
        # Space reaches the screen only from the list: the search box types it.
        Binding("space", "preview", "Listen", show=False),
    ]

    def __init__(self, api: RadioBrowser, library: StationLibrary) -> None:
        super().__init__()
        self._api = api
        self._library = library
        self._levels = [_Level("Browse the directory", "menu", list(BROWSE_MENU))]
        self._added = 0

    def compose(self) -> ComposeResult:
        with Vertical(id="search-box"):
            yield Label("THE DIRECTORY", classes="eyebrow")
            yield Input(placeholder="Search by station name or tag, or browse below")
            yield NavigationTable(id="results", cursor_type="row")
            yield Static("", id="search-status", markup=False)

    def on_mount(self) -> None:
        self._show_level()
        self.query_one(Input).focus()

    @property
    def _level(self) -> _Level:
        return self._levels[-1]

    def _status(self, message: str) -> None:
        self.query_one("#search-status", Static).update(message)

    def _show_level(self, message: str = "") -> None:
        """Show the top level, with a status line saying what Enter will do."""
        level = self._level
        table = self.query_one("#results", DataTable)
        table.clear(columns=True)
        if level.kind == "menu":
            table.add_column("Browse")
            for label, _action in level.items:
                table.add_row(Text(label))
            hint = "Type a search and press Enter, or choose a list."
        elif level.kind == "stations":
            table.add_columns("Station", "Country", "Quality")
            for station in level.items:
                table.add_row(Text(station.name), Text(station.country), Text(station.quality))
            hint = "Space listens, Enter adds. Escape goes back."
            if not level.items:
                hint = "Nothing found. Escape goes back."
        else:
            table.add_columns("Genre" if level.kind == "tags" else "Country", "Stations")
            for item in level.items:
                table.add_row(Text(item.name), Text(str(item.station_count)))
            hint = "Enter lists its stations. Escape goes back."
        if level.items:
            table.move_cursor(row=min(level.cursor, len(level.items) - 1))
        prefix = "" if level.kind == "menu" else f"{level.title}. "
        self._status(message or f"{prefix}{hint}")

    def _open(self, level: _Level, message: str = "") -> None:
        self._level.cursor = self.query_one("#results", DataTable).cursor_row
        self._levels.append(level)
        self._show_level(message)
        self.query_one("#results", DataTable).focus()

    # -- searching ----------------------------------------------------------

    def on_input_submitted(self, event: Input.Submitted) -> None:
        query = event.value.strip()
        if query:
            self._search(query)

    @work(exclusive=True, group="directory")
    async def _search(self, query: str) -> None:
        self._status(f"Searching for {query}…")
        message = ""
        try:
            found = await self._api.search(name=query, limit=DIRECTORY_LIMIT)
            if not found:
                # A word that finds nothing as a name is usually a genre.
                found = await self._api.search(tag=query, limit=DIRECTORY_LIMIT)
                if found:
                    message = f"No station named {query}. Showing the {query} tag instead."
        except RadioBrowserError as exc:
            self._status(str(exc))
            return
        # A new search replaces whatever was being browsed, so Escape leads
        # straight back to the menu rather than through old results.
        del self._levels[1:]
        if not found:
            message = f"Nothing found for {query}. Escape goes back."
        self._open(_Level(f"Results for {query}", "stations", found), message)

    # -- browsing -----------------------------------------------------------

    @work(exclusive=True, group="directory")
    async def _browse(self, title: str, kind: str, fetch) -> None:
        self._status(f"Loading {title.lower().rstrip('…')}…")
        try:
            items = await fetch()
        except RadioBrowserError as exc:
            self._status(str(exc))
            return
        self._open(_Level(title, kind, items))

    def _choose(self, row: int) -> None:
        level = self._level
        if not 0 <= row < len(level.items):
            return
        item = level.items[row]
        api = self._api
        if level.kind == "stations":
            self._add(item)
        elif level.kind == "menu":
            label, action = item
            if action == "popular":
                self._browse(label, "stations", lambda: api.top_clicked(DIRECTORY_LIMIT))
            elif action == "voted":
                self._browse(label, "stations", lambda: api.top_voted(DIRECTORY_LIMIT))
            elif action == "tags":
                self._browse("Genres", "tags", lambda: api.tags(limit=GENRE_LIMIT))
            elif action == "countries":
                self._browse("Countries", "countries", self._countries)
        elif level.kind == "tags":
            self._browse(
                item.name,
                "stations",
                lambda: api.search(tag=item.name, tag_exact=True, limit=DIRECTORY_LIMIT),
            )
        elif level.kind == "countries":
            self._browse(
                item.name,
                "stations",
                lambda: api.search(country_code=item.code, limit=DIRECTORY_LIMIT),
            )

    async def _countries(self) -> list:
        # Alphabetical is what anyone scanning for a country expects; empty
        # entries and ones without a code to search by are left out.
        countries = await self._api.countries()
        usable = [c for c in countries if c.code and c.station_count]
        return sorted(usable, key=lambda c: c.name.casefold())

    def _add(self, station: Station) -> None:
        try:
            with self._library.editing():
                added = self._library.add(station)
        except OSError as exc:
            self._status(f"Could not save {station.name}: {exc}")
            return
        if not added:
            self._status(f"{station.name} is already in your library.")
            return
        self._added += 1
        self._status(f"Added {station.name}.")

    # -- keys ---------------------------------------------------------------

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self._choose(event.cursor_row)

    def action_focus_results(self) -> None:
        # Down from the search box moves into the list, as it would in a
        # menu; Input has no use for it.
        self.query_one("#results", DataTable).focus()

    def action_preview(self) -> None:
        level = self._level
        row = self.query_one("#results", DataTable).cursor_row
        if level.kind != "stations" or not 0 <= row < len(level.items):
            return
        station = level.items[row]
        previewing = self.app.previewing
        if previewing is not None and previewing.key == station.key:
            self.app.stop_preview()
            self._status(f"Stopped {station.name}.")
            return
        self.app.start_preview(station)
        self._status(f"Listening to {station.name}. Enter adds it; Space stops.")

    def action_back(self) -> None:
        if len(self._levels) == 1:
            self.app.end_preview()
            self.dismiss(self._added)
            return
        self.workers.cancel_group(self, "directory")
        self._levels.pop()
        self._show_level()
        self.query_one("#results", DataTable).focus()


_GROUP_LABELS = {"custom": "custom", "radio": "radio", "builtin": "built-in"}


class ThemeScreen(ModalScreen[str | None]):
    """Pick a colour theme with live preview as the cursor moves."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, entries: list[ThemeEntry], active: str) -> None:
        super().__init__()
        self._entries = entries
        self._initial = active
        self._ready = False

    def compose(self) -> ComposeResult:
        with Vertical(id="theme-box"):
            yield Label("THEMES", classes="eyebrow")
            yield NavigationTable(id="themes", cursor_type="row")
            yield Static("", id="theme-status", markup=False)

    def on_mount(self) -> None:
        table = self.query_one("#themes", DataTable)
        table.add_columns("Theme", "Source", "Tone")
        active_row = 0
        for index, entry in enumerate(self._entries):
            if entry.name.casefold() == self._initial.casefold():
                active_row = index
            tone = "ansi" if entry.theme.ansi else ("dark" if entry.theme.dark else "light")
            table.add_row(
                Text(entry.name),
                Text(_GROUP_LABELS.get(entry.group, entry.group)),
                Text(tone),
            )
        if self._entries:
            table.move_cursor(row=active_row)
            self._update_status(self._entries[active_row])
        self._ready = True
        table.focus()

    def _update_status(self, entry: ThemeEntry) -> None:
        prefix = f"{entry.description}. " if entry.description else ""
        self.query_one("#theme-status", Static).update(f"{prefix}Enter saves. Escape cancels.")

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if not self._ready or not 0 <= event.cursor_row < len(self._entries):
            return
        entry = self._entries[event.cursor_row]
        self.app.theme = entry.name
        self._update_status(entry)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        if 0 <= event.cursor_row < len(self._entries):
            self.dismiss(self._entries[event.cursor_row].name)

    def action_cancel(self) -> None:
        self.app.theme = self._initial
        self.dismiss(None)
