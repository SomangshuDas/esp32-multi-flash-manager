"""
Gap-closing tests for small utility modules: AppSettings persistence and
typed getters (garbage / NaN / out-of-range values), helpers (sizes,
hidden-file attribute on Windows, shlex parse errors), key_vault failure
paths and telemetry truncation / clear failure handling.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtCore import QByteArray

import app.utilities.app_settings as settings_mod
import app.utilities.telemetry as telemetry_mod
from app.utilities import constants as C
from app.utilities import helpers, key_vault
from app.utilities.app_settings import AppSettings, get_settings


# ----------------------------------------------------------------------
# Typed getters: garbage -> default, out-of-range -> clamped
# ----------------------------------------------------------------------
GETTERS = [
    ("get_flash_stall_timeout_seconds", C.SETTINGS_KEY_FLASH_STALL_TIMEOUT_SECONDS,
     C.FLASH_STALL_TIMEOUT_SECONDS, C.FLASH_STALL_TIMEOUT_MIN_SECONDS, C.FLASH_STALL_TIMEOUT_MAX_SECONDS),
    ("get_provision_stall_timeout_seconds", C.SETTINGS_KEY_PROVISION_STALL_TIMEOUT_SECONDS,
     C.PROVISION_STALL_TIMEOUT_SECONDS, C.PROVISION_STALL_TIMEOUT_MIN_SECONDS, C.PROVISION_STALL_TIMEOUT_MAX_SECONDS),
    ("get_max_parallel_flashes", C.SETTINGS_KEY_MAX_PARALLEL_FLASHES,
     C.MAX_PARALLEL_FLASHES, C.MAX_PARALLEL_FLASHES_MIN, C.MAX_PARALLEL_FLASHES_MAX),
    ("get_max_parallel_provisions", C.SETTINGS_KEY_MAX_PARALLEL_PROVISIONS,
     C.MAX_PARALLEL_PROVISIONS, C.MAX_PARALLEL_PROVISIONS_MIN, C.MAX_PARALLEL_PROVISIONS_MAX),
    ("get_port_scan_interval_ms", C.SETTINGS_KEY_PORT_SCAN_INTERVAL_MS,
     C.PORT_SCAN_INTERVAL_MS, C.PORT_SCAN_INTERVAL_MS_MIN, C.PORT_SCAN_INTERVAL_MS_MAX),
    ("get_live_log_max_lines", C.SETTINGS_KEY_LIVE_LOG_MAX_LINES,
     C.LIVE_LOG_MAX_LINES, C.LIVE_LOG_MAX_LINES_MIN, C.LIVE_LOG_MAX_LINES_MAX),
    ("get_project_lock_stale_seconds", C.SETTINGS_KEY_PROJECT_LOCK_STALE_SECONDS,
     C.PROJECT_LOCK_STALE_SECONDS, C.PROJECT_LOCK_STALE_SECONDS_MIN, C.PROJECT_LOCK_STALE_SECONDS_MAX),
    ("get_undo_stack_depth", C.SETTINGS_KEY_UNDO_STACK_DEPTH,
     C.UNDO_STACK_DEPTH, C.UNDO_STACK_DEPTH_MIN, C.UNDO_STACK_DEPTH_MAX),
]


@pytest.mark.parametrize("getter,key,default,lo,hi", GETTERS, ids=[g[0] for g in GETTERS])
class TestTypedGetters:
    def test_unset_returns_default(self, getter, key, default, lo, hi):
        assert getattr(settings_mod, getter)() == max(lo, min(hi, default))

    def test_garbage_returns_default(self, getter, key, default, lo, hi):
        get_settings().setValue(key, "not-a-number")
        assert getattr(settings_mod, getter)() == default

    def test_none_like_garbage_returns_default(self, getter, key, default, lo, hi):
        get_settings().setValue(key, [1, 2])
        assert getattr(settings_mod, getter)() == default

    def test_below_range_is_clamped(self, getter, key, default, lo, hi):
        get_settings().setValue(key, lo - 1000)
        assert getattr(settings_mod, getter)() == lo

    def test_above_range_is_clamped(self, getter, key, default, lo, hi):
        get_settings().setValue(key, hi + 1000)
        assert getattr(settings_mod, getter)() == hi


@pytest.mark.parametrize(
    "getter,key,default",
    [
        ("get_flash_stall_timeout_seconds", C.SETTINGS_KEY_FLASH_STALL_TIMEOUT_SECONDS,
         C.FLASH_STALL_TIMEOUT_SECONDS),
        ("get_provision_stall_timeout_seconds", C.SETTINGS_KEY_PROVISION_STALL_TIMEOUT_SECONDS,
         C.PROVISION_STALL_TIMEOUT_SECONDS),
    ],
)
def test_nan_timeouts_fall_back_to_default(getter, key, default):
    get_settings().setValue(key, float("nan"))
    assert getattr(settings_mod, getter)() == default


# ----------------------------------------------------------------------
# AppSettings persistence
# ----------------------------------------------------------------------
def test_settings_round_trip_through_disk_including_qbytearray():
    settings = get_settings()
    settings.setValue("name", "value")
    settings.setValue("geometry", QByteArray(b"\x00\x01\x02"))
    reloaded = AppSettings()
    assert reloaded.value("name") == "value"
    assert bytes(reloaded.value("geometry")) == b"\x00\x01\x02"


def test_remove_deletes_key():
    settings = get_settings()
    settings.setValue("k", 1)
    settings.remove("k")
    settings.remove("never-existed")
    assert AppSettings().value("k", "gone") == "gone"


@pytest.mark.parametrize("content", ["{ not json", "[1, 2, 3]", "\"just a string\""])
def test_corrupt_or_wrong_shape_settings_file_falls_back_to_empty(content):
    path = get_settings()._path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    assert AppSettings()._data == {}


@pytest.mark.parametrize(
    "stored,type_,expected",
    [
        ("yes", bool, True),
        ("1", bool, True),
        ("no", bool, False),
        (True, bool, True),
        ("12", int, 12),
        (3, float, 3.0),
    ],
)
def test_value_type_coercion(stored, type_, expected):
    settings = get_settings()
    settings.setValue("typed", stored)
    result = settings.value("typed", None, type=type_)
    assert result == expected and isinstance(result, type_)


def test_value_type_coercion_failure_returns_default():
    settings = get_settings()
    settings.setValue("typed", "abc")
    assert settings.value("typed", 99, type=int) == 99


def test_save_failure_is_swallowed(monkeypatch):
    settings = get_settings()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(settings_mod.os, "replace", boom)
    settings.setValue("x", 1)  # must not raise
    assert settings.value("x") == 1


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
def test_human_readable_size_scales_up_to_terabytes():
    assert helpers.human_readable_size(512) == "512 B"
    assert helpers.human_readable_size(2048) == "2.0 KB"
    assert helpers.human_readable_size(5 * 1024**3) == "5.0 GB"
    assert helpers.human_readable_size(3 * 1024**4) == "3.0 TB"


def test_validate_extra_args_reports_unbalanced_quotes():
    message = helpers.validate_extra_esptool_args('--flag "unterminated')
    assert message and "Could not parse" in message


def test_validate_extra_args_whitespace_only_is_ok():
    assert helpers.validate_extra_esptool_args("   ") is None


def test_mark_and_clear_hidden_are_noops_off_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(helpers.sys, "platform", "linux")
    helpers.mark_file_hidden(tmp_path / "x")
    helpers.clear_file_hidden(tmp_path / "x")


def test_mark_and_clear_hidden_call_win32_api(monkeypatch, tmp_path):
    calls = []
    fake_ctypes = types.SimpleNamespace(
        windll=types.SimpleNamespace(
            kernel32=types.SimpleNamespace(SetFileAttributesW=lambda p, a: calls.append((p, a)))
        )
    )
    monkeypatch.setattr(helpers.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)
    helpers.mark_file_hidden(tmp_path / "f")
    helpers.clear_file_hidden(tmp_path / "f")
    assert [a for _, a in calls] == [0x02, 0x80]


def test_mark_and_clear_hidden_swallow_win32_errors(monkeypatch, tmp_path):
    def boom(p, a):
        raise OSError("unsupported filesystem")

    fake_ctypes = types.SimpleNamespace(
        windll=types.SimpleNamespace(kernel32=types.SimpleNamespace(SetFileAttributesW=boom))
    )
    monkeypatch.setattr(helpers.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)
    helpers.mark_file_hidden(tmp_path / "f")
    helpers.clear_file_hidden(tmp_path / "f")


# ----------------------------------------------------------------------
# key_vault failure paths
# ----------------------------------------------------------------------
def _install_keyring(monkeypatch, **funcs):
    module = types.ModuleType("keyring")
    for name, func in funcs.items():
        setattr(module, name, func)
    monkeypatch.setitem(sys.modules, "keyring", module)


def test_store_key_file_backend_failure_returns_false(monkeypatch, tmp_path):
    key = tmp_path / "k.bin"
    key.write_bytes(b"secret")

    def boom(*a):
        raise RuntimeError("backend locked")

    _install_keyring(monkeypatch, set_password=boom)
    assert key_vault.store_key_file(str(key)) is False


def test_retrieve_key_file_backend_failure_returns_none(monkeypatch, tmp_path):
    def boom(*a):
        raise RuntimeError("backend locked")

    _install_keyring(monkeypatch, get_password=boom)
    assert key_vault.retrieve_key_file(str(tmp_path / "k.bin")) is None


def test_delete_key_file_without_keyring_returns_false(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "keyring", None)  # makes `import keyring` raise ImportError
    assert key_vault.delete_key_file(str(tmp_path / "k.bin")) is False


# ----------------------------------------------------------------------
# telemetry: truncation and clear failure
# ----------------------------------------------------------------------
@pytest.fixture
def telemetry_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry_mod, "get_app_data_dir", lambda: tmp_path)
    return tmp_path


def test_truncate_drops_oldest_half_of_oversized_file(telemetry_dir, monkeypatch):
    path = telemetry_dir / "t.log"
    path.write_text("\n".join(f"line{i}" for i in range(10)) + "\n", encoding="utf-8")
    monkeypatch.setattr(telemetry_mod, "_MAX_TELEMETRY_FILE_BYTES", 1)
    telemetry_mod._truncate_if_needed(path)
    assert path.read_text(encoding="utf-8").splitlines() == [f"line{i}" for i in range(5, 10)]


def test_truncate_leaves_small_or_missing_file_alone(telemetry_dir):
    path = telemetry_dir / "t.log"
    telemetry_mod._truncate_if_needed(path)  # missing
    path.write_text("a\nb\n", encoding="utf-8")
    telemetry_mod._truncate_if_needed(path)
    assert path.read_text(encoding="utf-8") == "a\nb\n"


def test_truncate_tolerates_read_errors(telemetry_dir, monkeypatch):
    path = telemetry_dir / "t.log"
    path.write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(telemetry_mod, "_MAX_TELEMETRY_FILE_BYTES", 1)

    def boom(self, *a, **k):
        raise OSError("io")

    monkeypatch.setattr(Path, "read_text", boom)
    telemetry_mod._truncate_if_needed(path)  # logged, not raised


def test_record_event_write_failure_is_swallowed(telemetry_dir, monkeypatch):
    get_settings().setValue(C.SETTINGS_KEY_TELEMETRY_ENABLED, True)

    def boom(self, *a, **k):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(Path, "open", boom)
    event = next(iter(telemetry_mod.TelemetryEvent))
    telemetry_mod.record_event(event, {"k": "v"})  # must not raise


def test_clear_local_telemetry_failure_is_swallowed(telemetry_dir, monkeypatch):
    (telemetry_dir / C.TELEMETRY_LOG_FILENAME).write_text("x", encoding="utf-8")

    def boom(self, *a, **k):
        raise OSError("busy")

    monkeypatch.setattr(Path, "unlink", boom)
    telemetry_mod.clear_local_telemetry()  # must not raise
