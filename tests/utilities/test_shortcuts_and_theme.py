"""Tests for app/utilities/shortcuts.py and the theme-resolution helpers in app/ui/theme.py."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt

from app.ui import theme
from app.utilities import shortcuts
from app.utilities.constants import DEFAULT_SHORTCUTS, THEME_DARK, THEME_LIGHT, THEME_SYSTEM


# ----------------------------------------------------------------------
# shortcuts
# ----------------------------------------------------------------------
def test_defaults_when_nothing_saved():
    assert shortcuts.get_shortcuts() == DEFAULT_SHORTCUTS


def test_save_only_persists_differences_and_ignores_unknown_ids():
    action = next(iter(DEFAULT_SHORTCUTS))
    mapping = dict(DEFAULT_SHORTCUTS)
    mapping[action] = "Ctrl+Alt+Shift+9"
    mapping["not_a_real_action"] = "Ctrl+Q"
    shortcuts.save_shortcuts(mapping)

    merged = shortcuts.get_shortcuts()
    assert merged[action] == "Ctrl+Alt+Shift+9"
    assert "not_a_real_action" not in merged
    assert {k: v for k, v in merged.items() if k != action} == {
        k: v for k, v in DEFAULT_SHORTCUTS.items() if k != action
    }


def test_get_shortcuts_ignores_overrides_for_unknown_actions():
    from app.utilities.app_settings import get_settings
    from app.utilities.constants import SETTINGS_KEY_CUSTOM_SHORTCUTS

    get_settings().setValue(SETTINGS_KEY_CUSTOM_SHORTCUTS, {"ghost": "Ctrl+G"})
    assert "ghost" not in shortcuts.get_shortcuts()


def test_reset_clears_overrides():
    action = next(iter(DEFAULT_SHORTCUTS))
    shortcuts.save_shortcuts({**DEFAULT_SHORTCUTS, action: "Ctrl+Alt+Shift+8"})
    assert shortcuts.reset_shortcuts() == DEFAULT_SHORTCUTS
    assert shortcuts.get_shortcuts() == DEFAULT_SHORTCUTS


def test_normalize_key_sequence():
    assert shortcuts.normalize_key_sequence("") == ""
    assert shortcuts.normalize_key_sequence("   ") == ""
    assert shortcuts.normalize_key_sequence(None) == ""
    assert shortcuts.normalize_key_sequence("ctrl+n") == shortcuts.normalize_key_sequence("Ctrl+N")


def test_find_duplicates_detects_case_insensitive_conflicts():
    dupes = shortcuts.find_duplicates({"a": "ctrl+n", "b": "Ctrl+N", "c": "Ctrl+M", "d": "", "e": ""})
    assert list(dupes.values()) == [["a", "b"]]
    assert shortcuts.find_duplicates({"a": "Ctrl+A", "b": "Ctrl+B"}) == {}


# ----------------------------------------------------------------------
# theme resolution
# ----------------------------------------------------------------------
class _Hints:
    def __init__(self, scheme):
        self._scheme = scheme

    def colorScheme(self):  # noqa: N802
        return self._scheme


@pytest.mark.parametrize(
    "scheme,expected",
    [
        (Qt.ColorScheme.Light, False),
        (Qt.ColorScheme.Dark, True),
        (Qt.ColorScheme.Unknown, True),
    ],
)
def test_system_prefers_dark(qapp, monkeypatch, scheme, expected):
    from PySide6.QtGui import QGuiApplication

    monkeypatch.setattr(QGuiApplication, "styleHints", staticmethod(lambda: _Hints(scheme)))
    assert theme.system_prefers_dark() is expected


def test_system_prefers_dark_without_app(monkeypatch):
    from PySide6.QtGui import QGuiApplication

    monkeypatch.setattr(QGuiApplication, "instance", staticmethod(lambda: None))
    assert theme.system_prefers_dark() is True


def test_system_prefers_dark_defaults_to_dark_on_error(qapp, monkeypatch):
    from PySide6.QtGui import QGuiApplication

    def boom():
        raise RuntimeError("no platform theme")

    monkeypatch.setattr(QGuiApplication, "styleHints", staticmethod(boom))
    assert theme.system_prefers_dark() is True


def test_resolve_theme(monkeypatch):
    assert theme.resolve_theme(THEME_LIGHT) == THEME_LIGHT
    assert theme.resolve_theme(THEME_DARK) == THEME_DARK
    assert theme.resolve_theme("anything-else") == THEME_DARK
    monkeypatch.setattr(theme, "system_prefers_dark", lambda: False)
    assert theme.resolve_theme(THEME_SYSTEM) == THEME_LIGHT
    monkeypatch.setattr(theme, "system_prefers_dark", lambda: True)
    assert theme.resolve_theme(THEME_SYSTEM) == THEME_DARK
