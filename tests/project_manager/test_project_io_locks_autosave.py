"""
Gap-closing tests for app/project_manager/project_io.py: firmware path
relativize/absolutize edge cases, the advisory project-lock sidecar
(holder/pid/stale logic), the crash-recovery autosave slot, and
ProjectController's lock-warning / recovery wiring.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.controllers.project_controller import ProjectController
from app.models.device_model import DeviceConfig
from app.models.firmware_model import FirmwareEntry
from app.models.project_model import ProjectModel
from app.project_manager import project_io as pio


def _project_with_firmware(fw_path: str) -> ProjectModel:
    project = ProjectModel(project_name="P")
    device = DeviceConfig(name="D", com_port="COM1")
    device.add_firmware(FirmwareEntry(file_path=fw_path, address="0x10000"))
    project.add_device(device)
    return project


# ----------------------------------------------------------------------
# relativize / absolutize
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "data",
    [
        {},
        {"devices": "nope"},
        {"devices": ["not-a-dict"]},
        {"devices": [{"firmware": "nope"}]},
        {"devices": [{"firmware": ["not-a-dict"]}]},
        {"devices": [{"firmware": [{"file_path": ""}]}]},
        {"devices": [{"firmware": [{"file_path": 123}]}]},
    ],
)
def test_relativize_and_absolutize_tolerate_odd_shapes(data, tmp_path):
    import copy

    assert pio._relativize_firmware_paths(copy.deepcopy(data), tmp_path) == data
    assert pio._absolutize_firmware_paths(copy.deepcopy(data), tmp_path) == data


def test_relativize_leaves_already_relative_paths_alone(tmp_path):
    data = {"devices": [{"firmware": [{"file_path": "sub/app.bin"}]}]}
    assert pio._relativize_firmware_paths(data, tmp_path)["devices"][0]["firmware"][0]["file_path"] == "sub/app.bin"


def test_relativize_keeps_absolute_path_when_no_relative_form_exists(tmp_path, monkeypatch):
    def no_relpath(path, start):
        raise ValueError("different drive")

    monkeypatch.setattr(pio.os.path, "relpath", no_relpath)
    absolute = str(tmp_path / "app.bin")
    data = {"devices": [{"firmware": [{"file_path": absolute}]}]}
    assert pio._relativize_firmware_paths(data, tmp_path)["devices"][0]["firmware"][0]["file_path"] == absolute


def test_absolutize_resolves_relative_and_keeps_absolute(tmp_path):
    absolute = str((tmp_path / "abs.bin").resolve())
    data = {"devices": [{"firmware": [{"file_path": "rel/app.bin"}, {"file_path": absolute}]}]}
    entries = pio._absolutize_firmware_paths(data, tmp_path)["devices"][0]["firmware"]
    assert entries[0]["file_path"] == str((tmp_path / "rel" / "app.bin").resolve())
    assert entries[1]["file_path"] == absolute


# ----------------------------------------------------------------------
# lock helpers
# ----------------------------------------------------------------------
def test_lock_path_is_hidden_dotfile_next_to_project(tmp_path):
    lock = pio._lock_path_for(str(tmp_path / "proj.emfm"))
    assert lock.parent == tmp_path and lock.name.startswith(".proj.emfm")


def test_current_holder_survives_getpass_failure(monkeypatch):
    def boom():
        raise OSError("no tty")

    monkeypatch.setattr(pio.getpass, "getuser", boom)
    assert pio._current_holder().startswith("unknown@")


def test_pid_is_running_variants(monkeypatch):
    assert pio._pid_is_running(0) is False
    assert pio._pid_is_running(-5) is False
    assert pio._pid_is_running(os.getpid()) is True

    def raiser(exc):
        def _kill(pid, sig):
            raise exc

        return _kill

    monkeypatch.setattr(pio.os, "kill", raiser(ProcessLookupError()))
    assert pio._pid_is_running(4242) is False
    monkeypatch.setattr(pio.os, "kill", raiser(PermissionError()))
    assert pio._pid_is_running(4242) is True
    monkeypatch.setattr(pio.os, "kill", raiser(OSError()))
    assert pio._pid_is_running(4242) is False


def test_read_project_lock_missing_and_corrupt(tmp_path):
    project = str(tmp_path / "p.emfm")
    assert pio.read_project_lock(project) is None
    pio._lock_path_for(project).write_text("{ nope", encoding="utf-8")
    assert pio.read_project_lock(project) is None
    pio._lock_path_for(project).write_text(json.dumps({"pid": "abc"}), encoding="utf-8")
    assert pio.read_project_lock(project) is None


def _info(holder, pid, acquired_at, tmp_path):
    return pio.ProjectLockInfo(holder=holder, pid=pid, acquired_at=acquired_at, lock_path=tmp_path / "x")


def test_lock_staleness_rules(tmp_path):
    now = datetime.now().astimezone()
    assert pio._lock_is_stale(_info("a@b", 1, "not-a-date", tmp_path)) is True

    ancient = (now - timedelta(days=3650)).isoformat()
    assert pio._lock_is_stale(_info("a@b", 1, ancient, tmp_path)) is True

    fresh = now.isoformat()
    # Fresh lock from ANOTHER host: only age can mark it stale.
    assert pio._lock_is_stale(_info("someone@elsewhere", 1, fresh, tmp_path)) is False
    # Fresh lock from this host whose process is alive: not stale.
    assert pio._lock_is_stale(_info(pio._current_holder(), os.getpid(), fresh, tmp_path)) is False
    # Fresh lock from this host whose process is gone: stale.
    assert pio._lock_is_stale(_info(pio._current_holder(), 0, fresh, tmp_path)) is True


# ----------------------------------------------------------------------
# acquire / release
# ----------------------------------------------------------------------
def test_acquire_then_release_round_trip(tmp_path):
    project = str(tmp_path / "p.emfm")
    info = pio.acquire_project_lock(project)
    assert info is not None and info.lock_path.is_file()
    # Re-acquiring our own lock returns the existing one.
    again = pio.acquire_project_lock(project)
    assert again.pid == os.getpid()
    pio.release_project_lock(project)
    assert not info.lock_path.exists()
    pio.release_project_lock(project)  # releasing twice is harmless


def test_acquire_blocked_by_live_foreign_lock(tmp_path):
    project = str(tmp_path / "p.emfm")
    pio._lock_path_for(project).write_text(
        json.dumps({
            "holder": "coworker@otherpc", "pid": 1,
            "acquired_at": datetime.now().astimezone().isoformat(),
        }),
        encoding="utf-8",
    )
    with pytest.raises(pio.ProjectLockError, match="coworker@otherpc"):
        pio.acquire_project_lock(project)


def test_acquire_takes_over_stale_foreign_lock(tmp_path):
    project = str(tmp_path / "p.emfm")
    pio._lock_path_for(project).write_text(
        json.dumps({"holder": "coworker@otherpc", "pid": 1, "acquired_at": "1999-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    info = pio.acquire_project_lock(project)
    assert info.holder == pio._current_holder()


def test_release_never_removes_someone_elses_lock(tmp_path):
    project = str(tmp_path / "p.emfm")
    lock = pio._lock_path_for(project)
    lock.write_text(
        json.dumps({"holder": "coworker@otherpc", "pid": 1, "acquired_at": datetime.now().astimezone().isoformat()}),
        encoding="utf-8",
    )
    pio.release_project_lock(project)
    assert lock.exists()


def test_acquire_tolerates_unwritable_location(tmp_path):
    info = pio.acquire_project_lock(str(tmp_path / "missing-dir" / "p.emfm"))
    assert info is not None  # advisory only: logged, not raised


# ----------------------------------------------------------------------
# autosave recovery slot
# ----------------------------------------------------------------------
def test_autosave_recovery_round_trip(tmp_path):
    fw = tmp_path / "app.bin"
    fw.write_bytes(b"\x01" * 32)
    assert pio.has_autosave_recovery() is False
    assert pio.load_autosave_recovery() is None

    pio.save_autosave_recovery(_project_with_firmware(str(fw)))
    assert pio.has_autosave_recovery() is True

    recovered = pio.load_autosave_recovery()
    entry = recovered.devices[0].firmware[0]
    assert Path(entry.file_path).resolve() == fw.resolve()
    assert entry.file_size == 32  # refreshed from disk on recovery

    pio.discard_autosave_recovery()
    assert pio.has_autosave_recovery() is False
    pio.discard_autosave_recovery()  # idempotent


def test_autosave_write_failure_is_swallowed(monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(pio, "_atomic_write_json", boom)
    pio.save_autosave_recovery(ProjectModel())  # must not raise


@pytest.mark.parametrize("content", ["{ not json", "[]", '{"devices": 5}'])
def test_corrupt_autosave_slot_loads_as_none(content):
    path = pio._autosave_recovery_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    assert pio.load_autosave_recovery() is None


# ----------------------------------------------------------------------
# ProjectController wiring
# ----------------------------------------------------------------------
@pytest.fixture
def controller(qtbot):
    return ProjectController()


def _foreign_lock(project_path: str) -> None:
    pio._lock_path_for(project_path).write_text(
        json.dumps({
            "holder": "coworker@otherpc", "pid": 1,
            "acquired_at": datetime.now().astimezone().isoformat(),
        }),
        encoding="utf-8",
    )


def test_open_project_warns_when_locked_by_someone_else(qtbot, controller, tmp_path):
    target = str(tmp_path / "shared.emfm")
    pio.save_project(ProjectModel(project_name="Shared"), target)
    _foreign_lock(target)
    with qtbot.waitSignal(controller.project_lock_warning, timeout=1000) as blocker:
        assert controller.open_project(target) is True
    assert "coworker@otherpc" in blocker.args[0]


def test_open_project_emits_schema_warning(qtbot, controller, tmp_path):
    target = tmp_path / "future.emfm"
    target.write_text(json.dumps({"schema_version": "999.0.0", "project_name": "F", "devices": []}), encoding="utf-8")
    with qtbot.waitSignal(controller.schema_version_warning, timeout=1000):
        assert controller.open_project(str(target)) is True


def test_save_as_onto_locked_path_warns_but_succeeds(qtbot, controller, tmp_path):
    target = str(tmp_path / "other.emfm")
    _foreign_lock(target)
    with qtbot.waitSignal(controller.project_lock_warning, timeout=1000):
        assert controller.save_project(target) is True
    assert controller.current_file_path == target and controller.dirty is False


def test_save_without_any_target_fails(controller):
    assert controller.save_project() is False


def test_save_failure_emits_load_failed(qtbot, controller, monkeypatch, tmp_path):
    def boom(project, path):
        raise pio.ProjectLoadError("cannot write")

    monkeypatch.setattr("app.controllers.project_controller.save_project", boom)
    with qtbot.waitSignal(controller.load_failed, timeout=1000):
        assert controller.save_project(str(tmp_path / "x.emfm")) is False


def test_autosave_routes_by_state(controller, monkeypatch, tmp_path):
    saved, recovered = [], []
    monkeypatch.setattr(controller, "save_project", lambda path=None: saved.append(path) or True)
    monkeypatch.setattr("app.controllers.project_controller.save_autosave_recovery", recovered.append)

    controller.autosave()  # new + clean: nothing to protect
    assert saved == [] and recovered == []

    controller.dirty = True
    controller.autosave()  # new + dirty: crash-recovery slot
    assert recovered == [controller.project]

    controller.current_file_path = str(tmp_path / "real.emfm")
    controller.autosave()  # has a path: real save
    assert saved == [controller.current_file_path]


def test_recover_and_discard_autosave(qtbot, controller):
    assert controller.has_recoverable_autosave() is False
    assert controller.recover_autosaved_project() is False

    pio.save_autosave_recovery(ProjectModel(project_name="Recovered"))
    assert controller.has_recoverable_autosave() is True
    with qtbot.waitSignal(controller.project_loaded, timeout=1000):
        assert controller.recover_autosaved_project() is True
    assert controller.project.project_name == "Recovered"
    assert controller.current_file_path is None and controller.dirty is True

    controller.discard_recovered_autosave()
    assert controller.has_recoverable_autosave() is False


def test_mark_dirty_and_release_lock(controller, tmp_path):
    controller.mark_dirty()
    assert controller.dirty is True
    target = str(tmp_path / "p.emfm")
    controller.save_project(target)
    assert pio.read_project_lock(target) is not None
    controller.release_lock()
    assert pio.read_project_lock(target) is None
