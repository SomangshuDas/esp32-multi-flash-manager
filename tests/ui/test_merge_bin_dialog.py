"""Tests for app/ui/merge_bin_dialog.py (MergeWorker replaced by a fake)."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QDialog, QMessageBox

from app.firmware_manager.bin_merge import MergeIssue, MergeReport, MergeResult, MergeSeverity
from app.models.device_model import DeviceConfig
from app.models.firmware_model import FirmwareEntry
from app.ui import merge_bin_dialog as mbd
from app.ui.merge_bin_dialog import COL_INCLUDE, MergeBinDialog
from app.utilities.constants import SETTINGS_KEY_MERGE_DEFAULT_FILENAME, SETTINGS_KEY_MERGE_DEFAULT_LOCATION


class FakeWorker(QObject):
    log_line = Signal(str)
    merge_finished = Signal(object)
    created: list = []

    def __init__(self, entries, chip, output, mode, freq, size, parent=None):
        super().__init__(parent)
        self.args = (entries, chip, output, mode, freq, size)
        self.started = self.cancelled = self.running = False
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
def boxes(monkeypatch):
    seen = {"information": [], "warning": [], "critical": [], "answer": QMessageBox.StandardButton.Yes}
    for name in ("information", "warning", "critical"):
        monkeypatch.setattr(mbd.QMessageBox, name, staticmethod(lambda *a, n=name: seen[n].append(a)))
    monkeypatch.setattr(mbd.QMessageBox, "question", staticmethod(lambda *a, **k: seen["answer"]))
    return seen


@pytest.fixture
def device(tmp_path):
    device = DeviceConfig(name="Dev", com_port="COM1", chip_type="esp32s3",
                          flash_mode="dio", flash_frequency="80m", flash_size="4MB")
    for name, address in (("bootloader.bin", "0x1000"), ("partitions.bin", "0x8000"), ("app.bin", "0x10000")):
        path = tmp_path / name
        path.write_bytes(b"\x01" * 32)
        entry = FirmwareEntry(file_path=str(path), address=address)
        entry.refresh()
        device.add_firmware(entry)
    return device


@pytest.fixture
def dialog(qtbot, device, boxes, monkeypatch, tmp_path):
    FakeWorker.created.clear()
    monkeypatch.setattr(mbd, "MergeWorker", FakeWorker)
    dlg = MergeBinDialog(device, ["auto", "esp32", "esp32s3"])
    qtbot.addWidget(dlg)
    dlg.output_edit.setText(str(tmp_path / "merged.bin"))
    return dlg


def _report(*issues):
    return MergeReport(issues=list(issues))


def test_table_and_chip_defaults(dialog, device):
    assert dialog.table.rowCount() == 3
    assert [dialog.chip_combo.itemText(i) for i in range(dialog.chip_combo.count())] == ["esp32", "esp32s3"]
    assert dialog.chip_combo.currentText() == "esp32s3"
    assert len(dialog._selected_entries()) == 3


def test_only_auto_chip_falls_back_to_device_chip(qtbot, device, boxes):
    dlg = MergeBinDialog(device, ["auto"])
    qtbot.addWidget(dlg)
    assert dlg.chip_combo.currentText() == "esp32s3"


def test_unchecked_rows_are_excluded(dialog):
    dialog.table.item(0, COL_INCLUDE).setCheckState(Qt.CheckState.Unchecked)
    assert len(dialog._selected_entries()) == 2


def test_default_output_path_uses_saved_settings(dialog, tmp_path):
    dialog.settings.setValue(SETTINGS_KEY_MERGE_DEFAULT_FILENAME, "custom.bin")
    dialog.settings.setValue(SETTINGS_KEY_MERGE_DEFAULT_LOCATION, str(tmp_path))
    assert dialog._default_output_path() == str(tmp_path / "custom.bin")


def test_default_output_path_falls_back_to_firmware_folder(dialog, tmp_path):
    dialog.settings.setValue(SETTINGS_KEY_MERGE_DEFAULT_LOCATION, "")
    assert dialog._default_output_path().startswith(str(tmp_path))


def test_browse_output(dialog, monkeypatch, tmp_path):
    monkeypatch.setattr(mbd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(tmp_path / "x.bin"), "")))
    dialog._browse_output()
    assert dialog.output_edit.text() == str(tmp_path / "x.bin")
    monkeypatch.setattr(mbd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    dialog._browse_output()
    assert dialog.output_edit.text() == str(tmp_path / "x.bin")


class TestValidation:
    def test_clean_report(self, dialog, monkeypatch, boxes):
        monkeypatch.setattr(mbd, "validate_merge_entries", lambda *a: _report())
        assert dialog._run_validation(silent_if_ok=False) is True
        assert "No issues found" in dialog.status_label.text() and boxes["information"]
        boxes["information"].clear()
        assert dialog._run_validation(silent_if_ok=True) is True
        assert boxes["information"] == []

    def test_errors_block_and_warn(self, dialog, monkeypatch, boxes):
        monkeypatch.setattr(mbd, "validate_merge_entries",
                            lambda *a: _report(MergeIssue(MergeSeverity.ERROR, "bad thing")))
        dialog.validate_button.click()
        assert "bad thing" in dialog.status_label.text() and boxes["warning"]
        boxes["warning"].clear()
        assert dialog._run_validation(silent_if_ok=True) is False
        assert boxes["warning"] == []

    def test_warnings_do_not_block(self, dialog, monkeypatch):
        monkeypatch.setattr(mbd, "validate_merge_entries",
                            lambda *a: _report(MergeIssue(MergeSeverity.WARNING, "hmm")))
        assert dialog._run_validation(silent_if_ok=False) is True
        assert "hmm" in dialog.status_label.text()

    def test_real_validator_rejects_empty_selection(self, dialog, boxes):
        for row in range(dialog.table.rowCount()):
            dialog.table.item(row, COL_INCLUDE).setCheckState(Qt.CheckState.Unchecked)
        dialog.merge_button.click()
        assert boxes["warning"] and FakeWorker.created == []


class TestMerge:
    def test_errors_prevent_merge(self, dialog, monkeypatch, boxes):
        monkeypatch.setattr(mbd, "validate_merge_entries",
                            lambda *a: _report(MergeIssue(MergeSeverity.ERROR, "nope")))
        dialog._on_merge_clicked()
        assert "Cannot Merge" in boxes["warning"][0][1] and FakeWorker.created == []

    def test_warnings_can_be_declined(self, dialog, monkeypatch, boxes):
        monkeypatch.setattr(mbd, "validate_merge_entries",
                            lambda *a: _report(MergeIssue(MergeSeverity.WARNING, "hmm")))
        boxes["answer"] = QMessageBox.StandardButton.No
        dialog._on_merge_clicked()
        assert FakeWorker.created == []

    def test_clean_merge_starts_worker_with_device_flash_options(self, dialog, monkeypatch):
        monkeypatch.setattr(mbd, "validate_merge_entries", lambda *a: _report())
        dialog._on_merge_clicked()
        worker = FakeWorker.created[0]
        assert worker.started
        assert worker.args[1] == "esp32s3" and worker.args[3:] == ("dio", "80m", "4MB")
        assert not dialog.merge_button.isEnabled() and dialog.merge_progress.isVisibleTo(dialog)
        assert dialog.cancel_merge_button.isVisibleTo(dialog)

    def test_warnings_accepted_still_merge(self, dialog, monkeypatch):
        monkeypatch.setattr(mbd, "validate_merge_entries",
                            lambda *a: _report(MergeIssue(MergeSeverity.WARNING, "hmm")))
        dialog._on_merge_clicked()
        assert FakeWorker.created

    def test_log_lines_update_status(self, dialog, monkeypatch):
        monkeypatch.setattr(mbd, "validate_merge_entries", lambda *a: _report())
        dialog._on_merge_clicked()
        FakeWorker.created[0].log_line.emit("x" * 500)
        assert dialog.status_label.text().startswith("Merging...") and len(dialog.status_label.text()) <= 200

    def test_cancel_button(self, dialog, monkeypatch):
        dialog._on_cancel_merge_clicked()  # no worker
        monkeypatch.setattr(mbd, "validate_merge_entries", lambda *a: _report())
        dialog._on_merge_clicked()
        dialog.cancel_merge_button.click()
        assert FakeWorker.created[0].cancelled and not dialog.cancel_merge_button.isEnabled()

    def test_success_accepts_dialog_and_exposes_result(self, dialog, monkeypatch, boxes, tmp_path):
        monkeypatch.setattr(mbd, "validate_merge_entries", lambda *a: _report())
        out = tmp_path / "merged.bin"
        out.write_bytes(b"\x02" * 64)
        dialog._on_merge_clicked()
        FakeWorker.created[0].merge_finished.emit(MergeResult(True, str(out), ["x"], ""))
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.merged_entry().file_size == 64 and dialog.merged_entry().address == "0x0"
        assert len(dialog.source_entry_ids()) == 3
        assert boxes["information"] and dialog.post_action() in mbd.MERGE_POST_ACTIONS

    def test_failure_shows_error_with_tail_of_output(self, dialog, monkeypatch, boxes):
        monkeypatch.setattr(mbd, "validate_merge_entries", lambda *a: _report())
        dialog._on_merge_clicked()
        FakeWorker.created[0].merge_finished.emit(MergeResult(False, "o", ["x"], "tool output", "it broke"))
        assert "Merge failed: it broke" in dialog.status_label.text()
        assert "tool output" in boxes["critical"][0][2] and dialog.merge_button.isEnabled()
        assert dialog.merged_entry() is None

    def test_cancelled_merge_is_quiet(self, dialog, monkeypatch, boxes):
        monkeypatch.setattr(mbd, "validate_merge_entries", lambda *a: _report())
        dialog._on_merge_clicked()
        FakeWorker.created[0].merge_finished.emit(MergeResult(False, "o", ["x"], "", "Merge cancelled by user."))
        assert boxes["critical"] == []

    def test_source_ids_empty_before_merge(self, dialog):
        assert dialog.source_entry_ids() == []


class TestReject:
    def test_reject_without_worker(self, dialog):
        dialog.reject()
        assert dialog.result() == QDialog.DialogCode.Rejected

    def test_reject_while_running_can_be_vetoed_or_confirmed(self, dialog, monkeypatch, boxes):
        monkeypatch.setattr(mbd, "validate_merge_entries", lambda *a: _report())
        dialog._on_merge_clicked()
        worker = FakeWorker.created[0]
        worker.running = True

        boxes["answer"] = QMessageBox.StandardButton.No
        dialog.reject()
        assert not worker.cancelled

        boxes["answer"] = QMessageBox.StandardButton.Yes
        dialog.reject()
        assert worker.cancelled
