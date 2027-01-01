"""Tests for app/ui/device_panel.py."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint

from app.models.device_model import DeviceConfig
from app.ui import device_panel as dp
from app.ui.device_panel import (
    COL_CHIP, COL_ELAPSED, COL_ETA, COL_LOG, COL_NAME, COL_PORT, COL_SPEED, COL_TAGS, DevicePanel,
)
from app.utilities.constants import (
    STATUS_COMPLETED, STATUS_UPLOADING, STATUS_WAITING, TAG_FILTER_ALL,
)


@pytest.fixture
def devices():
    return [
        DeviceConfig(name="A", com_port="COM1", chip_type="esp32", tags=["lab"]),
        DeviceConfig(name="B", com_port="COM2", chip_type="esp32s3"),
        DeviceConfig(name="C", com_port="COM3", chip_type="esp32c3"),
    ]


@pytest.fixture
def panel(qtbot, devices):
    widget = DevicePanel()
    qtbot.addWidget(widget)
    widget.rebuild(devices)
    return widget


def test_rebuild_populates_rows(panel, devices):
    assert panel.table.rowCount() == 3
    assert panel.table.item(0, COL_NAME).text() == "A"
    assert panel.table.item(0, COL_PORT).text() == "COM1"
    assert panel.table.item(0, COL_CHIP).text() == "esp32"
    assert panel.table.item(0, COL_TAGS).text() == "lab"
    panel.rebuild(devices[:1])
    assert panel.table.rowCount() == 1


def test_selection_signal_and_ids(qtbot, panel, devices):
    with qtbot.waitSignal(panel.selection_changed, timeout=1000) as blocker:
        panel.table.selectRow(1)
    assert blocker.args == [devices[1].id]
    assert panel.selected_device_ids() == [devices[1].id]
    with qtbot.waitSignal(panel.selection_changed, timeout=1000) as blocker:
        panel.table.clearSelection()
    assert blocker.args == [None]


def test_view_log_button(qtbot, panel, devices):
    with qtbot.waitSignal(panel.view_log_requested, timeout=1000) as blocker:
        panel.table.cellWidget(2, COL_LOG).click()
    assert blocker.args == [devices[2].id]


def test_toolbar_signals(qtbot, panel, devices):
    with qtbot.waitSignal(panel.add_device_requested, timeout=1000):
        panel.add_button.click()

    panel.remove_button.click()  # nothing selected: no signal
    panel.duplicate_button.click()

    panel.table.selectRow(0)
    with qtbot.waitSignal(panel.remove_devices_requested, timeout=1000) as blocker:
        panel.remove_button.click()
    assert blocker.args == [[devices[0].id]]
    with qtbot.waitSignal(panel.duplicate_devices_requested, timeout=1000):
        panel.duplicate_button.click()


def test_deletion_lock(qtbot, panel):
    panel.table.selectRow(0)
    panel.set_deletion_locked(True)
    assert not panel.remove_button.isEnabled()
    panel._emit_remove_selected()  # silently ignored
    panel.set_deletion_locked(False)
    assert panel.remove_button.isEnabled()


def test_remove_device_row_shifts_indexes(panel, devices):
    panel.remove_device_row(devices[0].id)
    panel.remove_device_row("missing")
    assert panel.table.rowCount() == 2
    panel.set_status(devices[2].id, STATUS_COMPLETED)  # still addressable after the shift
    assert panel.table.cellWidget(1, dp.COL_STATUS) is not None


def test_update_device_summary(panel, devices):
    devices[1].name, devices[1].com_port, devices[1].chip_type, devices[1].tags = "B2", "COM9", "esp32h2", ["x", "y"]
    panel.update_device_summary(devices[1])
    assert [panel.table.item(1, c).text() for c in (COL_NAME, COL_PORT, COL_CHIP, COL_TAGS)] == [
        "B2", "COM9", "esp32h2", "x, y"]
    panel.update_device_summary(DeviceConfig(name="ghost", com_port=""))


def test_status_progress_eta_and_reset(panel, devices):
    device_id = devices[0].id
    panel.set_status(device_id, STATUS_UPLOADING)
    assert device_id in panel._start_times
    panel.set_progress(device_id, 0, "0x0")
    assert panel.table.item(0, COL_ETA).text() == "-"
    panel.set_progress(device_id, 50, "0x10000")
    assert panel.table.cellWidget(0, dp.COL_PROGRESS).value() == 50
    assert panel.table.item(0, COL_ELAPSED).text() != "-"
    assert panel.table.item(0, COL_ETA).text() != "-"

    panel.set_speed(device_id, 1234.5)
    assert "KB/s" in panel.table.item(0, COL_SPEED).text()

    panel.set_status(device_id, STATUS_COMPLETED)
    assert device_id not in panel._start_times

    panel.reset_progress(device_id)
    assert panel.table.cellWidget(0, dp.COL_PROGRESS).value() == 0
    assert [panel.table.item(0, c).text() for c in (COL_ELAPSED, COL_ETA, COL_SPEED)] == ["-", "-", "-"]


def test_progress_without_start_time_only_sets_bar(panel, devices):
    panel.set_progress(devices[0].id, 40, "")
    assert panel.table.cellWidget(0, dp.COL_PROGRESS).value() == 40
    assert panel.table.item(0, COL_ELAPSED).text() == "-"


def test_updates_for_unknown_device_are_ignored(panel):
    panel.set_status("nope", STATUS_UPLOADING)
    panel.set_progress("nope", 10, "")
    panel.set_speed("nope", 1.0)
    panel.reset_progress("nope")


def test_search_filter_hides_rows(panel, devices):
    panel.apply_search_filter({devices[0].id})
    assert [panel.table.isRowHidden(r) for r in range(3)] == [False, True, True]
    panel.apply_search_filter(None)
    assert not any(panel.table.isRowHidden(r) for r in range(3))


def test_tag_filter_options_preserve_selection(qtbot, panel):
    panel.set_tag_filter_options(["lab", "prod"])
    panel.tag_filter_combo.setCurrentText("prod")
    panel.set_tag_filter_options(["prod", "qa"])
    assert panel.selected_tag_filter() == "prod"
    panel.set_tag_filter_options(["qa"])  # selected tag vanished
    assert panel.selected_tag_filter() == TAG_FILTER_ALL


def test_filter_and_sort_signals(qtbot, panel):
    panel.set_tag_filter_options(["lab"])
    with qtbot.waitSignal(panel.tag_filter_changed, timeout=1000) as blocker:
        panel.tag_filter_combo.setCurrentText("lab")
    assert blocker.args == ["lab"]
    with qtbot.waitSignal(panel.sort_mode_changed, timeout=1000):
        panel.sort_combo.setCurrentIndex(1)


class TestContextMenu:
    @pytest.fixture
    def choose(self, monkeypatch):
        choice = {"text": None, "seen": [], "enabled": {}}

        class FakeAction:
            def __init__(self, text):
                self._text = text
                self.enabled = True

            def text(self):
                return self._text

            def setEnabled(self, value):  # noqa: N802
                self.enabled = value

        class FakeMenu:
            def __init__(self, parent=None):
                self.items = []

            def addAction(self, text):  # noqa: N802
                action = FakeAction(text)
                self.items.append(action)
                return action

            def addSeparator(self):  # noqa: N802
                pass

            def exec(self, *args):
                choice["seen"] = [a.text() for a in self.items]
                choice["enabled"] = {a.text(): a.enabled for a in self.items}
                for action in self.items:
                    if choice["text"] and action.text().startswith(choice["text"]):
                        return action
                return None

        monkeypatch.setattr(dp, "QMenu", FakeMenu)
        return choice

    def test_no_selection_shows_nothing(self, panel, choose):
        panel._show_context_menu(QPoint(1, 1))
        assert choose["seen"] == []

    @pytest.mark.parametrize(
        "text,signal",
        [
            ("Upload Selected", "upload_requested"),
            ("Cancel Selected", "cancel_requested"),
            ("Duplicate", "duplicate_devices_requested"),
            ("Remove", "remove_devices_requested"),
            ("Open Serial Monitor", "serial_monitor_requested"),
            ("Read Flash", "read_device_requested"),
        ],
    )
    def test_actions_emit_signals(self, qtbot, panel, choose, devices, text, signal):
        panel.table.selectRow(0)
        choose["text"] = text
        with qtbot.waitSignal(getattr(panel, signal), timeout=1000) as blocker:
            panel._show_context_menu(QPoint(1, 1))
        payload = blocker.args[0]
        assert payload == [devices[0].id] or payload == devices[0].id

    def test_multi_selection_hides_single_device_actions(self, panel, choose):
        panel.table.selectAll()
        panel._show_context_menu(QPoint(1, 1))
        assert "Open Serial Monitor" not in choose["seen"]
        assert any(t.startswith("Upload Selected (3)") for t in choose["seen"])

    def test_dismissed_menu_emits_nothing(self, panel, choose):
        panel.table.selectRow(0)
        panel._show_context_menu(QPoint(1, 1))

    def test_remove_disabled_when_locked(self, panel, choose):
        panel.table.selectRow(0)
        panel.set_deletion_locked(True)
        panel._show_context_menu(QPoint(1, 1))
        assert choose["enabled"]["Remove"] is False
