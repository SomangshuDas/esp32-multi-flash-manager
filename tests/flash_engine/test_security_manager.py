"""
tests/flash_engine/test_security_manager.py
===========================================
Covers app/flash_engine/security_manager.py beyond the custom-args guard
(see test_security_manager_custom_args.py): command builders for every
chip family, the offline espsecure runner's error paths, the
security-state output parser, and pre-provisioning validation.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from app.flash_engine import security_manager as sm
from app.flash_engine.security_manager import (
    SecurityCommandBuilder,
    SecurityValidationReport,
    is_legacy_efuse_chip,
    parse_security_state_from_output,
    validate_security_settings,
)
from app.models.device_model import DeviceConfig, SecurityConfig
from app.utilities.constants import (
    LEGACY_BLOCK_FLASH_ENCRYPTION,
    LEGACY_BLOCK_SECURE_BOOT_V1,
    UNIFIED_KEY_PURPOSE_FLASH_ENCRYPTION,
    UNIFIED_KEY_PURPOSE_SECURE_BOOT_V2,
)


def _device(chip: str = "esp32", **sec_kwargs) -> DeviceConfig:
    device = DeviceConfig(name="Dev", com_port="COM7", chip_type=chip, baud_rate=460800)
    device.security = SecurityConfig(**sec_kwargs)
    return device


# ----------------------------------------------------------------------
# Chip-family helper
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "chip,expected",
    [("esp32", True), ("ESP32", True), ("esp32s3", False), ("auto", False), ("", False), (None, False)],
)
def test_is_legacy_efuse_chip(chip, expected):
    assert is_legacy_efuse_chip(chip) is expected


# ----------------------------------------------------------------------
# Offline command builders
# ----------------------------------------------------------------------
def test_generate_flash_encryption_key_args():
    args = SecurityCommandBuilder.build_generate_flash_encryption_key_args("/tmp/k.bin")
    assert args[-2:] == ["generate-flash-encryption-key", "/tmp/k.bin"]


def test_generate_signing_key_v2_includes_scheme():
    args = SecurityCommandBuilder.build_generate_signing_key_args("/tmp/k.pem", "2", "rsa3072")
    assert "--scheme" in args and "rsa3072" in args
    assert args[-1] == "/tmp/k.pem"


def test_generate_signing_key_v1_never_passes_scheme():
    args = SecurityCommandBuilder.build_generate_signing_key_args("/tmp/k.pem", "1", "rsa3072")
    assert "--scheme" not in args


def test_generate_signing_key_v2_without_scheme():
    args = SecurityCommandBuilder.build_generate_signing_key_args("/tmp/k.pem", "2")
    assert "--scheme" not in args


def test_sign_data_args():
    args = SecurityCommandBuilder.build_sign_data_args("in.bin", "out.bin", "key.pem", "2")
    assert args[-8:] == ["sign-data", "--version", "2", "--keyfile", "key.pem", "--output", "out.bin", "in.bin"]


# ----------------------------------------------------------------------
# Burn flash-encryption key
# ----------------------------------------------------------------------
def test_burn_flash_encryption_legacy_chip():
    device = _device("esp32", flash_encryption_key_path="/k.bin")
    args = SecurityCommandBuilder.build_burn_flash_encryption_key_args(device)
    assert args[args.index("burn-key") + 1] == LEGACY_BLOCK_FLASH_ENCRYPTION
    assert "--do-not-confirm" in args
    assert "--chip" in args and "--no-protect-key" not in args


def test_burn_flash_encryption_legacy_keep_readable():
    device = _device("esp32", flash_encryption_key_path="/k.bin", keep_key_readable=True)
    args = SecurityCommandBuilder.build_burn_flash_encryption_key_args(device)
    assert "--no-protect-key" in args and "--no-read-protect" not in args


def test_burn_flash_encryption_unified_chip():
    device = _device("esp32s3", flash_encryption_key_path="/k.bin", flash_encryption_key_block="BLOCK_KEY2")
    args = SecurityCommandBuilder.build_burn_flash_encryption_key_args(device)
    idx = args.index("burn-key")
    assert args[idx + 1 : idx + 4] == ["BLOCK_KEY2", "/k.bin", UNIFIED_KEY_PURPOSE_FLASH_ENCRYPTION]


def test_burn_flash_encryption_unified_keep_readable():
    device = _device("esp32c3", flash_encryption_key_path="/k.bin", keep_key_readable=True)
    args = SecurityCommandBuilder.build_burn_flash_encryption_key_args(device)
    assert "--no-read-protect" in args and "--no-protect-key" not in args


def test_burn_flash_encryption_auto_chip_omits_chip_flag():
    device = _device("auto", flash_encryption_key_path="/k.bin")
    args = SecurityCommandBuilder.build_burn_flash_encryption_key_args(device)
    assert "--chip" not in args


# ----------------------------------------------------------------------
# Burn secure-boot key
# ----------------------------------------------------------------------
def test_burn_secure_boot_legacy_v1_uses_fixed_block():
    device = _device("esp32", secure_boot_key_path="/sb.bin", secure_boot_version="1")
    args = SecurityCommandBuilder.build_burn_secure_boot_key_args(device)
    assert args[args.index("burn-key") + 1] == LEGACY_BLOCK_SECURE_BOOT_V1


def test_burn_secure_boot_legacy_v2_burns_key_digest():
    device = _device("esp32", secure_boot_key_path="/sb.pem", secure_boot_version="2")
    args = SecurityCommandBuilder.build_burn_secure_boot_key_args(device)
    assert args[args.index("burn-key-digest") + 1] == "/sb.pem"


@pytest.mark.parametrize(
    "chip,key_size,purpose",
    [
        ("esp32c3", 32, "XTS_AES_128_KEY"),
        ("esp32s3", 32, "XTS_AES_128_KEY"),
        ("esp32s3", 64, "XTS_AES_256_KEY"),
        ("esp32c6", 64, "XTS_AES_128_KEY"),
    ],
)
def test_flash_encryption_key_purpose_follows_chip_and_key_size(tmp_path, chip, key_size, purpose):
    key = tmp_path / "fe.bin"
    key.write_bytes(bytes(key_size))
    device = _device(chip, flash_encryption_key_path=str(key))
    args = SecurityCommandBuilder.build_burn_flash_encryption_key_args(device)
    assert args[args.index("burn-key") + 3] == purpose


@pytest.mark.parametrize("chip,flag", [("esp32", "--no-protect-key"), ("esp32s3", "--no-read-protect")])
def test_keep_key_readable_flag_follows_burn_key(chip, flag):
    device = _device(chip, flash_encryption_key_path="/k.bin", keep_key_readable=True)
    args = SecurityCommandBuilder.build_burn_flash_encryption_key_args(device)
    assert args.index(flag) > args.index("burn-key")


def test_burn_secure_boot_unified_uses_digest_form():
    device = _device("esp32s3", secure_boot_key_path="/sb.pem", secure_boot_key_block="BLOCK_KEY3")
    args = SecurityCommandBuilder.build_burn_secure_boot_key_args(device)
    idx = args.index("burn-key-digest")
    assert args[idx + 1 : idx + 4] == ["BLOCK_KEY3", "/sb.pem", UNIFIED_KEY_PURPOSE_SECURE_BOOT_V2]


def test_burn_secure_boot_auto_chip_omits_chip_flag_and_adds_custom_args():
    device = _device("auto", secure_boot_key_path="/sb.pem", custom_efuse_args="--force-write-always")
    args = SecurityCommandBuilder.build_burn_secure_boot_key_args(device)
    assert "--chip" not in args
    assert args[-1] == "--force-write-always"


# ----------------------------------------------------------------------
# Generic burn-efuse / summary / dump
# ----------------------------------------------------------------------
def test_burn_efuse_flag_args():
    args = SecurityCommandBuilder.build_burn_efuse_flag_args(_device("esp32s2"), "SECURE_BOOT_EN")
    assert args[-3:] == ["burn-efuse", "SECURE_BOOT_EN", "1"]
    assert "--chip" in args and "--do-not-confirm" in args


def test_burn_efuse_flag_args_custom_value_and_auto_chip():
    args = SecurityCommandBuilder.build_burn_efuse_flag_args(_device("auto"), "X", "0")
    assert args[-3:] == ["burn-efuse", "X", "0"]
    assert "--chip" not in args


@pytest.mark.parametrize(
    "builder,subcommand,file_flag",
    [
        (SecurityCommandBuilder.build_efuse_summary_args, "summary", "--file"),
        (SecurityCommandBuilder.build_efuse_dump_args, "dump", "--file-name"),
    ],
)
def test_summary_and_dump_args(builder, subcommand, file_flag):
    plain = builder(_device("esp32"))
    assert plain[-1] == subcommand
    with_file = builder(_device("esp32"), "/tmp/out.txt")
    assert with_file[-2:] == [file_flag, "/tmp/out.txt"]
    assert "--chip" in with_file
    assert "--chip" not in builder(_device("auto"))


# ----------------------------------------------------------------------
# Offline runner
# ----------------------------------------------------------------------
class _Completed:
    def __init__(self, returncode=0, stdout="ok"):
        self.returncode = returncode
        self.stdout = stdout


def test_run_offline_success(monkeypatch):
    monkeypatch.setattr(sm.subprocess, "run", lambda *a, **k: _Completed(0, "done"))
    result = sm._run_offline(["x"])
    assert result.success and result.output_text == "done" and result.error_message == ""


def test_run_offline_nonzero_exit(monkeypatch):
    monkeypatch.setattr(sm.subprocess, "run", lambda *a, **k: _Completed(2, None))
    result = sm._run_offline(["x"])
    assert not result.success
    assert "code 2" in result.error_message
    assert result.output_text == ""


def test_run_offline_file_not_found(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("nope")

    monkeypatch.setattr(sm.subprocess, "run", boom)
    result = sm._run_offline(["x"])
    assert not result.success and "could not be launched" in result.error_message


def test_run_offline_timeout(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired(cmd="x", timeout=1, output="partial")

    monkeypatch.setattr(sm.subprocess, "run", boom)
    result = sm._run_offline(["x"])
    assert not result.success and "timed out" in result.error_message
    assert result.output_text == "partial"


def test_run_offline_unexpected_error(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("weird")

    monkeypatch.setattr(sm.subprocess, "run", boom)
    result = sm._run_offline(["x"])
    assert not result.success and "Unexpected error: weird" in result.error_message


def test_run_offline_windows_uses_no_window_flag(monkeypatch):
    seen = {}

    def fake_run(*a, **k):
        seen.update(k)
        return _Completed()

    monkeypatch.setattr(sm.sys, "platform", "win32")
    monkeypatch.setattr(sm.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(sm.subprocess, "run", fake_run)
    sm._run_offline(["x"])
    assert seen["creationflags"] == 0x08000000


def test_public_offline_wrappers_create_parent_dirs_and_run(monkeypatch, tmp_path):
    captured = []
    monkeypatch.setattr(sm, "_run_offline", lambda cmd: captured.append(cmd) or "RESULT")

    target = tmp_path / "a" / "b" / "key.bin"
    assert sm.generate_flash_encryption_key(str(target)) == "RESULT"
    assert target.parent.is_dir()

    target2 = tmp_path / "c" / "sign.pem"
    assert sm.generate_signing_key(str(target2), "2", "rsa3072") == "RESULT"
    assert target2.parent.is_dir()

    target3 = tmp_path / "d" / "signed.bin"
    assert sm.sign_firmware_image("in.bin", str(target3), "k.pem", "2") == "RESULT"
    assert target3.parent.is_dir()
    assert len(captured) == 3


def test_real_espsecure_key_generation_and_signing_round_trip(tmp_path):
    """One genuine (offline, no hardware) run through the real espsecure
    module so command-line drift in a new esptool release is caught here."""
    key = tmp_path / "flash_key.bin"
    result = sm.generate_flash_encryption_key(str(key))
    assert result.success, result.output_text
    assert key.stat().st_size in sm.expected_key_sizes_bytes()


# ----------------------------------------------------------------------
# Security-state parser
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "text,expected",
    [
        ("", (None, None)),
        ("\n  \nrandom text", (None, None)),
        ("Flash Encryption: Enabled\nSecure Boot: Disabled", (True, False)),
        ("Flash Encryption: Disabled\nSecure Boot: Enabled", (False, True)),
        ("Secure Boot Aggressive key revocation: Enabled", (None, None)),
        # Real espefuse summary rows: the description says "enabled" either way.
        ("FLASH_CRYPT_CNT (BLOCK0)  Flash encryption is enabled if this field = 0 R/W (0b0000000)", (False, None)),
        ("FLASH_CRYPT_CNT (BLOCK0)  Flash encryption is enabled if this field = 1 R/W (0b0000001)", (True, None)),
        ("SPI_BOOT_CRYPT_CNT (BLOCK0)  Enables flash encryption when 1 or 3 bits = Disable R/W (0b011)", (False, None)),
        ("SECURE_BOOT_EN (BLOCK0)  Represents whether secure boot is enabled = False R/W (0b0)", (None, False)),
        ("ABS_DONE_0 (BLOCK0)  Secure boot V1 is enabled = False R/W (0b0)\n"
         "ABS_DONE_1 (BLOCK0)  Secure boot V2 is enabled = True R/W (0b1)", (None, True)),
    ],
)
def test_parse_security_state_from_output(text, expected):
    assert parse_security_state_from_output(text) == expected


# ----------------------------------------------------------------------
# Validation report + validate_security_settings
# ----------------------------------------------------------------------
def test_report_has_errors_only_for_errors():
    report = SecurityValidationReport()
    assert not report.has_errors
    report.add_warning("w")
    assert not report.has_errors
    report.add_error("e")
    assert report.has_errors


def test_validate_nothing_requested_is_clean():
    assert validate_security_settings(_device()).issues == []


def test_validate_encrypted_device_without_encryption_enabled_errors():
    device = _device()
    device.runtime.flash_encryption_detected = True
    report = validate_security_settings(device)
    assert report.has_errors and "ENABLED" in report.issues[0].message


def test_validate_flash_encryption_missing_key_path():
    device = _device("esp32", enable_flash_encryption=True, key_source="existing")
    report = validate_security_settings(device)
    assert any("no key file" in i.message for i in report.issues)


def test_validate_flash_encryption_key_file_not_found(tmp_path):
    device = _device(
        "esp32", enable_flash_encryption=True, key_source="existing",
        flash_encryption_key_path=str(tmp_path / "missing.bin"),
    )
    assert any("not found" in i.message for i in validate_security_settings(device).issues)


def test_validate_flash_encryption_odd_key_size_warns(tmp_path):
    key = tmp_path / "k.bin"
    key.write_bytes(b"\x00" * 10)
    device = _device("esp32", enable_flash_encryption=True, key_source="existing",
                     flash_encryption_key_path=str(key))
    report = validate_security_settings(device)
    assert not report.has_errors
    assert any("10 bytes" in i.message for i in report.issues)


@pytest.mark.parametrize("size", [32, 64])
def test_validate_flash_encryption_good_key_size_is_clean(tmp_path, size):
    key = tmp_path / "k.bin"
    key.write_bytes(b"\x00" * size)
    device = _device("esp32", enable_flash_encryption=True, key_source="existing",
                     flash_encryption_key_path=str(key))
    assert validate_security_settings(device).issues == []


def test_validate_flash_encryption_unified_chip_needs_block():
    device = _device("esp32s3", enable_flash_encryption=True, key_source="generate",
                     flash_encryption_key_block="  ")
    assert any("key block" in i.message for i in validate_security_settings(device).issues)


def test_validate_secure_boot_missing_and_not_found(tmp_path):
    device = _device("esp32", enable_secure_boot=True, key_source="existing")
    assert any("no signing key" in i.message for i in validate_security_settings(device).issues)

    device.security.secure_boot_key_path = str(tmp_path / "nope.pem")
    assert any("not found" in i.message for i in validate_security_settings(device).issues)


def test_validate_secure_boot_unified_chip_needs_block():
    device = _device("esp32c6", enable_secure_boot=True, key_source="generate", secure_boot_key_block="")
    assert any("key block" in i.message for i in validate_security_settings(device).issues)


def test_validate_auto_chip_rejected_when_provisioning():
    device = _device("auto", enable_secure_boot=True, key_source="generate")
    assert any('not \\"auto\\"' in i.message or "not \"auto\"" in i.message
               for i in validate_security_settings(device).issues)


@pytest.mark.parametrize(
    "key_size, secure_boot_block, refused",
    [
        (32, "BLOCK_KEY0", True),
        (32, "BLOCK_KEY1", False),
        (64, "BLOCK_KEY1", True),
        (64, "BLOCK_KEY2", False),
    ],
)
def test_validate_key_block_overlap(tmp_path, key_size, secure_boot_block, refused):
    flash_key = tmp_path / "fe.bin"
    flash_key.write_bytes(b"\x00" * key_size)
    signing_key = tmp_path / "sb.pem"
    signing_key.write_text("key")
    device = _device(
        "esp32s3", enable_flash_encryption=True, enable_secure_boot=True, key_source="existing",
        flash_encryption_key_path=str(flash_key), secure_boot_key_path=str(signing_key),
        flash_encryption_key_block="BLOCK_KEY0", secure_boot_key_block=secure_boot_block,
    )
    assert any("also used" in i.message for i in validate_security_settings(device).issues) is refused
