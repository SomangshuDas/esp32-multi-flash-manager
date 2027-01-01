"""Tests for app/ui/provision_dialog.py (ProvisionWorker replaced by a fake)."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox

from app.models.device_model import DeviceConfig, SecurityConfig
from app.ui import provision_dialog as pdlg
from app.ui.provision_dialog import ProvisionDialog
from app.utilities.constants import STATUS_BURNING


class FakeWorker(QObject):
    status_changed = Signal(str, str)
    log_line = Signal(str, str)
    finished_provision = Signal(str, bool, str, float)
    created: list = []

    def __init__(self, device):
        super().__init__()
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
def env(qtbot, monkeypatch):
    FakeWorker.created.clear()
    seen = {"critical": [], "info": [], "confirm": [], "confirm_result": True, "question": QMessageBox.StandardButton.Yes}
    monkeypatch.setattr(pdlg, "ProvisionWorker", FakeWorker)
    monkeypatch.setattr(pdlg.QMessageBox, "critical", staticmethod(lambda *a: seen["critical"].append(a)))
    monkeypatch.setattr(pdlg.QMessageBox, "information", staticmethod(lambda *a: seen["info"].append(a)))
    monkeypatch.setattr(pdlg.QMessageBox, "question", staticmethod(lambda *a, **k: seen["question"]))

    def confirm(parent, lines, show_backup_reminder=False):
        seen["confirm"].append((lines, show_backup_reminder))
        return seen["confirm_result"]

    monkeypatch.setattr(pdlg, "confirm_irreversible_burn", confirm)
    seen["make"] = lambda **sec: _make(qtbot, **sec)
    return seen


def _make(qtbot, chip="esp32s3", **sec):
    device = DeviceConfig(name="Dev", com_port="COM4", chip_type=chip)
    device.security = SecurityConfig(**sec)
    dialog = ProvisionDialog(device)
    qtbot.addWidget(dialog)
    return dialog


def test_validation_errors_block_provisioning(env):
    dialog = env["make"](chip="auto", enable_secure_boot=True, key_source="generate")
    dialog.start_button.click()
    assert env["critical"] and "Resolve the following" in env["critical"][0][2]
    assert env["confirm"] == [] and FakeWorker.created == []


def test_declined_confirmation_does_not_start(env):
    env["confirm_result"] = False
    dialog = env["make"](enable_flash_encryption=True, key_source="generate",
                         flash_encryption_key_path="/k", flash_encryption_key_block="BLOCK_KEY1")
    dialog.start_button.click()
    assert len(env["confirm"]) == 1 and FakeWorker.created == []


def test_summary_covers_both_features_and_backup_reminder(env):
    dialog = env["make"](
        enable_flash_encryption=True, enable_secure_boot=True, key_source="generate",
        flash_encryption_key_path="/k", secure_boot_key_path="/s",
        flash_encryption_key_block="BLOCK_KEY1", secure_boot_key_block="BLOCK_KEY2",
    )
    dialog.start_button.click()
    lines, backup = env["confirm"][0]
    assert any("Flash Encryption" in l and "newly generated" in l for l in lines)
    assert any("Secure Boot V" in l for l in lines)
    assert backup is True


def test_existing_keys_name_the_file_and_skip_backup_reminder(env, tmp_path):
    key = tmp_path / "k.bin"
    key.write_bytes(b"\x00" * 32)
    sb = tmp_path / "s.pem"
    sb.write_text("pem")
    dialog = env["make"](
        enable_flash_encryption=True, enable_secure_boot=True, key_source="existing",
        flash_encryption_key_path=str(key), secure_boot_key_path=str(sb),
        flash_encryption_key_block="BLOCK_KEY1", secure_boot_key_block="BLOCK_KEY2",
    )
    dialog.start_button.click()
    lines, backup = env["confirm"][0]
    assert any(str(key) in l for l in lines) and any(str(sb) in l for l in lines)
    assert backup is False


def test_accepted_run_wires_worker_signals(env):
    dialog = env["make"](enable_flash_encryption=True, key_source="generate",
                         flash_encryption_key_path="/k", flash_encryption_key_block="BLOCK_KEY1")
    dialog.start_button.click()
    worker = FakeWorker.created[0]
    assert worker.started and not dialog.start_button.isEnabled()

    worker.status_changed.emit("id", STATUS_BURNING)
    worker.log_line.emit("id", "burning...")
    assert dialog.status_label.text() == STATUS_BURNING
    assert "burning..." in dialog.log_view.toPlainText()

    worker.finished_provision.emit("id", True, "all good", 1.0)
    assert dialog.start_button.isEnabled() and env["info"][0][2] == "all good"


def test_failed_run_reports_error(env):
    dialog = env["make"](enable_flash_encryption=True, key_source="generate",
                         flash_encryption_key_path="/k", flash_encryption_key_block="BLOCK_KEY1")
    dialog.start_button.click()
    FakeWorker.created[0].finished_provision.emit("id", False, "nope", 1.0)
    assert env["critical"][-1][2] == "nope"


def test_unknown_status_uses_neutral_colour(env):
    dialog = env["make"]()
    dialog._set_status("???")
    assert "#8a8f98" in dialog.status_label.styleSheet()


def _start(env):
    dialog = env["make"](enable_flash_encryption=True, key_source="generate",
                         flash_encryption_key_path="/k", flash_encryption_key_block="BLOCK_KEY1")
    dialog.start_button.click()
    worker = FakeWorker.created[0]
    worker.running = True
    return dialog, worker


def test_close_while_running_can_be_vetoed(env):
    dialog, worker = _start(env)
    env["question"] = QMessageBox.StandardButton.No
    dialog.close()
    assert not worker.cancelled


def test_close_while_running_cancels_when_confirmed(env):
    dialog, worker = _start(env)
    dialog.close()
    assert worker.cancelled


def test_close_when_idle(env):
    env["make"]().close()
