# SPDX-License-Identifier: GPL-2.0-or-later
"""Command line entry point.

Running pyode with no arguments opens the interface.  The other modes exist
because a radio player is often wanted without a screen attached: `--play` is a
headless decoder useful for testing a stream, and `--list` prints the library
for scripts and shell pipelines.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
import time
from pathlib import Path

from pyode import __version__, config, libmpv, themes
from pyode.history import TrackHistory
from pyode.player import LibmpvNotFoundError, MpvPlayer, PlayerState, PlayerStatus
from pyode.stations import SEED_STATIONS, Station, StationLibrary, default_path


def load_library(path: Path | None = None) -> StationLibrary:
    """Load the library, seeding it on the very first run.

    Seeding keys on the file never having existed rather than on the library
    being empty: someone who deleted every station meant it, and should not
    find them all back the next morning.
    """
    path = path or default_path()
    first_run = not path.exists()
    library = StationLibrary.load(path)
    if first_run:
        for station in SEED_STATIONS:
            library.add(station)
        library.save()
    return library


def match_station(library: StationLibrary, term: str) -> Station | None:
    """Find one station by name, preferring an exact match."""
    wanted = term.strip().lower()
    for station in library:
        if station.name.lower() == wanted:
            return station
    results = library.search(term)
    return results[0] if results else None


def _format_status(status: PlayerStatus) -> str:
    now = status.now_playing
    parts = [f"[{status.state.value:>9}]", now.display]
    if now.codec:
        parts.append(f"({now.codec}{f' {now.bitrate}k' if now.bitrate else ''})")
    parts.append(f"vol {status.volume}{'  MUTED' if status.muted else ''}")
    if status.cache_seconds:
        parts.append(f"buf {status.cache_seconds:.1f}s")
    if status.error:
        parts.append(f"-- {status.error}")
    return "  ".join(parts)


def _print_library(library: StationLibrary) -> int:
    if not len(library):
        print("No stations yet. Run pyode and press / to search the directory.")
        return 0
    width = max(len(station.name) for station in library)
    for station in library:
        mark = "*" if station.favorite else " "
        print(f"{mark} {station.name:<{width}}  {station.quality:<10}  {station.country}")
    # The summary goes to stderr so `pyode --list` stays pipe-clean, but stdout
    # has to be flushed first or the two streams interleave out of order.
    sys.stdout.flush()
    print(f"\n{len(library)} stations in {library.path}", file=sys.stderr)
    return 0


def _print_history() -> int:
    history = TrackHistory.load()
    if not len(history):
        print("No tracks yet. Titles are logged as stations announce them.", file=sys.stderr)
        return 0
    for track in history:  # oldest first, like any log
        print(f"{track.when()}  {track.title}  ({track.station})")
    sys.stdout.flush()
    tracks = "track" if len(history) == 1 else "tracks"
    print(f"\n{len(history)} recent {tracks} from {history.path}", file=sys.stderr)
    return 0


def _print_themes() -> int:
    entries, warnings = themes.all_themes()
    active = themes.DEFAULT_THEME
    with contextlib.suppress(OSError, ValueError):
        active = config.Preferences.load(config.default_path()).theme
    width = max(len(entry.name) for entry in entries)
    labels = {"custom": "custom", "radio": "radio", "builtin": "built-in"}
    for entry in entries:
        mark = "*" if entry.name.casefold() == active.casefold() else " "
        tone = "ansi" if entry.theme.ansi else ("dark" if entry.theme.dark else "light")
        desc = f"  {entry.description}" if entry.description else ""
        print(f"{mark} {entry.name:<{width}}  {labels[entry.group]:<8}  {tone:<5}{desc}")
    sys.stdout.flush()
    for warning in warnings:
        print(f"warning: skipped theme {warning}", file=sys.stderr)
    print(f"\n{len(entries)} themes (custom folder: {themes.default_dir()})", file=sys.stderr)
    return 0


def _export_theme(name: str) -> int:
    entry = themes.resolve_theme(name)
    if entry is None:
        print(f"Unknown theme {name!r}.", file=sys.stderr)
        print("Run pyode --themes to see what is available.", file=sys.stderr)
        return 1
    sys.stdout.write(themes.export_toml(entry))
    return 0


def _play_headless(args: argparse.Namespace) -> int:
    last = ""

    def on_change(status: PlayerStatus) -> None:
        # Runs on mpv's event thread. Fine for a CLI; the interface polls instead.
        nonlocal last
        line = _format_status(status)
        if line != last:
            last = line
            print(line, flush=True)

    options = {"ao": "null"} if args.silent else {}
    try:
        player = MpvPlayer(on_change=on_change, volume=args.volume, **options)
    except LibmpvNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 1

    deadline = time.monotonic() + args.seconds if args.seconds else None
    try:
        with player:
            player.play(args.play, args.name)
            while deadline is None or time.monotonic() < deadline:
                time.sleep(0.25)
                if player.status.state is PlayerState.ERROR and not player.retry_through_relay():
                    return 1
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    return 0


def _run_tui(
    library: StationLibrary,
    autoplay: Station | None,
    *,
    volume: int,
    visualiser: bool,
    keymap: str,
    theme: str,
    config_path: Path,
    save_history: bool = True,
    media_controls: bool = True,
    sleep_minutes: float | None = None,
) -> int:
    from pyode.app import PyodeApp

    try:
        player = MpvPlayer(volume=volume)
    except LibmpvNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 1
    PyodeApp(
        library=library,
        player=player,
        visualiser=visualiser,
        autoplay=autoplay,
        keymap=keymap,
        theme=theme,
        config_path=config_path,
        save_history=save_history,
        media_controls=media_controls,
        sleep_minutes=sleep_minutes,
    ).run()
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pyode",
        description="Terminal internet radio player.",
        epilog="Run with no arguments to open the interface.",
    )
    parser.add_argument("--version", action="version", version=f"pyode {__version__}")
    parser.add_argument(
        "--stations",
        metavar="PATH",
        type=Path,
        help=f"library file to use (default: {default_path()})",
    )
    parser.add_argument(
        "--station",
        metavar="NAME",
        help="open playing the first library station matching NAME",
    )
    parser.add_argument("--volume", type=int, default=None, metavar="0-100", help="starting volume")
    parser.add_argument("--keymap", choices=("standard", "vim"), help="saved keyboard layout")
    parser.add_argument("--theme", metavar="NAME", help="saved colour theme (see --themes)")
    meter = parser.add_mutually_exclusive_group()
    meter.add_argument(
        "--visualiser", dest="visualiser", action="store_true", help="show the signal meter (saved)"
    )
    meter.add_argument(
        "--no-visualiser",
        dest="visualiser",
        action="store_false",
        help="hide the signal meter (saved)",
    )
    parser.set_defaults(visualiser=None)
    parser.add_argument(
        "--sleep",
        type=float,
        metavar="MINUTES",
        help="stop playing after MINUTES, fading out over the last 30 seconds",
    )
    parser.add_argument(
        "--no-media-keys",
        action="store_false",
        dest="media_controls",
        help="leave the media keys and macOS Now Playing to other apps",
    )
    parser.add_argument(
        "--list", action="store_true", dest="list_stations", help="print the library and exit"
    )
    parser.add_argument(
        "--history",
        action="store_true",
        dest="show_history",
        help="print recently heard tracks and exit",
    )
    parser.add_argument(
        "--themes",
        action="store_true",
        dest="list_themes",
        help="print available colour themes and exit",
    )
    parser.add_argument(
        "--export-theme",
        metavar="NAME",
        help="print a starter TOML theme file for NAME and exit",
    )
    parser.add_argument(
        "--libmpv",
        action="store_true",
        dest="show_libmpv",
        help="report where pyode looked for libmpv, and exit",
    )

    headless = parser.add_argument_group("headless playback")
    headless.add_argument("--play", metavar="URL", help="play a stream without the interface")
    headless.add_argument("--name", default="", help="station name, used as the display fallback")
    headless.add_argument(
        "--seconds", type=float, default=0.0, help="stop after N seconds (0 = until Ctrl-C)"
    )
    headless.add_argument(
        "--silent", action="store_true", help="decode without opening an audio device"
    )
    return parser


def _loader_finds_libmpv() -> bool:
    """Whether python-mpv would load on its own, without our help."""
    try:
        libmpv.load()
    except libmpv.LibmpvNotFoundError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.volume is not None and not 0 <= args.volume <= 100:
        parser.error("--volume must be between 0 and 100")
    if args.sleep is not None and not 0 < args.sleep <= 24 * 60:
        parser.error("--sleep must be more than 0 and at most 1440 minutes")

    if args.show_libmpv:
        # Exits non-zero when libmpv is missing, so it doubles as a check that
        # a script or an installer can branch on.
        print(libmpv.report())
        return 0 if libmpv.find() or _loader_finds_libmpv() else 1

    if args.show_history:
        return _print_history()

    if args.list_themes:
        return _print_themes()

    if args.export_theme:
        return _export_theme(args.export_theme)

    if args.play:
        args.volume = args.volume if args.volume is not None else 80
        return _play_headless(args)

    library = load_library(args.stations)

    if args.list_stations:
        return _print_library(library)

    autoplay = None
    if args.station:
        autoplay = match_station(library, args.station)
        if autoplay is None:
            print(f"No station in your library matches {args.station!r}.", file=sys.stderr)
            print("Run pyode --list to see what is there.", file=sys.stderr)
            return 1

    config_path = config.default_path()
    try:
        prefs = config.Preferences.load(config_path)
    except (OSError, ValueError) as exc:
        print(f"Could not read preferences at {config_path}: {exc}", file=sys.stderr)
        return 1
    theme_name = prefs.theme
    if args.theme is not None:
        entry = themes.resolve_theme(args.theme)
        if entry is None:
            print(f"Unknown theme {args.theme!r}.", file=sys.stderr)
            print("Run pyode --themes to see what is available.", file=sys.stderr)
            return 1
        theme_name = entry.name

    return _run_tui(
        library,
        autoplay,
        volume=args.volume if args.volume is not None else prefs.volume,
        visualiser=args.visualiser if args.visualiser is not None else prefs.visualiser,
        keymap=args.keymap or prefs.keymap,
        theme=theme_name,
        config_path=config_path,
        save_history=prefs.history,
        media_controls=args.media_controls,
        sleep_minutes=args.sleep,
    )


if __name__ == "__main__":
    raise SystemExit(main())
