"""
Gap-closing tests for app/firmware_manager/profiles.py (apply/capture,
list/save/delete/import/export, corrupt files) and the FirmwareEntry
helpers in app/models/firmware_model.py.
"""

from __future__ import annotations

import json

import pytest

from app.firmware_manager import profiles as prof
from app.models.device_model import DeviceConfig
from app.models.firmware_model import FirmwareEntry


def _device_with_fw(tmp_path) -> DeviceConfig:
    fw = tmp_path / "app.bin"
    fw.write_bytes(b"\x07" * 64)
    device = DeviceConfig(
        name="D", com_port="COM1", chip_type="esp32s3", baud_rate=460800,
        flash_mode="dio", flash_frequency="80m", flash_size="8MB", erase_before_upload=True,
    )
    device.add_firmware(FirmwareEntry(file_path=str(fw), address="0x10000"))
    return device


def test_profile_capture_apply_round_trip(tmp_path):
    source = _device_with_fw(tmp_path)
    profile = prof.FirmwareProfile.from_device("Prod", source)
    assert profile.name == "Prod" and profile.chip_type == "esp32s3"

    target = DeviceConfig(name="T", com_port="COM2")
    profile.apply_to_device(target)
    assert target.chip_type == "esp32s3" and target.baud_rate == 460800
    assert target.flash_mode == "dio" and target.flash_frequency == "80m"
    assert target.flash_size == "8MB" and target.erase_before_upload is True
    assert len(target.firmware) == 1
    assert target.firmware[0].file_size == 64  # refreshed from disk
    assert target.firmware[0].id != source.firmware[0].id  # duplicated, not shared


def test_profile_dict_round_trip_and_defaults(tmp_path):
    profile = prof.FirmwareProfile.from_device("X", _device_with_fw(tmp_path))
    clone = prof.FirmwareProfile.from_dict(profile.to_dict())
    assert clone.to_dict() == profile.to_dict()
    assert prof.FirmwareProfile.from_dict({}).name == "Unnamed Profile"


def test_save_list_delete_profiles(tmp_path):
    assert prof.list_profiles() == []
    prof.save_profile(prof.FirmwareProfile.from_device("Beta", _device_with_fw(tmp_path)))
    prof.save_profile(prof.FirmwareProfile.from_device("Alpha", _device_with_fw(tmp_path)))
    assert sorted(p.name for p in prof.list_profiles()) == ["Alpha", "Beta"]
    prof.delete_profile("Alpha")
    prof.delete_profile("never-existed")
    assert [p.name for p in prof.list_profiles()] == ["Beta"]


def test_list_profiles_skips_corrupt_files(tmp_path):
    prof.save_profile(prof.FirmwareProfile.from_device("Good", _device_with_fw(tmp_path)))
    (prof._profiles_dir() / "broken.json").write_text("{ nope", encoding="utf-8")
    assert [p.name for p in prof.list_profiles()] == ["Good"]


def test_export_and_import_profile(tmp_path):
    profile = prof.FirmwareProfile.from_device("Shared", _device_with_fw(tmp_path))
    dest = tmp_path / "usb" / "shared.json"
    dest.parent.mkdir()
    prof.export_profile_to_file(profile, dest)
    assert prof.import_profile_from_file(dest).name == "Shared"
    assert prof.list_profiles() == []  # import never installs it


def test_import_profile_rejects_non_object_and_bad_json(tmp_path):
    not_object = tmp_path / "list.json"
    not_object.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError):
        prof.import_profile_from_file(not_object)

    bad = tmp_path / "bad.json"
    bad.write_text("{ nope", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        prof.import_profile_from_file(bad)

    with pytest.raises(OSError):
        prof.import_profile_from_file(tmp_path / "missing.json")


# ----------------------------------------------------------------------
# FirmwareEntry
# ----------------------------------------------------------------------
def test_entry_display_helpers(tmp_path):
    empty = FirmwareEntry()
    assert empty.file_name == "(no file)" and empty.display_size == "-"
    entry = FirmwareEntry(file_path=str(tmp_path / "x.bin"))
    entry.file_size = 2048
    assert entry.file_name == "x.bin" and entry.display_size == "2.0 KB"


def test_refresh_detects_missing_and_changed_files(tmp_path):
    fw = tmp_path / "x.bin"
    entry = FirmwareEntry(file_path=str(fw))
    entry.refresh()
    assert entry.missing is True and entry.md5 == "" and entry.file_size == 0

    fw.write_bytes(b"a")
    entry.refresh()
    assert entry.missing is False and entry.md5 and not entry.md5_changed

    fw.write_bytes(b"b")
    entry.refresh()
    assert entry.md5_changed is True

    entry.refresh()
    assert entry.md5_changed is False


def test_refresh_handles_oserror_while_hashing(tmp_path, monkeypatch):
    fw = tmp_path / "x.bin"
    fw.write_bytes(b"a")
    entry = FirmwareEntry(file_path=str(fw))

    def boom(path):
        raise OSError("vanished")

    monkeypatch.setattr("app.models.firmware_model.compute_md5", boom)
    entry.refresh()
    assert entry.missing is True and entry.file_size == 0
