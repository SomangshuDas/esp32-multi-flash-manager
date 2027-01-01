"""
Tests for three small, hardware-free utility modules:
app/utilities/sound_player.py, app/utilities/chip_detect.py and
app/device_manager/port_scanner.py.
"""

from __future__ import annotations

import builtins
import sys
import types
from types import SimpleNamespace

import pytest

from app.device_manager import port_scanner
from app.utilities import chip_detect, sound_player
from app.utilities.constants import (
    DEFAULT_ENABLED_SOUND_EVENTS,
    SETTINGS_KEY_SOUND_EVENT_ENABLED_PREFIX,
    SETTINGS_KEY_SOUND_EVENT_PATH_PREFIX,
    SETTINGS_KEY_SOUNDS_ENABLED,
    SUPPORTED_CHIPS,
)


# ----------------------------------------------------------------------
# sound_player
# ----------------------------------------------------------------------
@pytest.fixture
def beeps(monkeypatch):
    calls = []
    monkeypatch.setattr(sound_player.QApplication, "beep", staticmethod(lambda: calls.append(1)))
    return calls


@pytest.fixture
def fake_effect(monkeypatch):
    """Install a fake PySide6.QtMultimedia.QSoundEffect."""
    state = SimpleNamespace(played=[], fail=False)

    class FakeEffect:
        def setSource(self, url):
            state.played.append(url.toLocalFile())

        def setVolume(self, volume):
            pass

        def play(self):
            if state.fail:
                raise RuntimeError("audio device missing")

    module = types.ModuleType("PySide6.QtMultimedia")
    module.QSoundEffect = FakeEffect
    monkeypatch.setitem(sys.modules, "PySide6.QtMultimedia", module)
    monkeypatch.setattr(sound_player, "_active_effect", None)
    return state


def test_play_file_success_keeps_reference(qapp, fake_effect):
    assert sound_player._play_file("/tmp/a.wav") is True
    assert fake_effect.played == ["/tmp/a.wav"]
    assert sound_player._active_effect is not None


def test_play_file_failure_returns_false(qapp, fake_effect):
    fake_effect.fail = True
    assert sound_player._play_file("/tmp/a.wav") is False


def test_play_file_without_qtmultimedia(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "PySide6.QtMultimedia":
            raise ImportError("no multimedia")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "PySide6.QtMultimedia", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert sound_player._play_file("/x.wav") is False


def test_preview_beeps_on_blank_or_failed_path(qapp, fake_effect, beeps):
    sound_player.play_preview_sound("")
    assert len(beeps) == 1
    fake_effect.fail = True
    sound_player.play_preview_sound("/bad.wav")
    assert len(beeps) == 2


def test_preview_plays_file_without_beep(qapp, fake_effect, beeps):
    sound_player.play_preview_sound("/ok.wav")
    assert fake_effect.played == ["/ok.wav"] and beeps == []


class _FakeSettings:
    def __init__(self, values):
        self.values = values

    def value(self, key, default=None, type=None):
        return self.values.get(key, default)


def _use_settings(monkeypatch, values):
    monkeypatch.setattr(sound_player, "get_settings", lambda: _FakeSettings(values))


def test_event_sound_globally_disabled(qapp, monkeypatch, beeps, fake_effect):
    _use_settings(monkeypatch, {SETTINGS_KEY_SOUNDS_ENABLED: False})
    sound_player.play_event_sound("anything")
    assert beeps == [] and fake_effect.played == []


def test_event_sound_event_disabled(qapp, monkeypatch, beeps, fake_effect):
    _use_settings(monkeypatch, {
        SETTINGS_KEY_SOUNDS_ENABLED: True,
        f"{SETTINGS_KEY_SOUND_EVENT_ENABLED_PREFIX}evt": False,
    })
    sound_player.play_event_sound("evt")
    assert beeps == [] and fake_effect.played == []


def test_event_sound_without_path_beeps(qapp, monkeypatch, beeps, fake_effect):
    _use_settings(monkeypatch, {
        SETTINGS_KEY_SOUNDS_ENABLED: True,
        f"{SETTINGS_KEY_SOUND_EVENT_ENABLED_PREFIX}evt": True,
    })
    sound_player.play_event_sound("evt")
    assert len(beeps) == 1


def test_event_sound_plays_configured_file(qapp, monkeypatch, beeps, fake_effect):
    _use_settings(monkeypatch, {
        SETTINGS_KEY_SOUNDS_ENABLED: True,
        f"{SETTINGS_KEY_SOUND_EVENT_ENABLED_PREFIX}evt": True,
        f"{SETTINGS_KEY_SOUND_EVENT_PATH_PREFIX}evt": "/chime.wav",
    })
    sound_player.play_event_sound("evt")
    assert fake_effect.played == ["/chime.wav"] and beeps == []


def test_event_sound_uses_default_enabled_set(qapp, monkeypatch, beeps, fake_effect):
    if not DEFAULT_ENABLED_SOUND_EVENTS:
        pytest.skip("no default-enabled sound events defined")
    event = next(iter(DEFAULT_ENABLED_SOUND_EVENTS))
    _use_settings(monkeypatch, {SETTINGS_KEY_SOUNDS_ENABLED: True})
    sound_player.play_event_sound(event)
    assert len(beeps) == 1  # enabled by default, no path configured -> beep


def test_event_sound_never_raises(monkeypatch):
    def boom():
        raise RuntimeError("settings exploded")

    monkeypatch.setattr(sound_player, "get_settings", boom)
    sound_player.play_event_sound("evt")


# ----------------------------------------------------------------------
# chip_detect
# ----------------------------------------------------------------------
def test_detect_supported_chips_from_real_esptool():
    result = chip_detect.detect_supported_chips()
    assert result.dynamic is True and result.error is None
    assert result.chips[0] == chip_detect.AUTO_CHIP
    assert "esp32" in result.chips


def test_detect_supported_chips_tolerates_missing_version(monkeypatch):
    targets = types.ModuleType("esptool.targets")
    targets.CHIP_LIST = ["esp32s3", "esp32"]
    pkg = types.ModuleType("esptool")  # deliberately has no __version__
    pkg.targets = targets
    monkeypatch.setitem(sys.modules, "esptool", pkg)
    monkeypatch.setitem(sys.modules, "esptool.targets", targets)
    result = chip_detect.detect_supported_chips()
    assert result.chips == [chip_detect.AUTO_CHIP, "esp32", "esp32s3"]
    assert result.esptool_version is None and result.dynamic


def test_detect_supported_chips_falls_back_when_esptool_broken(monkeypatch):
    broken = types.ModuleType("esptool.targets")  # no CHIP_LIST -> ImportError
    monkeypatch.setitem(sys.modules, "esptool.targets", broken)
    result = chip_detect.detect_supported_chips()
    assert result.dynamic is False and result.error
    assert result.chips == list(SUPPORTED_CHIPS)


def test_find_unsupported_chips():
    devices = [
        SimpleNamespace(name="a", chip_type="esp32"),
        SimpleNamespace(name="b", chip_type="auto"),
        SimpleNamespace(name="c", chip_type=""),
        SimpleNamespace(name="d", chip_type="esp9000"),
        SimpleNamespace(name="e"),
    ]
    assert chip_detect.find_unsupported_chips(devices, ["auto", "esp32"]) == {"d": "esp9000"}


# ----------------------------------------------------------------------
# port_scanner
# ----------------------------------------------------------------------
def test_port_info_vid_pid_and_bridge_name():
    known_vid, known_pid = next(iter(port_scanner._KNOWN_BRIDGES))
    known = port_scanner.PortInfo("COM1", "d", known_vid, known_pid, None)
    assert known.vid_pid_str == f"{known_vid:04X}:{known_pid:04X}"
    assert known.bridge_name == port_scanner._KNOWN_BRIDGES[(known_vid, known_pid)]

    generic = port_scanner.PortInfo("COM2", "d", 0xFFFF, 0xFFFF, None)
    assert generic.bridge_name == "Generic USB-Serial"

    missing = port_scanner.PortInfo("COM3", "d", None, None, None)
    assert missing.vid_pid_str == "-" and missing.bridge_name == "Unknown"


def test_list_available_ports_maps_pyserial_entries(monkeypatch):
    fake = [
        SimpleNamespace(device="COM5", description=None, vid=0x10C4, pid=0xEA60, serial_number="S1"),
        SimpleNamespace(device="COM6", description="Bridge", vid=None, pid=None, serial_number=None),
    ]
    monkeypatch.setattr(port_scanner.list_ports, "comports", lambda: fake)
    ports = port_scanner.list_available_ports()
    assert [p.device for p in ports] == ["COM5", "COM6"]
    assert ports[0].description == "" and ports[0].serial_number == "S1"
    assert port_scanner.get_port_device_names() == {"COM5", "COM6"}


def test_list_available_ports_never_raises(monkeypatch):
    def boom():
        raise OSError("enumeration failed")

    monkeypatch.setattr(port_scanner.list_ports, "comports", boom)
    assert port_scanner.list_available_ports() == []
    assert port_scanner.get_port_device_names() == set()
