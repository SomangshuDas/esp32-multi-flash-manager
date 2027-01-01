"""Tests for app/ui/read_device_dialog.py (worker replaced by a fake; no hardware)."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Signal

from app.models.device_model import DeviceConfig
from app.ui import read_device_dialog as rdd
from app.ui.read_device_dialog import ReadDeviceDialog
from app.utilities.constants import (
    READ_MODE_CHIP_INFO,
    READ_MODE_EFUSE_SUMMARY,
    READ_MODE_FLASH_ID,
    READ_MODE_READ_FLASH,
    READ_MODE_SECURITY_INFO,
    SETTINGS_KEY_READ_DEFAULT_LOCATION,
)


class FakeWorker(QObject):
    log_line = Signal(str)
    finished_read = Signal(bool, str, str)
    created: list = []

    def __init__(self, device, mode, read_address="", read_size="", output_path=""):
        super().__init__()
        self.args = (device, mode, read_address, read_size, output_path)
        self.started = False
        self.cancelled = False
        self.running = False
        FakeWorker.created.append(self)

    def start(self):
        self.started = True

    def isRunning(self):  # noqa: N802
        return self.running

    def request_cancel(self):
        self.cancelled = True

    def wait(self, ms):
        return True


@pytest.fixture
def messages(monkeypatch):
    seen = {"warning": [], "critical": []}
    monkeypatch.setattr(rdd.QMessageBox, "warning", staticmethod(lambda *a: seen["warning"].append(a)))
    monkeypatch.setattr(rdd.QMessageBox, "critical", staticmethod(lambda *a: seen["critical"].append(a)))
    return seen


@pytest.fixture
def dialog(qtbot, monkeypatch, messages):
    FakeWorker.created.clear()
    monkeypatch.setattr(rdd, "ReadWorker", FakeWorker)
    dlg = ReadDeviceDialog(DeviceConfig(name="Bench/1", com_port="COM3", chip_type="esp32"))
    qtbot.addWidget(dlg)
    return dlg


def _select(dialog, mode):
    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData(mode))


def test_mode_controls_visibility(dialog):
    dialog.show()
    _select(dialog, READ_MODE_READ_FLASH)
    assert dialog.address_size_row_widget.isVisible() and dialog.output_row_widget.isVisible()
    assert dialog.output_edit.text().endswith(".bin")

    dialog.output_edit.clear()
    _select(dialog, READ_MODE_EFUSE_SUMMARY)
    assert not dialog.address_size_row_widget.isVisible() and dialog.output_row_widget.isVisible()
    assert dialog.output_edit.text().endswith(".txt")

    _select(dialog, READ_MODE_CHIP_INFO)
    assert not dialog.output_row_widget.isVisible()


def test_default_output_uses_saved_location(dialog, tmp_path):
    dialog.settings.setValue(SETTINGS_KEY_READ_DEFAULT_LOCATION, str(tmp_path))
    path = dialog._default_output_path(READ_MODE_READ_FLASH)
    assert path.startswith(str(tmp_path)) and "/" not in path[len(str(tmp_path)) + 1:]


def test_browse_sets_output_and_remembers_folder(dialog, monkeypatch, tmp_path):
    target = tmp_path / "dump.bin"
    monkeypatch.setattr(rdd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
    _select(dialog, READ_MODE_READ_FLASH)
    dialog._browse_output()
    assert dialog.output_edit.text() == str(target)
    assert dialog.settings.value(SETTINGS_KEY_READ_DEFAULT_LOCATION) == str(tmp_path)


def test_browse_cancelled_keeps_value(dialog, monkeypatch):
    monkeypatch.setattr(rdd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    _select(dialog, READ_MODE_EFUSE_SUMMARY)
    before = dialog.output_edit.text()
    dialog._browse_output()
    assert dialog.output_edit.text() == before


def test_read_flash_requires_output_file(dialog, messages):
    _select(dialog, READ_MODE_READ_FLASH)
    dialog.output_edit.clear()
    dialog.run_button.click()
    assert messages["warning"] and FakeWorker.created == []


def test_missing_output_folder_rejected(dialog, messages, tmp_path):
    _select(dialog, READ_MODE_READ_FLASH)
    dialog.output_edit.setText(str(tmp_path / "nope" / "x.bin"))
    dialog.run_button.click()
    assert "does not exist" in messages["warning"][0][2] and FakeWorker.created == []


def test_no_port_rejected(dialog, messages):
    dialog._device.com_port = ""
    dialog.run_button.click()
    assert "no serial port" in messages["warning"][0][2] and FakeWorker.created == []


def test_run_starts_worker_with_arguments(dialog, tmp_path):
    _select(dialog, READ_MODE_READ_FLASH)
    out = tmp_path / "x.bin"
    dialog.output_edit.setText(str(out))
    dialog.address_edit.setText(" 0x2000 ")
    dialog.size_edit.setText("0x100")
    dialog.run_button.click()
    worker = FakeWorker.created[0]
    assert worker.started and not dialog.run_button.isEnabled()
    assert worker.args[1:] == (READ_MODE_READ_FLASH, "0x2000", "0x100", str(out))
    assert dialog.summary_view.toPlainText() == "Running..."


def test_chip_info_run_ignores_output_path(dialog):
    _select(dialog, READ_MODE_CHIP_INFO)
    dialog.run_button.click()
    assert FakeWorker.created[0].args[4] == ""


def test_log_lines_are_appended(dialog):
    dialog._append_output("line 1")
    dialog._append_output("line 2")
    assert dialog.output_view.toPlainText().splitlines() == ["line 1", "line 2"]


def test_chip_info_success_renders_summary(dialog):
    _select(dialog, READ_MODE_CHIP_INFO)
    dialog.run_button.click()
    worker = FakeWorker.created[0]
    worker.log_line.emit("Chip type:          ESP32-D0WDQ6 (revision v1.0)")
    worker.finished_read.emit(True, "Completed successfully (1.0s).", "")
    assert dialog.run_button.isEnabled()
    assert "ESP32-D0WDQ6" in dialog.summary_view.toPlainText()
    assert "Completed successfully" in dialog.output_view.toPlainText()


def test_unrecognised_output_shows_fallback_text(dialog):
    _select(dialog, READ_MODE_FLASH_ID)
    dialog.run_button.click()
    FakeWorker.created[0].finished_read.emit(True, "ok", "")
    assert "no fields could be confidently parsed" in dialog.summary_view.toPlainText()


def test_success_with_output_path_remembers_folder(dialog, tmp_path):
    _select(dialog, READ_MODE_READ_FLASH)
    out = tmp_path / "x.bin"
    dialog.output_edit.setText(str(out))
    dialog.run_button.click()
    FakeWorker.created[0].finished_read.emit(True, "ok", str(out))
    assert "Saved to:" in dialog.output_view.toPlainText()
    assert dialog.settings.value(SETTINGS_KEY_READ_DEFAULT_LOCATION) == str(tmp_path)
    assert "Requested Size" in dialog.summary_view.toPlainText()


def test_security_info_updates_device_runtime_state(dialog):
    _select(dialog, READ_MODE_SECURITY_INFO)
    dialog.run_button.click()
    worker = FakeWorker.created[0]
    worker.log_line.emit("Flash encryption: enabled")
    worker.log_line.emit("Secure boot: disabled")
    worker.finished_read.emit(True, "ok", "")
    assert dialog._device.runtime.flash_encryption_detected is True
    assert dialog._device.runtime.secure_boot_detected is False


def test_failure_shows_error(dialog, messages):
    dialog.run_button.click()
    FakeWorker.created[0].finished_read.emit(False, "boom", "")
    assert "FAILED: boom" in dialog.output_view.toPlainText()
    assert "FAILED: boom" in dialog.summary_view.toPlainText()
    assert messages["critical"] and dialog.run_button.isEnabled()


def test_summary_html_escapes_values(dialog):
    dialog.output_view.setPlainText("Features: <script>x</script>")
    dialog._render_summary(READ_MODE_CHIP_INFO, "")
    assert "<script>" not in dialog.summary_view.toHtml().replace("&lt;script&gt;", "")


def test_save_output_writes_file(dialog, monkeypatch, tmp_path):
    target = tmp_path / "out.txt"
    monkeypatch.setattr(rdd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
    dialog.output_view.setPlainText("hello")
    dialog.save_log_button.click()
    assert target.read_text(encoding="utf-8") == "hello"


def test_save_output_cancel_and_failure(dialog, monkeypatch, messages, tmp_path):
    monkeypatch.setattr(rdd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    dialog._save_log_as_text()
    monkeypatch.setattr(
        rdd.QFileDialog, "getSaveFileName",
        staticmethod(lambda *a, **k: (str(tmp_path / "nodir" / "o.txt"), "")),
    )
    dialog._save_log_as_text()
    assert len(messages["critical"]) == 1


def test_close_cancels_running_worker(dialog):
    dialog.run_button.click()
    worker = FakeWorker.created[0]
    worker.running = True
    dialog.close()
    assert worker.cancelled


def test_close_without_worker(dialog):
    dialog.close()
