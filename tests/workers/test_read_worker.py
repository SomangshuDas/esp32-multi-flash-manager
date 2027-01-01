"""
tests/workers/test_read_worker.py
=================================
Covers app/workers/read_worker.py: build_read_command() for every read
mode, and ReadWorker's run loop (success / failure / cancel / stall /
launch errors) against a scripted fake FlashProcess -- no real esptool.
"""

from __future__ import annotations

import pytest

from app.models.device_model import DeviceConfig
from app.utilities.constants import (
    READ_MODE_CHIP_INFO,
    READ_MODE_EFUSE_SUMMARY,
    READ_MODE_FLASH_ID,
    READ_MODE_READ_FLASH,
    READ_MODE_SECURITY_INFO,
)
from app.workers import read_worker as rw
from app.workers.read_worker import ReadWorker, build_read_command


@pytest.fixture
def device():
    return DeviceConfig(name="Dev", com_port="COM9", chip_type="esp32")


def _fake_process(lines, return_code=0, start_error=None):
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
            yield from lines

        def wait(self, timeout=None):
            return return_code

        def terminate(self):
            self.terminated = True

    return FakeProcess


def _collect(worker):
    logs, results = [], []
    worker.log_line.connect(logs.append)
    worker.finished_read.connect(lambda ok, msg, path: results.append((ok, msg, path)))
    return logs, results


# ----------------------------------------------------------------------
# build_read_command
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "mode,needle",
    [
        (READ_MODE_CHIP_INFO, "chip-id"),
        (READ_MODE_FLASH_ID, "flash-id"),
        (READ_MODE_SECURITY_INFO, "get-security-info"),
        (READ_MODE_EFUSE_SUMMARY, "summary"),
    ],
)
def test_build_read_command_known_modes(device, mode, needle):
    command = build_read_command(device, mode)
    assert any(needle in part.replace("_", "-") for part in command)


def test_build_read_command_read_flash(device):
    command = build_read_command(
        device, READ_MODE_READ_FLASH, read_address="0x0", read_size="0x1000", output_path="out.bin"
    )
    assert "out.bin" in command


def test_build_read_command_efuse_summary_output_path(device):
    command = build_read_command(device, READ_MODE_EFUSE_SUMMARY, output_path="sum.txt")
    assert "sum.txt" in command


def test_build_read_command_unknown_mode_raises(device):
    with pytest.raises(ValueError, match="Unknown read mode"):
        build_read_command(device, "bogus")


# ----------------------------------------------------------------------
# ReadWorker._run_impl
# ----------------------------------------------------------------------
def test_stall_timeout_defaults_from_settings(device):
    worker = ReadWorker(device, READ_MODE_CHIP_INFO)
    assert worker._stall_timeout > 0
    assert ReadWorker(device, READ_MODE_CHIP_INFO, stall_timeout=5)._stall_timeout == 5


def test_unknown_mode_emits_failure(qapp, device):
    worker = ReadWorker(device, "bogus", stall_timeout=1)
    _, results = _collect(worker)
    worker._run_impl()
    assert results and results[0][0] is False and "Unknown read mode" in results[0][1]


def test_successful_run(qapp, device, monkeypatch):
    monkeypatch.setattr(rw, "FlashProcess", _fake_process(["line one", "line two"], 0))
    worker = ReadWorker(device, READ_MODE_CHIP_INFO, output_path="x.bin", stall_timeout=1)
    logs, results = _collect(worker)
    worker._run_impl()
    assert logs[0].startswith(">>> Command:")
    assert logs[1:] == ["line one", "line two"]
    assert results == [(True, results[0][1], "x.bin")]
    assert "Completed successfully" in results[0][1]


def test_nonzero_exit_code_reported(qapp, device, monkeypatch):
    monkeypatch.setattr(rw, "FlashProcess", _fake_process(["boom"], 2))
    worker = ReadWorker(device, READ_MODE_CHIP_INFO, stall_timeout=1)
    _, results = _collect(worker)
    worker._run_impl()
    assert results[0][:2] == (False, "Exited with code 2.")


def test_stall_aborts_and_terminates(qapp, device, monkeypatch):
    fake = _fake_process(["hello", None, "never reached"], 0)
    monkeypatch.setattr(rw, "FlashProcess", fake)
    worker = ReadWorker(device, READ_MODE_CHIP_INFO, stall_timeout=7)
    logs, results = _collect(worker)
    worker._run_impl()
    assert any("No response for 7s" in line for line in logs)
    assert results[0][0] is False and "stopped responding" in results[0][1]
    assert fake.instances[0].terminated


def test_cancel_during_run(qapp, device, monkeypatch):
    fake = _fake_process(["a", "b"], 0)
    monkeypatch.setattr(rw, "FlashProcess", fake)
    worker = ReadWorker(device, READ_MODE_CHIP_INFO, stall_timeout=1)
    _, results = _collect(worker)
    worker._cancel_requested = True
    worker._run_impl()
    assert results[0][:2] == (False, "Cancelled by user.")
    assert fake.instances[0].terminated


def test_request_cancel_terminates_live_process(device):
    worker = ReadWorker(device, READ_MODE_CHIP_INFO, stall_timeout=1)
    worker.request_cancel()  # no process yet: must not raise
    assert worker._cancel_requested

    class Proc:
        terminated = False

        def terminate(self):
            self.terminated = True

    worker._process = Proc()
    worker.request_cancel()
    assert worker._process.terminated


def test_missing_executable_is_reported(qapp, device, monkeypatch):
    monkeypatch.setattr(rw, "FlashProcess", _fake_process([], start_error=FileNotFoundError("nope")))
    worker = ReadWorker(device, READ_MODE_CHIP_INFO, stall_timeout=1)
    _, results = _collect(worker)
    worker._run_impl()
    assert results[0][0] is False and "Could not launch" in results[0][1]


def test_unexpected_start_error_is_reported(qapp, device, monkeypatch):
    monkeypatch.setattr(rw, "FlashProcess", _fake_process([], start_error=RuntimeError("kaboom")))
    worker = ReadWorker(device, READ_MODE_CHIP_INFO, stall_timeout=1)
    _, results = _collect(worker)
    worker._run_impl()
    assert results[0][0] is False and "Unexpected error: kaboom" in results[0][1]


def test_run_delegates_to_run_impl(qapp, device, monkeypatch):
    monkeypatch.setattr(rw, "FlashProcess", _fake_process(["x"], 0))
    worker = ReadWorker(device, READ_MODE_CHIP_INFO, stall_timeout=1)
    _, results = _collect(worker)
    worker.run()
    assert results and results[0][0] is True
