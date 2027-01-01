"""
Direct (synchronous) tests of FlashWorker._run_impl / MergeWorker._run_impl
edge paths the threaded e2e tests don't reach: stalls, cancels, every
port-lost / fatal-error message variant, launch failures, request_cancel
with a live process, the speed estimator and run() delegation.
"""

from __future__ import annotations

import pytest

from app.firmware_manager.bin_merge import MERGE_TIMEOUT_SECONDS
from app.models.device_model import DeviceConfig
from app.models.firmware_model import FirmwareEntry
from app.utilities.constants import STATUS_CANCELLED, STATUS_COMPLETED, STATUS_FAILED
from app.workers import flash_worker as fw
from app.workers import merge_worker as mw
from app.workers.flash_worker import FlashWorker
from app.workers.merge_worker import MergeWorker


def _proc(lines=(), return_code=0, start_error=None, iter_error=None):
    class FakeProcess:
        instances: list = []

        def __init__(self, command):
            self.command = command
            self.terminated = False
            FakeProcess.instances.append(self)

        def start(self):
            if start_error is not None:
                raise start_error

        def iter_lines(self, stall_timeout=None):
            if iter_error is not None:
                raise iter_error
            yield from lines

        def wait(self, timeout=None):
            return return_code

        def terminate(self):
            self.terminated = True

    return FakeProcess


# ----------------------------------------------------------------------
# FlashWorker
# ----------------------------------------------------------------------
@pytest.fixture
def device(tmp_path):
    first = tmp_path / "boot.bin"
    first.write_bytes(b"\x00" * 4096)
    second = tmp_path / "app.bin"
    second.write_bytes(b"\x00" * 8192)
    device = DeviceConfig(name="Bench", com_port="COM3", chip_type="esp32")
    for path, address in ((first, "0x1000"), (second, "0x10000")):
        entry = FirmwareEntry(file_path=str(path), address=address)
        entry.refresh()
        device.add_firmware(entry)
    return device


def _flash(device, monkeypatch, process_cls, stall_timeout=3):
    monkeypatch.setattr(fw, "FlashProcess", process_cls)
    worker = FlashWorker(device, stall_timeout=stall_timeout)
    events = {"status": [], "log": [], "done": [], "progress": [], "speed": []}
    worker.status_changed.connect(lambda d, s: events["status"].append(s))
    worker.log_line.connect(lambda d, l: events["log"].append(l))
    worker.finished_flash.connect(lambda d, ok, msg, dur: events["done"].append((ok, msg)))
    worker.progress_changed.connect(lambda d, p, a: events["progress"].append((p, a)))
    worker.speed_changed.connect(lambda d, k: events["speed"].append(k))
    return worker, events


def test_default_stall_timeout_from_settings(device):
    assert FlashWorker(device)._stall_timeout > 0


def test_cancel_before_start(qapp, device, monkeypatch):
    worker, ev = _flash(device, monkeypatch, _proc())
    worker._cancel_requested = True
    worker._run_impl()
    assert ev["done"] == [(False, "Cancelled before start.")]
    assert ev["status"][-1] == STATUS_CANCELLED


def test_stall_aborts_with_clear_message(qapp, device, monkeypatch):
    cls = _proc(["Connecting....", None])
    worker, ev = _flash(device, monkeypatch, cls, stall_timeout=9)
    worker._run_impl()
    assert ev["done"][0][0] is False and "stopped responding" in ev["done"][0][1]
    assert any("No response for 9s" in l for l in ev["log"])
    assert cls.instances[0].terminated
    assert ev["status"][-1] == STATUS_FAILED


def test_cancel_mid_run(qapp, device, monkeypatch):
    cls = _proc(["Connecting....", "more"])
    worker, ev = _flash(device, monkeypatch, cls)
    worker.log_line.connect(lambda d, l: setattr(worker, "_cancel_requested", True) if l == "Connecting...." else None)
    worker._run_impl()
    assert ev["done"] == [(False, "Cancelled by user.")]
    assert cls.instances[0].terminated


def test_request_cancel_terminates_live_process(qapp, device, monkeypatch):
    worker, _ = _flash(device, monkeypatch, _proc())
    worker.request_cancel()  # no process yet
    assert worker._cancel_requested

    class Live:
        terminated = False

        def terminate(self):
            self.terminated = True

    worker._process = Live()
    worker.request_cancel()
    assert worker._process.terminated


def test_port_lost_after_writing(qapp, device, monkeypatch):
    lines = ["Writing at 0x00001000... (50 %)", "No serial data received."]
    worker, ev = _flash(device, monkeypatch, _proc(lines, return_code=2))
    worker._run_impl()
    assert "disconnected from COM3 during flashing" in ev["done"][0][1]


def test_port_lost_before_writing_with_esptool_detail(qapp, device, monkeypatch):
    lines = [
        "Failed to connect to ESP32",
        "A fatal error occurred: Timed out waiting for packet header",
    ]
    worker, ev = _flash(device, monkeypatch, _proc(lines, return_code=2))
    worker._run_impl()
    message = ev["done"][0][1]
    assert "Could not connect to COM3: Timed out waiting for packet header" in message
    assert "bootloader mode" in message


def test_port_lost_without_fatal_detail(qapp, device, monkeypatch):
    worker, ev = _flash(device, monkeypatch, _proc(["could not open port 'COM3'"], return_code=1))
    worker._run_impl()
    assert "port unavailable or already in use" in ev["done"][0][1]


def test_fatal_error_detail_is_surfaced_verbatim(qapp, device, monkeypatch):
    worker, ev = _flash(device, monkeypatch, _proc(["A fatal error occurred: Flash size mismatch"], return_code=2))
    worker._run_impl()
    assert ev["done"] == [(False, "Flash size mismatch")]


def test_generic_exit_code_message(qapp, device, monkeypatch):
    worker, ev = _flash(device, monkeypatch, _proc(["noise"], return_code=5))
    worker._run_impl()
    assert ev["done"] == [(False, "esptool exited with code 5.")]


def test_success_reports_100_percent(qapp, device, monkeypatch):
    worker, ev = _flash(device, monkeypatch, _proc(["Hash of data verified."], return_code=0))
    worker._run_impl()
    assert ev["done"][0][0] is True and ev["progress"][-1] == (100, "")
    assert ev["status"][-1] == STATUS_COMPLETED


def test_missing_esptool_and_unexpected_errors(qapp, device, monkeypatch):
    worker, ev = _flash(device, monkeypatch, _proc(start_error=FileNotFoundError("gone")))
    worker._run_impl()
    assert "could not be launched" in ev["done"][0][1]

    worker, ev = _flash(device, monkeypatch, _proc(start_error=RuntimeError("kapow")))
    worker._run_impl()
    assert ev["done"][0] == (False, "Unexpected error: kapow")


def test_run_delegates_to_run_impl(qapp, device, monkeypatch):
    worker, ev = _flash(device, monkeypatch, _proc(["x"], return_code=0))
    worker.run()
    assert ev["done"] and ev["done"][0][0] is True


class TestSpeedEstimator:
    def test_progress_across_two_files_emits_speed(self, qapp, device, monkeypatch):
        worker, ev = _flash(device, monkeypatch, _proc())
        worker._update_speed("id", 0.0, "0x00001800")  # inside file 1
        worker._update_speed("id", 0.0, "0x00010800")  # past file 1, inside file 2
        worker._update_speed("id", 0.0, "0x00100000")  # past everything -> clamped
        assert len(ev["speed"]) == 3 and all(v >= 0 for v in ev["speed"])

    def test_cursor_before_every_entry(self, qapp, device, monkeypatch):
        worker, ev = _flash(device, monkeypatch, _proc())
        worker._update_speed("id", 0.0, "0x00000010")
        assert len(ev["speed"]) == 1

    @pytest.mark.parametrize("address", ["", "0xZZ"])
    def test_blank_or_invalid_address_is_ignored(self, qapp, device, monkeypatch, address):
        worker, ev = _flash(device, monkeypatch, _proc())
        worker._update_speed("id", 0.0, address)
        assert ev["speed"] == []

    def test_no_enabled_firmware_is_ignored(self, qapp, monkeypatch):
        empty = DeviceConfig(name="E", com_port="COM1")
        worker, ev = _flash(empty, monkeypatch, _proc())
        worker._update_speed("id", 0.0, "0x1000")
        assert ev["speed"] == []

    def test_old_samples_age_out_of_the_window(self, qapp, device, monkeypatch):
        worker, ev = _flash(device, monkeypatch, _proc())
        import time

        stale = time.monotonic() - worker._SPEED_WINDOW_SECONDS - 5
        worker._speed_samples.append((stale, 0))
        worker._update_speed("id", stale, "0x00001800")
        assert len(worker._speed_samples) == 1 and len(ev["speed"]) == 1


# ----------------------------------------------------------------------
# MergeWorker
# ----------------------------------------------------------------------
@pytest.fixture
def merge_entries(tmp_path):
    path = tmp_path / "a.bin"
    path.write_bytes(b"\x00" * 16)
    entry = FirmwareEntry(file_path=str(path), address="0x0")
    entry.refresh()
    return [entry]


def _merge(entries, tmp_path, monkeypatch, cls):
    monkeypatch.setattr(mw, "FlashProcess", cls)
    worker = MergeWorker(entries, "esp32", str(tmp_path / "out.bin"))
    results = []
    worker.merge_finished.connect(results.append)
    return worker, results


def test_merge_unexpected_start_error(qapp, merge_entries, tmp_path, monkeypatch):
    worker, results = _merge(merge_entries, tmp_path, monkeypatch, _proc(start_error=RuntimeError("zap")))
    worker._run_impl()
    assert results[0].success is False and "Unexpected error: zap" in results[0].error_message


def test_merge_error_while_reading_output(qapp, merge_entries, tmp_path, monkeypatch):
    cls = _proc(iter_error=RuntimeError("pipe broke"))
    worker, results = _merge(merge_entries, tmp_path, monkeypatch, cls)
    worker._run_impl()
    assert "Unexpected error: pipe broke" in results[0].error_message
    assert cls.instances[0].terminated


def test_merge_timeout_branch(qapp, merge_entries, tmp_path, monkeypatch):
    cls = _proc([None])
    worker, results = _merge(merge_entries, tmp_path, monkeypatch, cls)
    ticks = iter([0.0, MERGE_TIMEOUT_SECONDS + 1.0])
    monkeypatch.setattr(mw.time, "monotonic", lambda: next(ticks))
    worker._run_impl()
    assert "timed out" in results[0].error_message and cls.instances[0].terminated


def test_merge_none_line_before_timeout_keeps_waiting(qapp, merge_entries, tmp_path, monkeypatch):
    (tmp_path / "out.bin").write_bytes(b"x")
    worker, results = _merge(merge_entries, tmp_path, monkeypatch, _proc([None, "done"], return_code=0))
    worker._run_impl()
    assert results[0].success is True


def test_merge_request_cancel_and_run_delegation(qapp, merge_entries, tmp_path, monkeypatch):
    worker, results = _merge(merge_entries, tmp_path, monkeypatch, _proc(["x"], return_code=0))
    worker.request_cancel()  # before any process exists
    worker.run()
    assert results[0].success is False and "cancelled" in results[0].error_message.lower()

    class Live:
        terminated = False

        def terminate(self):
            self.terminated = True

    worker._process = Live()
    worker.request_cancel()
    assert worker._process.terminated
