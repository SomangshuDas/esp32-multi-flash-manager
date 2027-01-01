"""Tests for app/ui/batch_provision_dialog.py (controller work faked; no hardware)."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QMessageBox

from app.models.device_model import DeviceConfig, SecurityConfig
from app.ui import batch_provision_dialog as bpd
from app.ui.batch_provision_dialog import BatchProvisionDialog
from app.utilities.constants import STATUS_BURNING, STATUS_WAITING


def _dev(name, chip="esp32s3", port="COM1", **sec):
    device = DeviceConfig(name=name, com_port=port, chip_type=chip)
    device.security = SecurityConfig(**sec)
    return device


GOOD = dict(enable_flash_encryption=True, key_source="generate",
            flash_encryption_key_path="/k", flash_encryption_key_block="BLOCK_KEY1")


@pytest.fixture
def env(monkeypatch):
    seen = {"info": [], "confirm": [], "confirm_result": True, "question": QMessageBox.StandardButton.Yes}
    monkeypatch.setattr(bpd.QMessageBox, "information", staticmethod(lambda *a: seen["info"].append(a)))
    monkeypatch.setattr(bpd.QMessageBox, "question", staticmethod(lambda *a, **k: seen["question"]))

    def confirm(parent, lines, show_backup_reminder=False):
        seen["confirm"].append((lines, show_backup_reminder))
        return seen["confirm_result"]

    monkeypatch.setattr(bpd, "confirm_irreversible_burn", confirm)
    return seen


def _make(qtbot, devices, monkeypatch=None):
    dialog = BatchProvisionDialog(devices)
    qtbot.addWidget(dialog)
    started = []
    dialog._controller.start_batch = started.append
    dialog._controller.cancel_all = lambda: started.append("cancel")
    return dialog, started


def test_only_security_enabled_devices_are_candidates(qtbot, env):
    good, bad, plain = _dev("Good", **GOOD), _dev("Bad", chip="auto", **GOOD), _dev("Plain")
    dialog, _ = _make(qtbot, [good, bad, plain])
    assert dialog._eligible == [good]
    assert bad.id in dialog._skip_reasons and plain.id not in dialog._skip_reasons
    assert dialog.table.rowCount() == 2
    assert dialog.table.item(0, 2).text() == STATUS_WAITING
    assert dialog.table.item(1, 2).text().startswith("Skipped:")
    assert "1 device(s) will be skipped" in dialog._summary_text()
    assert dialog.start_button.isEnabled()


def test_nothing_eligible_disables_start(qtbot, env):
    dialog, started = _make(qtbot, [_dev("Plain")])
    assert not dialog.start_button.isEnabled()
    assert "Nothing to provision" in dialog._summary_text()
    dialog._on_start_clicked()
    assert started == [] and env["confirm"] == []


def test_blank_port_shows_dash(qtbot, env):
    dialog, _ = _make(qtbot, [_dev("NoPort", port="", **GOOD)])
    assert dialog.table.item(0, 1).text() == "—"


def test_declined_confirmation_does_not_start(qtbot, env):
    env["confirm_result"] = False
    dialog, started = _make(qtbot, [_dev("A", **GOOD)])
    dialog._on_start_clicked()
    assert started == [] and dialog.start_button.isEnabled()


def test_start_builds_summary_and_starts_batch(qtbot, env, tmp_path):
    key = tmp_path / "k.bin"
    key.write_bytes(b"\x00" * 32)
    sb = tmp_path / "s.pem"
    sb.write_text("pem")
    both = _dev(
        "Both", enable_flash_encryption=True, enable_secure_boot=True, key_source="existing",
        flash_encryption_key_path=str(key), secure_boot_key_path=str(sb),
        flash_encryption_key_block="BLOCK_KEY1", secure_boot_key_block="BLOCK_KEY2",
    )
    dialog, started = _make(qtbot, [both])
    dialog._on_start_clicked()
    lines, backup = env["confirm"][0]
    assert len(lines) == 2 and str(key) in lines[0] and "Secure Boot V" in lines[1]
    assert backup is False
    assert started == [[both]]
    assert not dialog.start_button.isEnabled() and dialog.cancel_all_button.isEnabled()


def test_generated_keys_trigger_backup_reminder(qtbot, env):
    dialog, _ = _make(qtbot, [_dev("Gen", enable_secure_boot=True, key_source="generate",
                                   secure_boot_key_path="/s", secure_boot_key_block="BLOCK_KEY2")])
    dialog._on_start_clicked()
    assert env["confirm"][0][1] is True and "newly generated" in env["confirm"][0][0][0]


def test_status_and_log_routing(qtbot, env):
    device = _dev("Alpha", **GOOD)
    dialog, _ = _make(qtbot, [device])
    dialog._on_status_changed(device.id, STATUS_BURNING)
    assert dialog.table.item(0, 2).text() == STATUS_BURNING
    dialog._on_status_changed("unknown-id", "x")  # ignored

    dialog._on_status_changed(device.id, "custom status")  # no colour mapping
    dialog._on_log_line(device.id, "hello")
    dialog._on_log_line("ghost", "orphan")
    text = dialog.log_view.toPlainText()
    assert "[Alpha] hello" in text and "[ghost] orphan" in text
    dialog._on_device_finished(device.id, True, "ok", 1.0)


def test_status_item_recreated_if_missing(qtbot, env):
    device = _dev("Alpha", **GOOD)
    dialog, _ = _make(qtbot, [device])
    dialog.table.takeItem(0, 2)
    dialog._set_row_status(device.id, STATUS_BURNING)
    assert dialog.table.item(0, 2).text() == STATUS_BURNING


def test_batch_finished_restores_buttons_and_reports(qtbot, env):
    dialog, _ = _make(qtbot, [_dev("A", **GOOD)])
    dialog.start_button.setEnabled(False)
    dialog.cancel_all_button.setEnabled(True)
    dialog._on_batch_finished(1, 2)
    assert dialog.start_button.isEnabled() and not dialog.cancel_all_button.isEnabled()
    assert "1 device(s) provisioned successfully, 2 failed" in env["info"][0][2]


def test_close_while_busy_can_be_vetoed_or_confirmed(qtbot, env):
    dialog, started = _make(qtbot, [_dev("A", **GOOD)])
    dialog._controller.any_busy = lambda: True

    env["question"] = QMessageBox.StandardButton.No
    dialog.close()
    assert "cancel" not in started

    env["question"] = QMessageBox.StandardButton.Yes
    dialog.close()
    assert "cancel" in started


def test_close_when_idle(qtbot, env):
    dialog, _ = _make(qtbot, [_dev("A", **GOOD)])
    dialog.close()
