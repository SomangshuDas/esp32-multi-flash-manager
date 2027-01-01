"""
tests/flash_engine/test_esptool_wrapper_commands.py
===================================================
Additional coverage for app/flash_engine/esptool_wrapper.py: every
progress-line classification, frozen/non-frozen command prefixes, the
write-flash/erase/chip-id/flash-id/security-info/read-flash/merge-bin
command builders, and FlashProcess against REAL short-lived Python
subprocesses (no esptool and no hardware involved).
"""

from __future__ import annotations

import sys

import pytest

from app.flash_engine import esptool_wrapper as ew
from app.flash_engine.esptool_wrapper import (
    FlashCommandBuilder,
    FlashProcess,
    parse_progress_line,
)
from app.models.device_model import DeviceConfig
from app.models.firmware_model import FirmwareEntry


def _device(chip="esp32", **kwargs) -> DeviceConfig:
    return DeviceConfig(name="Dev", com_port="COM4", chip_type=chip, baud_rate=921600, **kwargs)


# ----------------------------------------------------------------------
# parse_progress_line
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "line,kind",
    [
        ("Erasing flash (this may take a while)...", "erasing"),
        ("Chip erase completed successfully in 3.2s", "erasing"),
        ("Hash of data verified.", "verifying"),
        ("A fatal error occurred: Failed to connect to ESP32", "fatal_error"),
        ("could not open port 'COM4'", "port_lost"),
        ("No serial data received.", "port_lost"),
        ("Timed out waiting for packet header", "port_lost"),
        ("Connecting....", "connecting"),
        ("Serial port COM4", "connecting"),
        ("Hard resetting via RTS pin...", "resetting"),
        ("Leaving...", "resetting"),
        ("some unrelated text", "raw"),
    ],
)
def test_parse_progress_line_kinds(line, kind):
    assert parse_progress_line(line).kind == kind


def test_fatal_error_carries_detail_text():
    event = parse_progress_line("A fatal error occurred: Invalid head of packet (0x00)")
    assert event.kind == "fatal_error"
    assert event.detail == "Invalid head of packet (0x00)"


# ----------------------------------------------------------------------
# Command prefixes (source vs frozen PyInstaller build)
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "func,module,flag_name",
    [
        (ew._esptool_command_prefix, "esptool", "ESPTOOL_REEXEC_FLAG"),
        (ew.espsecure_command_prefix, "espsecure", "ESPSECURE_REEXEC_FLAG"),
        (ew.espefuse_command_prefix, "espefuse", "ESPEFUSE_REEXEC_FLAG"),
    ],
)
def test_command_prefixes_frozen_and_not(monkeypatch, func, module, flag_name):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert func() == [sys.executable, "-m", module]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert func() == [sys.executable, getattr(ew, flag_name)]


# ----------------------------------------------------------------------
# write-flash builder: every optional switch
# ----------------------------------------------------------------------
def test_write_flash_default_flags_are_minimal(tmp_path):
    fw = tmp_path / "app.bin"
    fw.write_bytes(b"\x00" * 8)
    device = _device()
    device.firmware = [FirmwareEntry(file_path=str(fw), address="0x10000")]
    args = FlashCommandBuilder.build_write_flash_args(device)
    assert args[-2:] == ["0x10000", str(fw)]
    assert "--flash-mode" not in args and "--erase-all" not in args


def test_write_flash_all_switches(tmp_path):
    device = _device(
        "auto",
        flash_mode="dio", flash_frequency="80m", flash_size="4MB",
        erase_before_upload=True, compression=False, reset_after_upload=False, stub_loader=False,
        custom_flash_args="--no-progress",
    )
    device.security.enable_flash_encryption = True
    device.security.encrypt_on_write = True
    args = FlashCommandBuilder.build_write_flash_args(device)
    assert "--chip" not in args
    for token in (
        "--no-stub", "--flash-mode", "dio", "--flash-freq", "80m", "--flash-size", "4MB",
        "--erase-all", "--no-compress", "--after", "no-reset", "--encrypt", "--no-progress",
    ):
        assert token in args


def test_write_flash_encrypt_not_added_when_on_the_fly_disabled():
    device = _device()
    device.security.enable_flash_encryption = True
    device.security.encrypt_on_write = False
    assert "--encrypt" not in FlashCommandBuilder.build_write_flash_args(device)


# ----------------------------------------------------------------------
# Simple one-shot builders
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "builder,subcommand",
    [
        (FlashCommandBuilder.build_erase_flash_args, "erase-flash"),
        (FlashCommandBuilder.build_chip_id_args, "chip-id"),
        (FlashCommandBuilder.build_flash_id_args, "flash-id"),
        (FlashCommandBuilder.build_security_info_args, "get-security-info"),
    ],
)
def test_simple_builders(builder, subcommand):
    args = builder(_device("esp32s3"))
    assert args[-1] == subcommand
    assert args[args.index("--chip") + 1] == "esp32s3"
    assert args[args.index("--port") + 1] == "COM4"
    assert args[args.index("--baud") + 1] == "921600"
    assert "--chip" not in builder(_device("auto"))


def test_read_flash_args():
    args = FlashCommandBuilder.build_read_flash_args(_device("esp32"), "0x1000", "0x400", "dump.bin")
    assert args[-4:] == ["read-flash", "0x1000", "0x400", "dump.bin"]
    assert "--chip" in args
    assert "--chip" not in FlashCommandBuilder.build_read_flash_args(_device("auto"), "0", "1", "o")


def test_merge_bin_args_with_and_without_flash_options():
    entries = [("0x0", "boot.bin"), ("0x10000", "app.bin")]
    plain = FlashCommandBuilder.build_merge_bin_args("esp32", entries, "out.bin")
    assert plain[-4:] == ["0x0", "boot.bin", "0x10000", "app.bin"]
    assert "--flash-mode" not in plain and "--port" not in plain

    full = FlashCommandBuilder.build_merge_bin_args(
        "esp32", entries, "out.bin", flash_mode="qio", flash_frequency="40m", flash_size="8MB"
    )
    for token in ("--flash-mode", "qio", "--flash-freq", "40m", "--flash-size", "8MB"):
        assert token in full


# ----------------------------------------------------------------------
# FlashProcess against real subprocesses
# ----------------------------------------------------------------------
def _py(code: str) -> FlashProcess:
    return FlashProcess([sys.executable, "-c", code])


def test_iter_lines_and_wait_for_real_process():
    proc = _py("print('hello'); print(); print('world')")
    assert proc.return_code is None
    proc.start()
    lines = list(proc.iter_lines(stall_timeout=10))
    assert lines == ["hello", "world"]  # blank lines are dropped
    assert proc.wait(timeout=10) == 0
    assert proc.return_code == 0


def test_nonzero_exit_code_propagates():
    proc = _py("import sys; print('bye'); sys.exit(3)")
    proc.start()
    list(proc.iter_lines(stall_timeout=10))
    assert proc.wait(timeout=10) == 3


def test_unstarted_process_is_inert():
    proc = _py("pass")
    assert list(proc.iter_lines()) == []
    assert proc.wait() == -1
    assert proc.return_code is None
    proc.terminate()  # must not raise


def test_stall_yields_none_then_terminate_kills_process():
    proc = _py("import time; print('start', flush=True); time.sleep(60)")
    proc.start()
    stream = proc.iter_lines(stall_timeout=0.5)
    assert next(stream) == "start"
    assert next(stream) is None  # stall sentinel
    proc.terminate()
    assert proc.return_code is not None


def test_terminate_on_finished_process_is_noop():
    proc = _py("print('x')")
    proc.start()
    list(proc.iter_lines(stall_timeout=10))
    proc.wait(timeout=10)
    proc.terminate()


def test_terminate_escalates_to_kill_on_timeout():
    import subprocess

    class Stubborn:
        killed = False

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="x", timeout=timeout)

        def kill(self):
            self.killed = True

    proc = _py("pass")
    proc._process = Stubborn()
    proc.terminate()
    assert proc._process.killed


def test_terminate_swallows_unexpected_errors():
    class Broken:
        def poll(self):
            return None

        def terminate(self):
            raise OSError("denied")

    proc = _py("pass")
    proc._process = Broken()
    proc.terminate()  # logged, not raised


def test_start_on_windows_hides_console(monkeypatch):
    captured = {}

    class FakePopen:
        def __init__(self, *a, **k):
            captured.update(k)
            self.stdout = iter(())

    monkeypatch.setattr(ew.sys, "platform", "win32")
    monkeypatch.setattr(ew.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(ew.subprocess, "Popen", FakePopen)
    proc = _py("pass")
    proc.start()
    list(proc.iter_lines(stall_timeout=5))
    assert captured["creationflags"] == 0x08000000


def test_after_no_reset_precedes_write_flash_subcommand():
    # esptool rejects the global `--after` option once the subcommand has started.
    device = DeviceConfig(name="d", com_port="COM1", reset_after_upload=False)
    args = FlashCommandBuilder.build_write_flash_args(device)
    assert args.index("--after") < args.index("write-flash")
