# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests for shipped, built-in, and custom TOML themes."""

import pytest
from textual.theme import BUILTIN_THEMES

from pyode.themes import (
    DEFAULT_THEME,
    all_themes,
    export_toml,
    load_custom_themes,
    load_theme_file,
    resolve_theme,
)


def test_shipped_radio_themes_and_all_textual_builtins_are_available(tmp_path):
    entries, warnings = all_themes(tmp_path)
    assert warnings == []
    names = [entry.name for entry in entries]
    assert names[:2] == [DEFAULT_THEME, "shortwave"]
    assert all(name in names for name in BUILTIN_THEMES)


def test_custom_minimal_theme_only_needs_primary(tmp_path):
    path = tmp_path / "midnight-fm.toml"
    path.write_text('primary = "#58A6FF"\n')
    entry = load_theme_file(path)
    assert entry.name == "midnight-fm"
    assert entry.group == "custom"
    assert entry.theme.primary == "#58A6FF"
    assert entry.theme.dark is True


def test_custom_theme_full_palette_and_unknown_keys(tmp_path):
    path = tmp_path / "emerald.toml"
    path.write_text(
        "dark = false\n"
        'description = "Daytime green"\n'
        'background = "#F4F8F5"\n'
        'surface = "#E6F0E9"\n'
        'panel = "#C9DDD0"\n'
        'foreground = "#102016"\n'
        'muted = "#557060"\n'
        'primary = "#15803D"\n'
        'secondary = "#166534"\n'
        'accent = "#0D9488"\n'
        'error = "#DC2626"\n'
        'future_ratatui_hint = "ignored"\n'
    )
    entry = load_theme_file(path)
    assert entry.description == "Daytime green"
    assert entry.theme.dark is False
    assert entry.theme.background == "#F4F8F5"
    assert entry.theme.variables["text-muted"] == "#557060"


def test_custom_theme_appears_first_and_can_override_shipped_name(tmp_path):
    (tmp_path / "receiver.toml").write_text('primary = "#FF00AA"\n')
    (tmp_path / "amber.toml").write_text('primary = "#FFAA00"\n')
    entries, warnings = all_themes(tmp_path)
    assert warnings == []
    assert [e.name for e in entries[:2]] == ["amber", "receiver"]
    assert entries[1].group == "custom"
    assert entries[1].theme.primary == "#FF00AA"
    # Overridden name is not duplicated.
    assert [e.name for e in entries].count("receiver") == 1


@pytest.mark.parametrize(
    "content",
    [
        'background = "#000000"\n',  # missing primary
        'primary = "not-a-color"\n',
        'primary = "#112233"\ndark = "yes"\n',
        'primary = "#112233"\naccent = ""\n',
        "not valid toml ===\n",
    ],
)
def test_broken_custom_theme_files_are_skipped_with_a_warning(tmp_path, content):
    (tmp_path / "broken.toml").write_text(content)
    (tmp_path / "good.toml").write_text('primary = "#4ADE80"\n')
    entries, warnings = load_custom_themes(tmp_path)
    assert [e.name for e in entries] == ["good"]
    assert len(warnings) == 1
    assert "broken.toml" in warnings[0]


@pytest.mark.parametrize(
    "name", ["receiver", "shortwave", "gruvbox", "solarized-light", "ansi-dark"]
)
def test_exported_toml_round_trips_as_a_valid_custom_theme(tmp_path, name):
    entry = resolve_theme(name, tmp_path)
    assert entry is not None
    exported = export_toml(entry)
    path = tmp_path / f"copy-{name}.toml"
    path.write_text(exported)
    reloaded = load_theme_file(path)
    assert reloaded.theme.primary == entry.theme.primary
    assert reloaded.theme.dark == entry.theme.dark
    assert reloaded.theme.ansi == entry.theme.ansi
