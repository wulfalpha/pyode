# SPDX-License-Identifier: GPL-2.0-or-later
"""Themes for the pyode interface.

Three tiers share one flat semantic palette:
  1. Custom themes loaded from ``~/.config/pyode/themes/*.toml`` (or
     ``PYODE_THEMES_DIR``), so creating or sharing a theme is a single small
     TOML file with no Python or CSS required.
  2. Shipped radio themes: ``receiver`` (the warm amber / cold cyan default)
     and ``shortwave`` (a green radio dial).
  3. Textual's built-in themes (``gruvbox``, ``nord``, ``tokyo-night``,
     ``catppuccin-*``, ``ansi-dark``, ``ansi-light``, ...).

Every theme maps onto the same nine semantic roles, which keeps the visual
grammar intact across themes and makes the TOML format portable beyond Textual.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_config_path
from textual.color import Color, ColorParseError
from textual.theme import BUILTIN_THEMES, Theme

log = logging.getLogger(__name__)

ENV_VAR = "PYODE_THEMES_DIR"
DEFAULT_THEME = "receiver"

# The semantic color slots accepted in a custom theme TOML file.
COLOR_KEYS = (
    "background",
    "surface",
    "panel",
    "foreground",
    "muted",
    "primary",
    "secondary",
    "accent",
    "error",
)

_COLOR_COMMENTS = {
    "background": "main cabinet",
    "surface": "modals and hover",
    "panel": "dividers, dial ticks, flatline, scrollbar",
    "foreground": "station names and track titles",
    "muted": "hints and off-air labels",
    "primary": "dial, selection, volume, needle (required)",
    "secondary": "eyebrows, tags, borders",
    "accent": "live signal: meter and on-air lamp",
    "error": "recording indicator and stream errors",
}


def default_dir() -> Path:
    """Where custom theme TOML files live, unless the environment overrides it."""
    override = os.environ.get(ENV_VAR)
    if override:
        return Path(override).expanduser()
    return user_config_path("pyode") / "themes"


@dataclass(frozen=True, slots=True)
class ThemeEntry:
    name: str
    group: str  # "custom", "radio", or "builtin"
    theme: Theme
    description: str = ""
    source: Path | None = None


def _make_theme(
    name: str,
    *,
    primary: str,
    secondary: str | None = None,
    accent: str | None = None,
    error: str | None = None,
    foreground: str | None = None,
    background: str | None = None,
    surface: str | None = None,
    panel: str | None = None,
    muted: str | None = None,
    dark: bool = True,
    ansi: bool = False,
) -> Theme:
    variables = {"text-muted": muted} if muted else {}
    return Theme(
        name=name,
        primary=primary,
        secondary=secondary,
        accent=accent,
        error=error,
        foreground=foreground,
        background=background,
        surface=surface,
        panel=panel,
        dark=dark,
        ansi=ansi,
        variables=variables,
    )


RADIO_THEMES: tuple[ThemeEntry, ...] = (
    ThemeEntry(
        name="receiver",
        group="radio",
        description="Warm amber dial and cold cyan signal",
        theme=_make_theme(
            "receiver",
            background="#14120F",
            surface="#1C1916",
            panel="#2E2820",
            foreground="#EDE4D3",
            muted="#6B635A",
            primary="#E8A33D",
            secondary="#8A6A3A",
            accent="#5FD4D0",
            error="#D8734A",
            dark=True,
        ),
    ),
    ThemeEntry(
        name="shortwave",
        group="radio",
        description="Phosphor green dial and seafoam signal",
        theme=_make_theme(
            "shortwave",
            background="#0B120E",
            surface="#121D16",
            panel="#213328",
            foreground="#DDF2E4",
            muted="#5F7D6A",
            primary="#4ADE80",
            secondary="#2F855A",
            accent="#5EEAD4",
            error="#F07167",
            dark=True,
        ),
    ),
)


def _validate_color(key: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty color string")
    text = value.strip()
    try:
        Color.parse(text)
    except ColorParseError as exc:
        raise ValueError(f"{key} is not a valid color ({text!r})") from exc
    return text


def load_theme_file(path: Path) -> ThemeEntry:
    """Read and validate one custom TOML theme file.

    Only ``primary`` is required; omitted slots derive cleanly from ``dark``
    and ``primary``.  Unknown keys are ignored for forward compatibility.
    """
    name = path.stem.strip()
    if not name:
        raise ValueError("theme file has no name")
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    if "primary" not in data:
        raise ValueError("missing required 'primary' color")

    colors: dict[str, str] = {}
    for key in COLOR_KEYS:
        if key in data:
            colors[key] = _validate_color(key, data[key])

    dark = data.get("dark", True)
    if type(dark) is not bool:
        raise ValueError("dark must be true or false")
    ansi = data.get("ansi", False)
    if type(ansi) is not bool:
        raise ValueError("ansi must be true or false")
    description = data.get("description", "")
    if not isinstance(description, str):
        raise ValueError("description must be a string")

    return ThemeEntry(
        name=name,
        group="custom",
        description=description.strip(),
        source=path,
        theme=_make_theme(name, dark=dark, ansi=ansi, **colors),
    )


def load_custom_themes(directory: Path | None = None) -> tuple[list[ThemeEntry], list[str]]:
    """Load every ``*.toml`` theme from `directory`, skipping broken files."""
    directory = directory if directory is not None else default_dir()
    if not directory.is_dir():
        return [], []

    entries: list[ThemeEntry] = []
    warnings: list[str] = []
    try:
        files = sorted(directory.glob("*.toml"), key=lambda p: p.stem.casefold())
    except OSError as exc:
        return [], [f"Could not read themes directory {directory}: {exc}"]

    for path in files:
        if not path.is_file():
            continue
        try:
            entries.append(load_theme_file(path))
        except (OSError, ValueError) as exc:
            log.warning("skipping theme %s: %s", path, exc)
            warnings.append(f"{path.name}: {exc}")
    return entries, warnings


def all_themes(directory: Path | None = None) -> tuple[list[ThemeEntry], list[str]]:
    """All available themes in display order: custom, radio, then Textual built-ins.

    A custom theme with the same name as a shipped or built-in theme replaces it.
    """
    custom, warnings = load_custom_themes(directory)
    seen: set[str] = set()
    ordered: list[ThemeEntry] = []

    def add(entry: ThemeEntry) -> None:
        key = entry.name.casefold()
        if key not in seen:
            seen.add(key)
            ordered.append(entry)

    for entry in custom:
        add(entry)
    for entry in RADIO_THEMES:
        add(entry)
    for name in sorted(BUILTIN_THEMES, key=str.casefold):
        add(ThemeEntry(name=name, group="builtin", theme=BUILTIN_THEMES[name]))
    return ordered, warnings


def resolve_theme(name: str, directory: Path | None = None) -> ThemeEntry | None:
    """Find a theme by name (case-insensitive), or return None."""
    wanted = name.strip().casefold()
    if not wanted:
        return None
    entries, _warnings = all_themes(directory)
    for entry in entries:
        if entry.name.casefold() == wanted:
            return entry
    return None


def _is_standalone_color(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        Color.parse(value.strip())
    except ColorParseError:
        return False
    return True


def export_toml(entry: ThemeEntry) -> str:
    """Render a theme as a commented, ready-to-edit TOML file."""
    theme = entry.theme
    generated = theme.to_color_system().generate()
    # Map TOML key -> explicit value on the Theme (or generated fallback).
    explicit = {
        "background": theme.background,
        "surface": theme.surface,
        "panel": theme.panel,
        "foreground": theme.foreground,
        "muted": theme.variables.get("text-muted"),
        "primary": theme.primary,
        "secondary": theme.secondary,
        "accent": theme.accent,
        "error": theme.error,
    }
    generated_key = {key: ("text-muted" if key == "muted" else key) for key in COLOR_KEYS}

    lines = [
        f"# pyode theme exported from {entry.name!r}",
        f"# Save to {default_dir() / (entry.name + '.toml')} (or any <name>.toml in that folder).",
        "",
        f"dark = {'true' if theme.dark else 'false'}",
    ]
    if theme.ansi:
        lines.append("ansi = true")
    if entry.description:
        escaped = entry.description.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'description = "{escaped}"')
    lines.append("")

    for key in COLOR_KEYS:
        value = explicit[key] or generated.get(generated_key[key])
        comment = _COLOR_COMMENTS[key]
        if _is_standalone_color(value):
            lines.append(f'{key} = "{value}"  # {comment}')
        else:
            lines.append(f'# {key} = "#808080"  # {comment} (auto-derived when omitted)')
    return "\n".join(lines) + "\n"
