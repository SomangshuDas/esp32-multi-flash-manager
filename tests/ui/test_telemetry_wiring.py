"""
tests/ui/test_telemetry_wiring.py
=================================
Proves every documented telemetry event is actually recorded by the real
call sites (app start, flash/provision batch finished, project opened /
saved, unhandled exception), that nothing is written when the opt-in is
off, that autosave is not counted as a save, and that payloads contain
only counters / class names (never names, paths or messages).
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox

from app import main as app_main
from app.controllers.project_controller import ProjectController
from app.models.device_model import DeviceConfig, SecurityConfig
from app.models.project_model import ProjectModel
from app.project_manager import project_io
from app.ui import batch_provision_dialog as bpd
from app.ui import main_window as mw
from app.ui import provision_dialog as pdlg
from app.utilities import telemetry
from app.utilities.app_settings import get_settings
from app.utilities.constants import SETTINGS_KEY_TELEMETRY_ENABLED
from app.utilities.telemetry import TelemetryEvent


def _enable(on: bool = True) -> None:
    get_settings().setValue(SETTINGS_KEY_TELEMETRY_ENABLED, on)


def _events() -> list[dict]:
    path = telemetry._telemetry_path()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _names() -> list[str]:
    return [e["event"] for e in _events()]


# ----------------------------------------------------------------------
# Project controller
# ----------------------------------------------------------------------
def test_open_project_records_device_count_only(qtbot, tmp_path):
    _enable()
    project = ProjectModel(project_name="Secret Name")
    project.add_device(DeviceConfig(name="Secret Device", com_port="COM99"))
    target = tmp_path / "secret_project.emfm"
    project_io.save_project(project, str(target))

    controller = ProjectController()
    assert controller.open_project(str(target)) is True

    (event,) = _events()
    assert event["event"] == TelemetryEvent.PROJECT_OPENED.value
    assert event["data"] == {"device_count": 1}
    raw = json.dumps(event)
    for forbidden in ("Secret", "COM99", "secret_project", str(tmp_path)):
        assert forbidden not in raw
    controller.release_lock()


def test_failed_open_records_nothing(qtbot, tmp_path):
    _enable()
    bad = tmp_path / "bad.emfm"
    bad.write_text("{ not json", encoding="utf-8")
    assert ProjectController().open_project(str(bad)) is False
    assert _events() == []


def test_nothing_recorded_when_opt_in_is_off(qtbot, tmp_path):
    _enable(False)
    target = tmp_path / "p.emfm"
    project_io.save_project(ProjectModel(), str(target))
    controller = ProjectController()
    controller.open_project(str(target))
    assert not telemetry._telemetry_path().exists()
    controller.release_lock()


# ----------------------------------------------------------------------
# Main window
# ----------------------------------------------------------------------
@pytest.fixture
def quiet_boxes(monkeypatch):
    for name in ("information", "warning", "critical"):
        monkeypatch.setattr(mw.QMessageBox, name, staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(mw, "play_event_sound", lambda event: None)


def test_flash_batch_finished_records_counts(main_window, quiet_boxes):
    _enable()
    main_window._on_batch_finished(3, 2)
    (event,) = _events()
    assert event["event"] == TelemetryEvent.FLASH_BATCH_FINISHED.value
    assert event["data"] == {"succeeded": 3, "failed": 2}


def test_user_save_records_project_saved(main_window, quiet_boxes, monkeypatch, tmp_path):
    _enable()
    window = main_window
    window.device_controller.add_device("Bench")
    target = tmp_path / "named.emfm"
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
    monkeypatch.setattr(mw.QInputDialog, "getText", staticmethod(lambda *a, **k: ("Name", True)))

    window._on_save_project()  # no path yet -> Save As
    window._on_save_project()  # plain save to the existing path

    events = [e for e in _events() if e["event"] == TelemetryEvent.PROJECT_SAVED.value]
    assert len(events) == 2 and all(e["data"] == {"device_count": 1} for e in events)
    window.project_controller.release_lock()


def test_cancelled_save_records_nothing(main_window, quiet_boxes, monkeypatch):
    _enable()
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    main_window._on_save_project()
    assert _names() == []


def test_autosave_is_not_counted_as_a_save(main_window, quiet_boxes, tmp_path):
    _enable()
    window = main_window
    window.project_controller.current_file_path = str(tmp_path / "auto.emfm")
    window.project_controller.dirty = True
    window._on_autosave_timeout()
    assert TelemetryEvent.PROJECT_SAVED.value not in _names()
    window.project_controller.release_lock()


# ----------------------------------------------------------------------
# Batch provisioning dialog
# ----------------------------------------------------------------------
def test_provision_batch_finished_records_counts(qtbot, monkeypatch):
    _enable()
    monkeypatch.setattr(bpd.QMessageBox, "information", staticmethod(lambda *a, **k: None))
    device = DeviceConfig(name="D", com_port="COM1", chip_type="esp32s3")
    device.security = SecurityConfig(
        enable_flash_encryption=True, key_source="generate",
        flash_encryption_key_path="/k", flash_encryption_key_block="BLOCK_KEY1",
    )
    dialog = bpd.BatchProvisionDialog([device])
    qtbot.addWidget(dialog)
    dialog._on_batch_finished(4, 1)
    (event,) = _events()
    assert event["event"] == TelemetryEvent.PROVISION_BATCH_FINISHED.value
    assert event["data"] == {"succeeded": 4, "failed": 1}


# ----------------------------------------------------------------------
# Single-device provisioning dialog (counts as a batch of one)
# ----------------------------------------------------------------------
class _FakeProvisionWorker(QObject):
    status_changed = Signal(str, str)
    log_line = Signal(str, str)
    finished_provision = Signal(str, bool, str, float)
    created: list = []

    def __init__(self, device):
        super().__init__()
        _FakeProvisionWorker.created.append(self)

    def start(self):
        pass

    def isRunning(self):  # noqa: N802
        return False


@pytest.fixture
def provision_env(qtbot, monkeypatch):
    _FakeProvisionWorker.created.clear()
    monkeypatch.setattr(pdlg, "ProvisionWorker", _FakeProvisionWorker)
    monkeypatch.setattr(pdlg.QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(pdlg.QMessageBox, "critical", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(pdlg, "confirm_irreversible_burn", lambda *a, **k: True)

    def make(chip="esp32s3", **sec):
        device = DeviceConfig(name="Secret Device", com_port="COM99", chip_type=chip)
        device.security = SecurityConfig(**sec)
        dialog = pdlg.ProvisionDialog(device)
        qtbot.addWidget(dialog)
        return dialog

    return make


_FE = dict(
    enable_flash_encryption=True, key_source="generate",
    flash_encryption_key_path="/k", flash_encryption_key_block="BLOCK_KEY1",
)


def test_single_provision_success_counts_as_batch_of_one(provision_env):
    _enable()
    dialog = provision_env(**_FE)
    dialog.start_button.click()
    _FakeProvisionWorker.created[0].finished_provision.emit("id", True, "secret message", 1.0)
    (event,) = _events()
    assert event["event"] == TelemetryEvent.PROVISION_BATCH_FINISHED.value
    assert event["data"] == {"succeeded": 1, "failed": 0}


def test_single_provision_failure_counts_as_failed_batch_of_one(provision_env):
    _enable()
    dialog = provision_env(**_FE)
    dialog.start_button.click()
    _FakeProvisionWorker.created[0].finished_provision.emit("id", False, "COM99 /secret/path", 1.0)
    (event,) = _events()
    assert event["data"] == {"succeeded": 0, "failed": 1}
    assert "COM99" not in json.dumps(event) and "secret" not in json.dumps(event).lower()


def test_single_provision_records_nothing_when_telemetry_off(provision_env):
    _enable(False)
    dialog = provision_env(**_FE)
    dialog.start_button.click()
    _FakeProvisionWorker.created[0].finished_provision.emit("id", True, "ok", 1.0)
    assert _events() == []


def test_single_provision_blocked_by_validation_records_nothing(provision_env):
    _enable()
    dialog = provision_env(chip="auto", enable_secure_boot=True, key_source="generate")
    dialog.start_button.click()
    assert _FakeProvisionWorker.created == []
    assert _events() == []


def test_single_provision_declined_confirmation_records_nothing(provision_env, monkeypatch):
    _enable()
    monkeypatch.setattr(pdlg, "confirm_irreversible_burn", lambda *a, **k: False)
    dialog = provision_env(**_FE)
    dialog.start_button.click()
    assert _FakeProvisionWorker.created == []
    assert _events() == []


# ----------------------------------------------------------------------
# Application entry point
# ----------------------------------------------------------------------
class _FakeApp:
    def __init__(self, argv):
        pass

    def setApplicationName(self, n): pass  # noqa: N802,E704
    def setOrganizationName(self, n): pass  # noqa: N802,E704
    def setWindowIcon(self, i): pass  # noqa: N802,E704
    def set_main_window(self, w): pass  # noqa: E704
    def exec(self): return 0  # noqa: E704


def test_app_start_records_app_started(monkeypatch):
    _enable()
    monkeypatch.setattr(app_main, "configure_logging", lambda debug=False: "/logs")
    monkeypatch.setattr(app_main, "ESPFlashApplication", _FakeApp)
    monkeypatch.setattr(app_main, "_load_app_icon", lambda: None)
    monkeypatch.setattr(app_main, "_install_exception_hook", lambda app: None)
    monkeypatch.setattr(app_main, "_acquire_single_instance_lock", lambda: "lock")
    monkeypatch.setattr(app_main, "_start_focus_server", lambda w: None)
    monkeypatch.setattr(app_main, "MainWindow", lambda: SimpleNamespace(show_startup=lambda: None))
    monkeypatch.setattr(sys, "argv", ["app"])
    assert app_main.main() == 0
    assert _names() == [TelemetryEvent.APP_STARTED.value]


def test_second_instance_does_not_record_app_started(monkeypatch):
    _enable()
    monkeypatch.setattr(app_main, "configure_logging", lambda debug=False: "/logs")
    monkeypatch.setattr(app_main, "ESPFlashApplication", _FakeApp)
    monkeypatch.setattr(app_main, "_load_app_icon", lambda: None)
    monkeypatch.setattr(app_main, "_install_exception_hook", lambda app: None)
    monkeypatch.setattr(app_main, "_acquire_single_instance_lock", lambda: None)
    monkeypatch.setattr(app_main, "_try_focus_running_instance", lambda: True)
    monkeypatch.setattr(sys, "argv", ["app"])
    assert app_main.main() == 1
    assert _names() == []


def test_unhandled_exception_records_class_name_only(qapp, monkeypatch):
    _enable()
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: None))
    app_main._install_exception_hook(qapp)
    try:
        raise ValueError("password=hunter2 in C:\\Users\\someone\\secret.bin")
    except ValueError:
        sys.excepthook(*sys.exc_info())
    (event,) = _events()
    assert event["event"] == TelemetryEvent.UNHANDLED_EXCEPTION.value
    assert event["data"] == {"exception_type": "ValueError"}
    assert "hunter2" not in json.dumps(event)


def test_telemetry_failure_never_breaks_the_exception_hook(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: shown.append(a)))

    def boom(*a, **k):
        raise RuntimeError("telemetry exploded")

    monkeypatch.setattr(app_main, "record_event", boom)
    app_main._install_exception_hook(qapp)
    try:
        raise KeyError("x")
    except KeyError:
        sys.excepthook(*sys.exc_info())
    assert shown  # the user still sees the error dialog


def test_settings_show_telemetry_folder_button_opens_data_folder(main_window, monkeypatch):
    from PySide6.QtCore import QUrl
    from PySide6.QtWidgets import QPushButton

    from app.ui import settings_dialog as sd
    from app.utilities.telemetry import telemetry_folder

    opened = []
    monkeypatch.setattr(sd.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url) or True))
    dialog = sd.SettingsDialog(main_window)
    button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Show Local Telemetry Folder")
    button.click()
    assert opened == [QUrl.fromLocalFile(str(telemetry_folder()))]
    assert "logs" not in telemetry_folder().name.lower()
    dialog.close()
