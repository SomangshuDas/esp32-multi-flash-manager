"""Tests for app/ui/firmware_panel.py (file dialogs and the merge dialog replaced by stubs)."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QDialog

from app.models.device_model import DeviceConfig
from app.models.firmware_model import FirmwareEntry
from app.ui import firmware_panel as fp
from app.ui.firmware_panel import COL_ADDRESS, COL_ENABLED, FirmwarePanel
from app.utilities.constants import (
    MERGE_POST_ACTION_ADD_DESELECT,
    MERGE_POST_ACTION_ADD_REMOVE,
    MERGE_POST_ACTION_NONE,
)


def _entry(tmp_path, name, address, content=b"\x01" * 16):
    path = tmp_path / name
    path.write_bytes(content)
    entry = FirmwareEntry(file_path=str(path), address=address)
    entry.refresh()
    return entry


@pytest.fixture
def boxes(monkeypatch):
    seen = {"warning": [], "information": []}
    for name in seen:
        monkeypatch.setattr(fp.QMessageBox, name, staticmethod(lambda *a, n=name: seen[n].append(a)))
    return seen


@pytest.fixture
def setup(qtbot, tmp_path, boxes):
    device = DeviceConfig(name="Dev", com_port="COM1", chip_type="esp32")
    device.add_firmware(_entry(tmp_path, "boot.bin", "0x1000"))
    device.add_firmware(_entry(tmp_path, "app.bin", "0x10000"))
    panel = FirmwarePanel()
    qtbot.addWidget(panel)
    panel.set_device(device)
    return panel, device


def _select(panel, row):
    panel.table.selectRow(row)


def test_no_device_disables_everything(qtbot):
    panel = FirmwarePanel()
    qtbot.addWidget(panel)
    assert "no device selected" in panel.title_label.text()
    assert not panel.add_button.isEnabled() and not panel.table.isEnabled()
    panel._add_bin()
    panel._remove_selected()
    panel._duplicate_selected()
    panel._move_selected(1)
    panel._import_folder()
    panel._open_merge_dialog()


def test_table_shows_entries(setup):
    panel, device = setup
    assert "Dev" in panel.title_label.text() and panel.table.rowCount() == 2
    assert panel.table.item(0, 1).text() == "boot.bin"
    assert panel.table.item(0, COL_ADDRESS).text() == "0x1000"
    assert panel.table.item(0, 5).text() == "OK"


def test_missing_and_changed_files_are_flagged(setup, tmp_path):
    panel, device = setup
    device.firmware[0].missing = True
    device.firmware[1].md5_changed = True
    panel._reload_table()
    assert panel.table.item(0, 5).text() == "Missing!"
    assert "(changed!)" in panel.table.item(1, 4).text()
    assert panel.table.item(1, 4).toolTip()


def test_factory_lock_disables_editing_but_keeps_list(setup):
    panel, _ = setup
    panel.set_factory_locked(True)
    assert not panel.add_button.isEnabled() and panel.table.rowCount() == 2
    panel.set_factory_locked(False)
    assert panel.add_button.isEnabled()


def test_set_supported_chips(setup):
    panel, _ = setup
    panel.set_supported_chips(["auto", "esp32"])
    assert panel._supported_chips == ["auto", "esp32"]


def test_toggle_enabled_checkbox(qtbot, setup):
    panel, device = setup
    with qtbot.waitSignal(panel.firmware_changed, timeout=1000):
        panel.table.item(0, COL_ENABLED).setCheckState(Qt.CheckState.Unchecked)
    assert device.firmware[0].enabled is False


def test_valid_address_edit_is_normalised(qtbot, setup):
    panel, device = setup
    with qtbot.waitSignal(panel.firmware_changed, timeout=1000):
        panel.table.item(0, COL_ADDRESS).setText("0X2000")
    assert device.firmware[0].address == "0x2000"


def test_invalid_address_is_rejected_and_reverted(setup, boxes):
    panel, device = setup
    panel.table.item(0, COL_ADDRESS).setText("not-hex")
    assert boxes["warning"] and device.firmware[0].address == "0x1000"
    assert panel.table.item(0, COL_ADDRESS).text() == "0x1000"


def test_item_changed_for_unknown_entry_or_device_is_ignored(setup):
    panel, device = setup
    device.firmware.clear()
    panel.table.item(0, COL_ENABLED).setCheckState(Qt.CheckState.Unchecked)  # entry no longer exists
    panel._device = None
    panel._on_item_changed(panel.table.item(0, COL_ENABLED))


def test_add_bin(qtbot, setup, monkeypatch, tmp_path):
    panel, device = setup
    extra = _entry(tmp_path, "extra.bin", "0x0").file_path
    monkeypatch.setattr(fp.QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: ([extra], "")))
    with qtbot.waitSignal(panel.firmware_changed, timeout=1000):
        panel.add_button.click()
    assert len(device.firmware) == 3 and device.firmware[-1].address == "0x0"

    monkeypatch.setattr(fp.QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: ([], "")))
    panel._add_bin()
    assert len(device.firmware) == 3


@pytest.mark.parametrize("add", ["dialog", "drop"])
def test_added_bins_get_detected_addresses(qtbot, setup, monkeypatch, tmp_path, add):
    panel, device = setup
    device.firmware.clear()
    paths = [_entry(tmp_path, name, "0x0").file_path for name in ("firmware.bin", "partitions.bin")]
    if add == "dialog":
        monkeypatch.setattr(fp.QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: (paths, "")))
        panel._add_bin()
    else:
        _drop(panel, paths)
    assert [e.address for e in device.firmware] == ["0x8000", "0x10000"]


def test_remove_deletes_every_selected_row(setup):
    panel, device = setup
    panel.table.selectAll()
    panel._remove_selected()
    assert device.firmware == []


def test_remove_duplicate_move_need_selection(setup):
    panel, device = setup
    panel.table.clearSelection()
    panel._remove_selected()
    panel._duplicate_selected()
    panel._move_selected(1)
    assert len(device.firmware) == 2


def test_remove_selected(qtbot, setup):
    panel, device = setup
    _select(panel, 0)
    with qtbot.waitSignal(panel.firmware_changed, timeout=1000):
        panel.remove_button.click()
    assert [e.file_name for e in device.firmware] == ["app.bin"]


def test_duplicate_selected(setup):
    panel, device = setup
    _select(panel, 1)
    panel.duplicate_button.click()
    assert len(device.firmware) == 3


def test_move_down_and_up(setup):
    panel, device = setup
    _select(panel, 0)
    panel.move_down_button.click()
    assert [e.file_name for e in device.firmware] == ["app.bin", "boot.bin"]
    _select(panel, 1)
    panel.move_up_button.click()
    assert [e.file_name for e in device.firmware] == ["boot.bin", "app.bin"]


def test_import_folder(qtbot, setup, monkeypatch, tmp_path, boxes):
    panel, device = setup
    folder = tmp_path / "fw"
    folder.mkdir()
    (folder / "bootloader.bin").write_bytes(b"\x01" * 8)
    (folder / "partitions.bin").write_bytes(b"\x01" * 8)

    monkeypatch.setattr(fp.QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: ""))
    panel._import_folder()
    assert len(device.firmware) == 2

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(fp.QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(empty)))
    panel._import_folder()
    assert boxes["information"] and len(device.firmware) == 2

    monkeypatch.setattr(fp.QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(folder)))
    with qtbot.waitSignal(panel.firmware_changed, timeout=1000):
        panel.import_folder_button.click()
    assert len(device.firmware) > 2


class FakeMergeDialog:
    result = QDialog.DialogCode.Accepted
    merged = None
    action = MERGE_POST_ACTION_NONE
    sources: list = []

    def __init__(self, device, chips, parent=None):
        self.chips = chips

    def exec(self):
        return FakeMergeDialog.result

    def merged_entry(self):
        return FakeMergeDialog.merged

    def post_action(self):
        return FakeMergeDialog.action

    def source_entry_ids(self):
        return FakeMergeDialog.sources


@pytest.fixture
def merge(monkeypatch):
    monkeypatch.setattr(fp, "MergeBinDialog", FakeMergeDialog)
    FakeMergeDialog.result = QDialog.DialogCode.Accepted
    FakeMergeDialog.merged = None
    FakeMergeDialog.action = MERGE_POST_ACTION_NONE
    FakeMergeDialog.sources = []
    return FakeMergeDialog


def test_merge_with_no_firmware_shows_hint(qtbot, boxes):
    panel = FirmwarePanel()
    qtbot.addWidget(panel)
    panel.set_device(DeviceConfig(name="Empty", com_port="COM1"))
    panel._open_merge_dialog()
    assert "Add firmware files" in boxes["information"][0][2]


def test_merge_cancelled_or_no_entry(setup, merge):
    panel, device = setup
    merge.result = QDialog.DialogCode.Rejected
    panel.merge_button.click()
    merge.result = QDialog.DialogCode.Accepted
    merge.merged = None
    panel.merge_button.click()
    assert len(device.firmware) == 2


def test_merge_action_none_leaves_settings(setup, merge, tmp_path):
    panel, device = setup
    merge.merged = _entry(tmp_path, "merged.bin", "0x0")
    panel._open_merge_dialog()
    assert len(device.firmware) == 2


def test_merge_add_and_remove_sources(qtbot, setup, merge, tmp_path):
    panel, device = setup
    merge.merged = _entry(tmp_path, "merged.bin", "0x0")
    merge.action = MERGE_POST_ACTION_ADD_REMOVE
    merge.sources = [e.id for e in device.firmware]
    with qtbot.waitSignal(panel.firmware_changed, timeout=1000):
        panel._open_merge_dialog()
    assert [e.file_name for e in device.firmware] == ["merged.bin"]


def test_merge_add_and_deselect_sources(setup, merge, tmp_path):
    panel, device = setup
    merge.merged = _entry(tmp_path, "merged.bin", "0x0")
    merge.action = MERGE_POST_ACTION_ADD_DESELECT
    merge.sources = [device.firmware[0].id]
    panel._open_merge_dialog()
    assert len(device.firmware) == 3
    assert device.firmware[0].enabled is False and device.firmware[1].enabled is True


def test_merge_add_only(setup, merge, tmp_path):
    panel, device = setup
    merge.merged = _entry(tmp_path, "merged.bin", "0x0")
    merge.action = "add_only"
    merge.sources = [device.firmware[0].id]
    panel._open_merge_dialog()
    assert len(device.firmware) == 3 and all(e.enabled for e in device.firmware)


# ----------------------------------------------------------------------
# drag & drop
# ----------------------------------------------------------------------
def _drop(panel, urls):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(u) if isinstance(u, str) else u for u in urls])
    event = QDropEvent(QPointF(1, 1), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    panel.dropEvent(event)


class _DragEvent:
    """Minimal stand-in for QDragEnterEvent (its real constructor is
    deprecated in PySide6 and emits a DeprecationWarning)."""

    def __init__(self, mime):
        self._mime = mime
        self.accepted = False

    def mimeData(self):  # noqa: N802
        return self._mime

    def acceptProposedAction(self):  # noqa: N802
        self.accepted = True

    def accept(self):
        self.accepted = True


def test_drag_enter_accepts_urls_only(setup):
    panel, _ = setup
    urls = QMimeData()
    urls.setUrls([QUrl.fromLocalFile("/tmp/x.bin")])
    accepted = _DragEvent(urls)
    panel.dragEnterEvent(accepted)
    assert accepted.accepted

    text = QMimeData()
    text.setText("hello")
    rejected = _DragEvent(text)
    panel.dragEnterEvent(rejected)
    assert not rejected.accepted


def test_drop_bin_folder_and_junk(qtbot, setup, tmp_path):
    panel, device = setup
    single = _entry(tmp_path, "dropped.bin", "0x0").file_path
    junk = tmp_path / "notes.txt"
    junk.write_text("x")
    folder = tmp_path / "dropdir"
    folder.mkdir()
    (folder / "bootloader.bin").write_bytes(b"\x01" * 8)

    with qtbot.waitSignal(panel.firmware_changed, timeout=1000):
        _drop(panel, [single, str(junk), str(folder), QUrl("http://example.com/x.bin")])
    names = [e.file_name for e in device.firmware]
    assert "dropped.bin" in names and "bootloader.bin" in names and "notes.txt" not in names


def test_drop_only_junk_changes_nothing(setup, tmp_path):
    panel, device = setup
    junk = tmp_path / "notes.txt"
    junk.write_text("x")
    _drop(panel, [str(junk)])
    assert len(device.firmware) == 2


def test_drop_without_device_is_ignored(qtbot, tmp_path):
    panel = FirmwarePanel()
    qtbot.addWidget(panel)
    _drop(panel, [str(tmp_path / "x.bin")])
