"""Tests for app/ui/provision_confirm_dialog.py and app/ui/change_preview_dialog.py."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QTableWidget

from app.ui import provision_confirm_dialog as pcd
from app.ui.change_preview_dialog import ChangePreviewDialog
from app.ui.provision_confirm_dialog import ProvisionConfirmDialog, confirm_irreversible_burn
from app.utilities.constants import PROVISION_CONFIRM_PHRASE


def _ok_enabled(dialog) -> bool:
    return dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()


class TestProvisionConfirmDialog:
    def test_ok_disabled_until_checkbox_and_exact_phrase(self, qtbot):
        dialog = ProvisionConfirmDialog(["burn key"])
        qtbot.addWidget(dialog)
        assert not _ok_enabled(dialog)

        dialog.ack_checkbox.setChecked(True)
        assert not _ok_enabled(dialog)  # phrase still missing

        dialog.phrase_edit.setText("wrong phrase")
        assert not _ok_enabled(dialog)

        dialog.phrase_edit.setText(f"  {PROVISION_CONFIRM_PHRASE}  ")  # surrounding spaces tolerated
        assert _ok_enabled(dialog)

        dialog.ack_checkbox.setChecked(False)
        assert not _ok_enabled(dialog)

    def test_phrase_alone_is_not_enough(self, qtbot):
        dialog = ProvisionConfirmDialog([])
        qtbot.addWidget(dialog)
        dialog.phrase_edit.setText(PROVISION_CONFIRM_PHRASE)
        assert not _ok_enabled(dialog)

    def test_summary_lines_are_rendered(self, qtbot):
        dialog = ProvisionConfirmDialog(["first step", "second step"])
        qtbot.addWidget(dialog)
        text = " ".join(label.text() for label in dialog.findChildren(QLabel))
        assert "first step" in text and "second step" in text

    def test_no_summary_label_when_no_lines(self, qtbot):
        dialog = ProvisionConfirmDialog([])
        qtbot.addWidget(dialog)
        assert not any("About to run" in label.text() for label in dialog.findChildren(QLabel))

    def test_backup_reminder_adds_a_third_requirement(self, qtbot):
        dialog = ProvisionConfirmDialog(["x"], show_backup_reminder=True)
        qtbot.addWidget(dialog)
        assert dialog.backup_ack_checkbox is not None

        dialog.ack_checkbox.setChecked(True)
        dialog.phrase_edit.setText(PROVISION_CONFIRM_PHRASE)
        assert not _ok_enabled(dialog)  # key backup not acknowledged yet
        dialog.backup_ack_checkbox.setChecked(True)
        assert _ok_enabled(dialog)

    def test_no_backup_checkbox_by_default(self, qtbot):
        dialog = ProvisionConfirmDialog(["x"])
        qtbot.addWidget(dialog)
        assert dialog.backup_ack_checkbox is None

    def test_confirm_wrapper_reflects_dialog_result(self, qtbot, monkeypatch):
        monkeypatch.setattr(ProvisionConfirmDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
        assert confirm_irreversible_burn(None, ["x"]) is True
        monkeypatch.setattr(ProvisionConfirmDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
        assert confirm_irreversible_burn(None, ["x"], show_backup_reminder=True) is False

    def test_wrapper_is_exported(self):
        assert pcd.confirm_irreversible_burn is confirm_irreversible_burn


class TestChangePreviewDialog:
    CHANGES = [
        ("id1", "Bench 1", "115200", "921600"),
        ("id2", "Bench 2", "230400", "921600"),
    ]

    def test_table_lists_every_change(self, qtbot):
        dialog = ChangePreviewDialog("Preview", self.CHANGES)
        qtbot.addWidget(dialog)
        table = dialog.findChild(QTableWidget)
        assert dialog.windowTitle() == "Preview"
        assert table.rowCount() == 2 and table.columnCount() == 3
        assert [table.item(0, c).text() for c in range(3)] == ["Bench 1", "115200", "921600"]
        assert table.item(1, 0).text() == "Bench 2"

    def test_summary_counts_devices(self, qtbot):
        dialog = ChangePreviewDialog("Preview", self.CHANGES)
        qtbot.addWidget(dialog)
        assert any("2 device(s) will change" in label.text() for label in dialog.findChildren(QLabel))

    def test_apply_and_cancel_buttons(self, qtbot):
        dialog = ChangePreviewDialog("Preview", self.CHANGES)
        qtbot.addWidget(dialog)
        buttons = dialog.findChild(QDialogButtonBox)
        assert buttons.button(QDialogButtonBox.StandardButton.Ok).text() == "Apply"

        buttons.button(QDialogButtonBox.StandardButton.Ok).click()
        assert dialog.result() == QDialog.DialogCode.Accepted

    def test_cancel_rejects(self, qtbot):
        dialog = ChangePreviewDialog("Preview", self.CHANGES)
        qtbot.addWidget(dialog)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()
        assert dialog.result() == QDialog.DialogCode.Rejected

    def test_empty_change_list_is_tolerated(self, qtbot):
        dialog = ChangePreviewDialog("Nothing", [])
        qtbot.addWidget(dialog)
        assert dialog.findChild(QTableWidget).rowCount() == 0
