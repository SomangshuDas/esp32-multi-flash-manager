"""Tests for app/ui/serial_monitor.py with pyserial replaced by a fake port."""

from __future__ import annotations

import time

import pytest
from PySide6.QtGui import QGuiApplication

from app.ui import serial_monitor as sm
from app.ui.serial_monitor import SerialMonitorWidget, _SerialReaderThread


class FakeSerial:
    instances: list = []
    fail_open: Exception | None = None
    fail_read: Exception | None = None
    chunks: list = []

    def __init__(self, port, baud, timeout=None):
        if FakeSerial.fail_open:
            raise FakeSerial.fail_open
        self.port, self.baud = port, baud
        self.is_open = True
        self.written = []
        FakeSerial.instances.append(self)

    def write(self, data):
        self.written.append(data)

    def read(self, n):
        if FakeSerial.fail_read:
            raise FakeSerial.fail_read
        if FakeSerial.chunks:
            return FakeSerial.chunks.pop(0)
        time.sleep(0.01)
        return b""

    def close(self):
        self.is_open = False


@pytest.fixture(autouse=True)
def fake_serial(monkeypatch):
    FakeSerial.instances = []
    FakeSerial.fail_open = FakeSerial.fail_read = None
    FakeSerial.chunks = []
    monkeypatch.setattr(sm.serial, "Serial", FakeSerial)


@pytest.fixture
def warnings(monkeypatch):
    seen = {"warning": [], "info": [], "critical": []}
    methods = {"warning": "warning", "info": "information", "critical": "critical"}
    for key, method in methods.items():
        monkeypatch.setattr(sm.QMessageBox, method, staticmethod(lambda *a, k=key: seen[k].append(a)))
    return seen


@pytest.fixture
def monitor(qtbot, warnings):
    widget = SerialMonitorWidget("COM9", 115200)
    qtbot.addWidget(widget)
    return widget


def _connect(qtbot, monitor):
    monitor.connect_button.click()
    qtbot.waitUntil(lambda: monitor.is_connected() and monitor.connect_button.text() == "Disconnect", timeout=3000)


def _disconnect(qtbot, monitor):
    monitor.connect_button.click()
    qtbot.waitUntil(lambda: not monitor.is_connected(), timeout=4000)


def test_initial_state(monitor):
    assert "COM9" in monitor.windowTitle()
    assert monitor.baud_combo.currentText() == "115200"
    assert not monitor.is_connected()
    assert not monitor.send_edit.isEnabled() and monitor.baud_combo.isEnabled()
    assert monitor.connection_status.text() == "Disconnected"


def test_invalid_baud_warns_and_does_not_connect(monitor, warnings):
    monitor.baud_combo.setCurrentText("abc")
    monitor.connect_button.click()
    assert warnings["warning"] and not monitor.is_connected()


def test_connect_send_receive_disconnect(qtbot, monitor):
    FakeSerial.chunks = [b"boot ok\n"]
    _connect(qtbot, monitor)
    assert monitor.connection_status.text() == "Connected"
    assert monitor.send_edit.isEnabled() and not monitor.baud_combo.isEnabled()
    qtbot.waitUntil(lambda: "boot ok" in monitor.text_edit.toPlainText(), timeout=3000)

    monitor.send_edit.setText("hi")
    monitor.send_button.click()
    assert monitor.send_edit.text() == ""
    qtbot.waitUntil(lambda: bool(FakeSerial.instances[0].written), timeout=3000)
    assert FakeSerial.instances[0].written[0] == b"hi\n"

    _disconnect(qtbot, monitor)
    assert monitor.connect_button.text() == "Connect" and monitor.connection_status.text() == "Disconnected"
    assert FakeSerial.instances[0].is_open is False


@pytest.mark.parametrize(
    "ending,expected",
    [("None", b"x"), ("\\n (LF)", b"x\n"), ("\\r\\n (CRLF)", b"x\r\n"), ("\\r (CR)", b"x\r")],
)
def test_line_endings(qtbot, monitor, ending, expected):
    _connect(qtbot, monitor)
    monitor.line_ending_combo.setCurrentText(ending)
    monitor.send_edit.setText("x")
    monitor.send_edit.returnPressed.emit()
    qtbot.waitUntil(lambda: bool(FakeSerial.instances[0].written), timeout=3000)
    assert FakeSerial.instances[0].written[0] == expected
    _disconnect(qtbot, monitor)


def test_send_without_connection_is_ignored(monitor):
    monitor.send_edit.setText("x")
    monitor._send()
    assert monitor.send_edit.text() == "x"


def test_open_failure_is_reported_and_state_resets(qtbot, monitor, warnings):
    FakeSerial.fail_open = OSError("port busy")
    monitor.connect_button.click()
    qtbot.waitUntil(lambda: bool(warnings["warning"]) and monitor.connect_button.text() == "Connect", timeout=3000)
    assert "port busy" in warnings["warning"][0][2]
    assert not monitor.is_connected()


def test_read_error_midsession_is_reported(qtbot, monitor, warnings):
    _connect(qtbot, monitor)
    FakeSerial.fail_read = OSError("unplugged")
    qtbot.waitUntil(lambda: not monitor.is_connected(), timeout=4000)
    assert any("unplugged" in w[2] for w in warnings["warning"])


def test_pause_buffers_and_resume_flushes(monitor):
    monitor.pause_button.click()
    assert monitor.pause_button.text() == "Resume"
    monitor._on_data("held")
    assert monitor.text_edit.toPlainText() == ""
    monitor.pause_button.click()
    assert monitor.text_edit.toPlainText() == "held" and monitor._pending_lines == []
    monitor.pause_button.click()
    monitor.pause_button.click()  # nothing buffered


def test_autoscroll_off(monitor):
    monitor.autoscroll_check.setChecked(False)
    monitor._on_data("text")
    assert monitor.text_edit.toPlainText() == "text"


def test_clear_and_copy(monitor):
    monitor._on_data("copy me")
    monitor.copy_button.click()
    assert "copy me" in QGuiApplication.clipboard().text()
    monitor.clear_button.click()
    assert monitor.text_edit.toPlainText() == ""


def test_search(monitor, warnings):
    monitor.search_box.setText("")
    monitor._on_search()
    monitor._on_data("alpha beta")
    monitor.search_box.setText("beta")
    monitor.search_box.returnPressed.emit()
    assert monitor.text_edit.textCursor().selectedText() == "beta"
    monitor.search_box.setText("zzz")
    monitor._on_search()
    assert warnings["info"] and "zzz" in warnings["info"][0][2]


def test_save_log(monitor, monkeypatch, warnings, tmp_path):
    monitor._on_data("log body")
    target = tmp_path / "s.log"
    monkeypatch.setattr(sm.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
    monitor.save_button.click()
    assert target.read_text(encoding="utf-8") == "log body"

    monkeypatch.setattr(sm.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    monitor._save_log()
    monkeypatch.setattr(
        sm.QFileDialog, "getSaveFileName",
        staticmethod(lambda *a, **k: (str(tmp_path / "nodir" / "x.log"), "")),
    )
    monitor._save_log()
    assert warnings["critical"]


def test_close_emits_port_and_stops_reader(qtbot, monitor):
    _connect(qtbot, monitor)
    with qtbot.waitSignal(monitor.closed, timeout=4000) as blocker:
        monitor.close()
    assert blocker.args == ["COM9"] and monitor._reader is None


def test_close_when_disconnected_emits_port(qtbot, monitor):
    with qtbot.waitSignal(monitor.closed, timeout=1000):
        monitor.close()


def test_reader_thread_write_queue_and_stop():
    reader = _SerialReaderThread("COM1", 9600)
    reader.write(b"abc")
    assert reader._pending_writes == [b"abc"]
    reader.stop()  # never started: must not hang
