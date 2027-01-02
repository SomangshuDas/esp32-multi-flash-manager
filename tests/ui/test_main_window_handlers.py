"""
Handler-level tests for app/ui/main_window.py: upload/retry/cancel,
project lifecycle, recent menu, serial monitor / read / provision entry
points, autosave, theme, updates, diagnostics, recovery offer and
closeEvent. Every modal dialog, file chooser, browser launch and network
call is replaced by a recorder so nothing blocks or leaves the sandbox.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from app.project_manager import project_io
from app.models.project_model import ProjectModel
from app.ui import main_window as mw
from app.utilities.constants import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_UPLOADING,
    THEME_DARK,
    THEME_LIGHT,
    THEME_SYSTEM,
)

YES = QMessageBox.StandardButton.Yes
NO = QMessageBox.StandardButton.No


@pytest.fixture
def ui(monkeypatch):
    """Recorder for every blocking Qt call MainWindow can make."""
    rec = SimpleNamespace(
        calls=[], answer=YES, open_path="", save_path="", input_text=("", False), item=("", False),
        sounds=[], urls=[],
    )

    def logger(kind, value=None):
        def _inner(*args, **kwargs):
            rec.calls.append((kind, args[2] if len(args) > 2 else None))
            return value() if callable(value) else value
        return staticmethod(_inner)

    for kind in ("information", "warning", "critical", "about"):
        monkeypatch.setattr(mw.QMessageBox, kind, logger(kind))
    monkeypatch.setattr(mw.QMessageBox, "question", logger("question", lambda: rec.answer))
    monkeypatch.setattr(mw.QFileDialog, "getOpenFileName", logger("open", lambda: (rec.open_path, "")))
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", logger("save", lambda: (rec.save_path, "")))
    monkeypatch.setattr(mw.QInputDialog, "getText", logger("text", lambda: rec.input_text))
    monkeypatch.setattr(mw.QInputDialog, "getItem", logger("item", lambda: rec.item))
    monkeypatch.setattr(mw, "play_event_sound", lambda event: rec.sounds.append(event))
    monkeypatch.setattr(mw.QDesktopServices, "openUrl", staticmethod(lambda url: rec.urls.append(url.toString())))
    return rec


def kinds(rec):
    return [k for k, _ in rec.calls]


# ----------------------------------------------------------------------
# Uploading / retry / cancel
# ----------------------------------------------------------------------
def test_upload_selected_requires_selection(main_window, ui):
    main_window._on_upload_selected()
    assert kinds(ui) == ["information"]


def test_upload_with_unknown_ids_is_a_noop(main_window, ui, monkeypatch):
    started = []
    monkeypatch.setattr(main_window.flash_controller, "start_batch", started.append)
    main_window._upload_device_ids(["ghost"])
    assert started == []


def test_upload_starts_batch_and_resets_open_console(main_window, ui, monkeypatch):
    window = main_window
    device = window.device_controller.add_device("Bench")
    device.com_port = "COM1"
    started = []
    monkeypatch.setattr(window.flash_controller, "start_batch", started.append)
    monkeypatch.setattr(mw, "validate_devices", lambda *a, **k: SimpleNamespace(has_errors=False, has_warnings=False))
    console = MagicMock()
    window._live_consoles[device.id] = console

    window._on_upload_all()

    assert started == [[device]] and console.start_new_run.called
    assert "Uploading 1 device(s)" in window.status_label.text()
    assert window._device_log_buffers[device.id] == []


def test_upload_blocked_by_validation_errors(main_window, ui, monkeypatch):
    window = main_window
    device = window.device_controller.add_device("Bench")
    shown = []
    started = []
    monkeypatch.setattr(window.flash_controller, "start_batch", started.append)
    monkeypatch.setattr(mw, "validate_devices", lambda *a, **k: SimpleNamespace(has_errors=True, has_warnings=False))
    monkeypatch.setattr(mw, "ValidationReportDialog",
                        lambda report, parent: SimpleNamespace(exec=lambda: shown.append(1), DialogCode=QDialog.DialogCode))
    window._upload_device_ids([device.id])
    assert shown == [1] and started == []


@pytest.mark.parametrize("accepted", [True, False])
def test_upload_with_warnings_needs_acceptance(main_window, ui, monkeypatch, accepted):
    window = main_window
    device = window.device_controller.add_device("Bench")
    started = []
    monkeypatch.setattr(window.flash_controller, "start_batch", started.append)
    monkeypatch.setattr(mw, "validate_devices", lambda *a, **k: SimpleNamespace(has_errors=False, has_warnings=True))
    codes = QDialog.DialogCode
    monkeypatch.setattr(
        mw, "ValidationReportDialog",
        lambda report, parent: SimpleNamespace(exec=lambda: codes.Accepted if accepted else codes.Rejected, DialogCode=codes),
    )
    window._upload_device_ids([device.id])
    assert bool(started) is accepted


def test_cancel_paths(main_window, ui, monkeypatch):
    window = main_window
    cancelled = []
    monkeypatch.setattr(window.flash_controller, "cancel", cancelled.append)
    monkeypatch.setattr(window.flash_controller, "cancel_all", lambda: cancelled.append("all"))
    monkeypatch.setattr(window.device_panel, "selected_device_ids", lambda: ["a", "b"])
    window._on_cancel_selected()
    window._on_cancel_all()
    assert cancelled == ["a", "b", "all"]


def test_retry_failed_and_selected(main_window, ui, monkeypatch):
    window = main_window
    ok = window.device_controller.add_device("OK")
    bad = window.device_controller.add_device("Bad")
    bad.runtime.status = STATUS_FAILED
    uploaded = []
    monkeypatch.setattr(window, "_upload_device_ids", uploaded.append)

    window._on_retry_failed()
    assert uploaded == [[bad.id]]

    bad.runtime.status = "Waiting"
    window._on_retry_failed()
    assert kinds(ui) == ["information"]

    monkeypatch.setattr(window.device_panel, "selected_device_ids", lambda: [])
    window._on_retry_selected()
    monkeypatch.setattr(window.device_panel, "selected_device_ids", lambda: [ok.id])
    window._on_retry_selected()
    assert uploaded[-1] == [ok.id]


# ----------------------------------------------------------------------
# Flash event handlers
# ----------------------------------------------------------------------
def test_status_progress_and_log_handlers(main_window, ui):
    window = main_window
    device = window.device_controller.add_device("Bench")
    console = MagicMock()
    window._live_consoles[device.id] = console

    window._on_status_changed(device.id, STATUS_COMPLETED)
    window._on_status_changed(device.id, STATUS_FAILED)
    window._on_status_changed(device.id, STATUS_UPLOADING)
    assert device.runtime.status == STATUS_UPLOADING
    assert console.set_status.call_count == 3 and len(ui.sounds) == 2

    window._on_device_progress(device.id, 40, "0x1000")
    console.set_progress.assert_called_with(40, "0x1000")

    window._on_log_line(device.id, "line")
    console.append_line.assert_called_with("line")
    assert window._device_log_buffers[device.id] == ["line"]


def test_log_buffer_is_trimmed(main_window, ui, monkeypatch):
    monkeypatch.setattr(mw, "get_live_log_max_lines", lambda: 3)
    for i in range(6):
        main_window._on_log_line("d", str(i))
    assert main_window._device_log_buffers["d"] == ["3", "4", "5"]


def test_status_change_locks_current_settings_widgets(main_window, ui, monkeypatch):
    window = main_window
    device = window.device_controller.add_device("Bench")
    monkeypatch.setattr(window.settings_widget, "current_device_id", lambda: device.id)
    monkeypatch.setattr(window.security_widget, "current_device_id", lambda: device.id)
    locked = []
    monkeypatch.setattr(window.settings_widget, "set_locked", locked.append)
    monkeypatch.setattr(window.security_widget, "set_locked", locked.append)
    window._on_status_changed(device.id, STATUS_UPLOADING)
    assert len(locked) == 2


def test_batch_finished(main_window, ui):
    main_window._on_batch_finished(2, 1)
    assert "2 succeeded, 1 failed" in main_window.status_label.text()
    assert main_window.overall_progress.value() == 100


def test_view_log_creates_replays_and_reuses_console(main_window, ui):
    window = main_window
    device = window.device_controller.add_device("Bench")
    assert window._open_live_console("ghost") is None
    window._device_log_buffers[device.id] = ["old line"]
    first = window._on_view_log(device.id) or window._live_consoles[device.id]
    assert "old line" in first.text_edit.toPlainText()
    assert window._open_live_console(device.id, focus=False) is first


# ----------------------------------------------------------------------
# Project lifecycle
# ----------------------------------------------------------------------
def test_confirm_discard(main_window, ui):
    window = main_window
    window.project_controller.dirty = False
    assert window._confirm_discard_changes() is True
    window.project_controller.dirty = True
    ui.answer = NO
    assert window._confirm_discard_changes() is False
    ui.answer = YES
    assert window._confirm_discard_changes() is True


def test_new_project_respects_discard_prompt(main_window, ui):
    window = main_window
    window.project_controller.dirty = True
    ui.answer = NO
    window._on_new_project()
    assert window.project_controller.dirty is True
    ui.answer = YES
    window._on_new_project()
    assert window.project_controller.dirty is False


def test_open_project_variants(main_window, ui, tmp_path):
    window = main_window
    project_file = tmp_path / "p.emfm"
    project_io.save_project(ProjectModel(project_name="Opened"), str(project_file))

    window.project_controller.dirty = True
    ui.answer = NO
    window._on_open_project(str(project_file))  # declined discard
    assert window.project_controller.current_file_path is None

    ui.answer = YES
    ui.open_path = ""
    window._on_open_project()  # file dialog cancelled
    assert window.project_controller.current_file_path is None

    ui.open_path = str(project_file)
    window._on_open_project()
    assert window.project_controller.current_file_path == str(project_file)
    assert "Opened" in window.windowTitle()

    window.project_controller.release_lock()
    window.open_project_at_startup(str(project_file))


def test_save_and_save_as(main_window, ui, tmp_path):
    window = main_window
    ui.save_path = ""
    window._on_save_project()  # no path yet -> Save As -> cancelled
    assert window.project_controller.current_file_path is None

    target = tmp_path / "saved.emfm"
    ui.save_path = str(target)
    ui.input_text = ("  Named  ", True)
    window._on_save_project()
    assert target.is_file() and window.project_controller.project.project_name == "Named"

    ui.input_text = ("", False)
    window._on_save_project_as()
    assert window.project_controller.project.project_name == "saved"

    window.project_controller.dirty = True
    window._on_save_project()  # existing path: plain save
    assert window.project_controller.dirty is False
    window.project_controller.release_lock()


def test_rename_project(main_window, ui):
    window = main_window
    ui.input_text = ("", False)
    window._on_rename_project()
    ui.input_text = ("Renamed", True)
    window._on_rename_project()
    assert window.project_controller.project.project_name == "Renamed"
    assert "Renamed" in window.windowTitle() and window.project_controller.dirty


def test_unsupported_chip_warning(main_window, ui):
    window = main_window
    device = window.device_controller.add_device("Weird")
    device.chip_type = "esp9000"
    window._warn_about_unsupported_chips([device])
    assert kinds(ui) == ["warning"]
    ui.calls.clear()
    window._warn_about_unsupported_chips([])
    assert ui.calls == []


def test_project_notification_handlers(main_window, ui):
    window = main_window
    window._on_project_saved("/tmp/x.emfm")
    entries = [SimpleNamespace(file_path=f"/fw/{i}.bin") for i in range(20)]
    window._on_missing_firmware(entries)
    window._on_load_failed("bad file")
    window._on_project_lock_warning("locked")
    window._on_schema_version_warning("newer")
    assert kinds(ui) == ["warning", "critical", "warning", "information"]
    assert "5 more" in ui.calls[0][1]


def test_recent_projects_menu(main_window, ui, tmp_path):
    window = main_window
    window._refresh_recent_menu()
    assert [a.text() for a in window.recent_menu.actions()] == ["(no recent projects)"]

    project_file = tmp_path / "r.emfm"
    project_io.save_project(ProjectModel(), str(project_file))
    project_io.add_recent_project(str(project_file))
    window._refresh_recent_menu()
    texts = [a.text() for a in window.recent_menu.actions() if a.text()]
    assert str(project_file) in texts and "Clear Recent Projects" in texts

    ui.answer = NO
    window._on_clear_recent_projects()
    assert project_io.get_recent_projects()
    ui.answer = YES
    window._on_clear_recent_projects()
    assert project_io.get_recent_projects() == []


# ----------------------------------------------------------------------
# Ports / serial monitor / read / provision
# ----------------------------------------------------------------------
def test_ports_and_connection_notices(main_window, ui):
    window = main_window
    window._on_ports_changed([SimpleNamespace(device="COM7")])
    assert window._connected_ports == {"COM7"}
    window._on_port_connected("COM7")
    window._on_port_disconnected("COM7")
    assert len(ui.sounds) == 2


def test_busy_and_monitor_ports(main_window, ui):
    window = main_window
    device = window.device_controller.add_device("Bench")
    device.com_port = "COM1"
    window.flash_controller._workers[device.id] = MagicMock(isRunning=lambda: True)
    assert window._busy_ports() == {"COM1"}
    window._serial_monitors["COM1"] = SimpleNamespace(is_connected=lambda: True)
    window._serial_monitors["COM2"] = SimpleNamespace(is_connected=lambda: False)
    assert window._monitor_ports() == {"COM1"}
    window._serial_monitors.clear()
    window.flash_controller._workers.clear()


def test_serial_monitor_dialog(main_window, ui, monkeypatch):
    window = main_window
    opened = []
    monkeypatch.setattr(window, "_open_serial_monitor_for_port", lambda *a: opened.append(a))

    monkeypatch.setattr(mw, "list_available_ports", lambda: [])
    window._on_open_serial_monitor_dialog()
    assert kinds(ui) == ["information"]

    monkeypatch.setattr(mw, "list_available_ports", lambda: [SimpleNamespace(device="COM3")])
    ui.item = ("", False)
    window._on_open_serial_monitor_dialog()
    ui.item = ("COM3", True)
    window._on_open_serial_monitor_dialog()
    assert opened == [("COM3",)]


def test_serial_monitor_for_device(main_window, ui, monkeypatch):
    window = main_window
    opened = []
    monkeypatch.setattr(window, "_open_serial_monitor_for_port", lambda *a: opened.append(a))
    window._on_serial_monitor_requested_for_device("ghost")
    device = window.device_controller.add_device("Bench")
    device.com_port = ""
    window._on_serial_monitor_requested_for_device(device.id)
    assert kinds(ui) == ["information"]
    device.com_port, device.baud_rate = "COM4", 9600
    window._on_serial_monitor_requested_for_device(device.id)
    assert opened == [("COM4", 9600)]


def test_open_monitor_for_port_lifecycle(main_window, ui, monkeypatch):
    window = main_window
    created = []

    class FakeMonitor:
        def __init__(self, port, baud):
            self.port = port
            self.baud = baud
            self.closed = SimpleNamespace(connect=lambda cb: created.append(("connected", cb)))
            self.shown = 0

        def show(self):
            self.shown += 1

        raise_ = activateWindow = lambda self: None

        def is_connected(self):
            return False

    FakeMonitor.raise_ = lambda self: None
    monkeypatch.setattr(mw, "SerialMonitorWidget", FakeMonitor)

    window._open_serial_monitor_for_port("COM5")
    first = window._serial_monitors["COM5"]
    window._open_serial_monitor_for_port("COM5")  # existing: re-shown, not recreated
    assert window._serial_monitors["COM5"] is first and first.shown == 2

    window._on_serial_monitor_closed("COM5")
    assert "COM5" not in window._serial_monitors

    device = window.device_controller.add_device("Bench")
    device.com_port = "COM6"
    window.flash_controller._workers[device.id] = MagicMock(isRunning=lambda: True)
    window._open_serial_monitor_for_port("COM6")
    assert kinds(ui) == ["warning"] and "COM6" not in window._serial_monitors


def test_read_device_entry_points(main_window, ui, monkeypatch):
    window = main_window
    dialogs = []
    monkeypatch.setattr(mw, "ReadDeviceDialog", lambda device, parent: SimpleNamespace(exec=lambda: dialogs.append(device)))

    window._on_open_read_device_dialog()  # no devices
    window._on_read_device_requested("ghost")

    one = window.device_controller.add_device("One")
    two = window.device_controller.add_device("Two")
    one.com_port = "COM1"
    two.com_port = ""

    window._on_read_device_requested(two.id)  # no port
    window.flash_controller._workers[one.id] = MagicMock(isRunning=lambda: True)
    window._on_read_device_requested(one.id)  # busy
    assert kinds(ui) == ["information", "information", "warning"]
    window.flash_controller._workers.clear()

    window._on_read_device_requested(one.id)
    assert dialogs == [one]

    monkeypatch.setattr(window.device_panel, "selected_device_ids", lambda: [one.id])
    window._on_open_read_device_dialog()
    assert dialogs == [one, one]

    monkeypatch.setattr(window.device_panel, "selected_device_ids", lambda: [])
    ui.item = ("", False)
    window._on_open_read_device_dialog()
    ui.item = ("One", True)
    window._on_open_read_device_dialog()
    ui.item = ("Nobody", True)
    window._on_open_read_device_dialog()
    assert dialogs == [one, one, one]


def test_provision_entry_points(main_window, ui, monkeypatch):
    window = main_window
    opened = []
    monkeypatch.setattr(mw, "ProvisionDialog", lambda device, parent: SimpleNamespace(exec=lambda: opened.append(device)))
    monkeypatch.setattr(mw, "BatchProvisionDialog", lambda devices, parent: SimpleNamespace(exec=lambda: opened.append(list(devices))))
    refreshed = []
    monkeypatch.setattr(window.security_widget, "refresh_display", lambda: refreshed.append(1))

    window._on_provision_requested("ghost")
    window._on_open_batch_provision_dialog()  # no devices
    assert kinds(ui) == ["information"]

    device = window.device_controller.add_device("Bench")
    monkeypatch.setattr(window.security_widget, "current_device_id", lambda: device.id)
    window._on_provision_requested(device.id)
    assert opened == [device] and refreshed == [1] and window.project_controller.dirty

    window.flash_controller._workers[device.id] = MagicMock(isRunning=lambda: True)
    window._on_provision_requested(device.id)
    assert "warning" in kinds(ui)

    window._on_open_batch_provision_dialog()  # busy device dropped from candidates
    assert opened[-1] == []
    window.flash_controller._workers.clear()
    monkeypatch.setattr(window.device_panel, "selected_device_ids", lambda: [device.id])
    window._on_open_batch_provision_dialog()
    assert opened[-1] == [device] and len(refreshed) >= 2


# ----------------------------------------------------------------------
# Settings, autosave, shortcuts, theme, updates, about, diagnostics
# ----------------------------------------------------------------------
def test_open_settings_applies_on_accept(main_window, ui, monkeypatch):
    window = main_window
    calls = []

    class FakeSettings:
        def __init__(self, parent):
            pass

        def exec(self):
            return 1

        def save(self):
            calls.append("save")

        def selected_theme(self):
            return THEME_LIGHT

    monkeypatch.setattr(mw, "SettingsDialog", FakeSettings)
    monkeypatch.setattr(window, "_apply_autosave_interval", lambda: calls.append("autosave"))
    monkeypatch.setattr(window.device_controller, "refresh_undo_stack_depth", lambda: calls.append("undo"))
    window._on_open_settings()
    assert calls == ["save", "autosave", "undo"]

    FakeSettings.exec = lambda self: 0
    calls.clear()
    window._on_open_settings()
    assert calls == []


def test_autosave_timer_configuration(main_window, ui):
    window = main_window
    window.settings.setValue(mw.SETTINGS_KEY_AUTOSAVE_INTERVAL, 2)
    window._apply_autosave_interval()
    assert window.autosave_timer.isActive()
    window.settings.setValue(mw.SETTINGS_KEY_AUTOSAVE_INTERVAL, mw.AUTOSAVE_INTERVAL_DISABLED)
    window._apply_autosave_interval()
    assert not window.autosave_timer.isActive()


def test_autosave_timeout_branches(main_window, ui, tmp_path, monkeypatch):
    window = main_window
    controller = window.project_controller
    controller.dirty = False
    window._on_autosave_timeout()  # clean: nothing

    controller.dirty = True
    with monkeypatch.context() as scoped:
        scoped.setattr(window.lock_overlay, "isVisible", lambda: True)
        window._on_autosave_timeout()  # locked: skipped

    protected = []
    monkeypatch.setattr(controller, "autosave", lambda: protected.append(1))
    window._on_autosave_timeout()  # never saved -> recovery slot
    assert protected == [1] and "protected" in window.statusBar().currentMessage()

    controller.current_file_path = str(tmp_path / "a.emfm")
    monkeypatch.setattr(controller, "save_project", lambda: True)
    window._on_autosave_timeout()
    assert window.statusBar().currentMessage() == "Auto-saved."


def test_shortcuts_dialog(main_window, ui, monkeypatch):
    window = main_window
    action_id = next(iter(window._shortcut_actions))

    class FakeDialog:
        def __init__(self, parent):
            pass

        def exec(self):
            return 1

        def result_mapping(self):
            return {action_id: "Ctrl+Alt+Shift+7"}

    monkeypatch.setattr(mw, "ShortcutsDialog", FakeDialog)
    saved = []
    monkeypatch.setattr(mw, "save_shortcuts", saved.append)
    window._on_open_shortcuts_dialog()
    assert saved and window._shortcut_actions[action_id].shortcut().toString() == "Ctrl+Alt+Shift+7"
    FakeDialog.exec = lambda self: 0
    window._on_open_shortcuts_dialog()


def test_user_manual_opens_url(main_window, ui):
    main_window._on_open_user_manual()
    assert ui.urls == [mw.USER_MANUAL_URL]


def test_export_diagnostics(main_window, ui, monkeypatch, tmp_path):
    window = main_window
    ui.save_path = ""
    window._on_export_diagnostics_bundle()
    assert kinds(ui) == ["save"]

    ui.save_path = str(tmp_path / "bundle.zip")
    window._on_export_diagnostics_bundle()
    assert (tmp_path / "bundle.zip").is_file() and "information" in kinds(ui)

    def boom(path):
        raise OSError("disk full")

    monkeypatch.setattr(mw, "export_diagnostics_bundle", boom)
    window._on_export_diagnostics_bundle()
    assert "critical" in kinds(ui)


def test_theme_handling(main_window, ui, monkeypatch):
    window = main_window
    applied = []
    monkeypatch.setattr(mw, "stylesheet_for", lambda name: applied.append(name) or "")
    window._apply_theme(THEME_DARK)
    assert window.settings.value(mw.SETTINGS_KEY_THEME) == THEME_DARK
    window._toggle_theme()
    assert window.settings.value(mw.SETTINGS_KEY_THEME) == THEME_LIGHT
    window._toggle_theme()
    assert window.settings.value(mw.SETTINGS_KEY_THEME) == THEME_DARK

    window._on_system_theme_changed()  # not "system": ignored
    window.settings.setValue(mw.SETTINGS_KEY_THEME, THEME_SYSTEM)
    window._on_system_theme_changed()
    assert "System theme changed" in window.statusBar().currentMessage()
    assert applied[-1] == THEME_SYSTEM
    window._connect_system_theme_watcher()


def test_check_for_updates(main_window, ui, monkeypatch):
    window = main_window
    monkeypatch.setattr(mw, "check_for_update", lambda **k: None)
    window._on_check_updates()
    assert kinds(ui) == ["information"]

    def offline(**kwargs):
        raise mw.UpdateCheckError("offline")

    monkeypatch.setattr(mw, "check_for_update", offline)
    window._on_check_updates()
    assert kinds(ui)[-1] == "warning"

    offered = []
    info = SimpleNamespace(version="99.0.0")
    monkeypatch.setattr(mw, "check_for_update", lambda **k: info)
    monkeypatch.setattr(window, "_offer_update", offered.append)
    window._on_check_updates()
    assert offered == [info]


def test_skipped_version_is_not_offered_on_startup(main_window, ui, monkeypatch):
    window = main_window
    offered = []
    monkeypatch.setattr(window, "_offer_update", offered.append)
    window.settings.setValue(mw.SETTINGS_KEY_SKIPPED_UPDATE_VERSION, "99.0.0")
    window._on_startup_update_found(SimpleNamespace(version="99.0.0"))
    assert offered == []


def test_about_and_icon(main_window, ui):
    main_window._on_about()
    assert kinds(ui) == ["about"]
    assert not mw.MainWindow._load_window_icon().isNull()


# ----------------------------------------------------------------------
# Startup recovery offer and closeEvent
# ----------------------------------------------------------------------
@pytest.mark.parametrize("answer,recovered", [(YES, True), (NO, False)])
def test_autosave_recovery_offer(main_window, ui, answer, recovered):
    window = main_window
    project_io.save_autosave_recovery(ProjectModel(project_name="Rescued"))
    ui.answer = answer
    window._offer_autosave_recovery_if_present()
    assert (window.project_controller.project.project_name == "Rescued") is recovered
    assert project_io.has_autosave_recovery() is recovered


def test_no_recovery_offer_without_slot(main_window, ui):
    main_window._offer_autosave_recovery_if_present()
    assert ui.calls == []


def test_show_startup_variants(main_window, ui):
    window = main_window
    window._had_saved_geometry = True
    window.show_startup()
    window._had_saved_geometry = False
    window.show_startup()


def test_restore_window_layout(main_window, ui):
    window = main_window
    window.settings.setValue("window_geometry", window.saveGeometry())
    window.settings.setValue("window_state", window.saveState())
    window._restore_window_layout()
    assert window._had_saved_geometry is True


class _Event:
    def __init__(self):
        self.accepted = None

    def accept(self):
        self.accepted = True

    def ignore(self):
        self.accepted = False


def test_close_event_paths(main_window, ui, monkeypatch):
    window = main_window
    window.project_controller.dirty = False

    with monkeypatch.context() as scoped:
        scoped.setattr(window.lock_overlay, "isVisible", lambda: True)
        ev = _Event()
        window.closeEvent(ev)
        assert ev.accepted is False

    device = window.device_controller.add_device("Bench")
    window.project_controller.dirty = False
    window.flash_controller._workers[device.id] = MagicMock(isRunning=lambda: True)
    ui.answer = NO
    ev = _Event()
    window.closeEvent(ev)
    assert ev.accepted is False

    cancelled = []
    monkeypatch.setattr(window.flash_controller, "cancel_all", lambda: cancelled.append(1))
    ui.answer = YES
    window.project_controller.dirty = True
    ui.answer = NO  # flashing prompt would also see NO; flip after the first question
    answers = iter([YES, NO])
    monkeypatch.setattr(mw.QMessageBox, "question", staticmethod(lambda *a, **k: next(answers)))
    ev = _Event()
    window.closeEvent(ev)  # confirm exit while flashing, then decline discarding
    assert cancelled == [1] and ev.accepted is False


def test_close_event_accepts_and_cleans_up(main_window, ui):
    window = main_window
    window.project_controller.dirty = False
    console = MagicMock()
    monitor = MagicMock()
    window._live_consoles["x"] = console
    window._serial_monitors["COM1"] = monitor
    ev = _Event()
    window.closeEvent(ev)
    assert ev.accepted is True and console.close.called and monitor.close.called
    window._live_consoles.clear()
    window._serial_monitors.clear()
