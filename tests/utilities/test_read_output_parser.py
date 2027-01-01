"""
tests/utilities/test_read_output_parser.py
==========================================
Unit tests for app/utilities/read_output_parser.py -- the pure, forgiving
text parser that feeds the Read Device dialog's Summary tab and the
flash-history MAC-address traceability capture.
"""

from __future__ import annotations

import pytest

from app.utilities import read_output_parser as parser
from app.utilities.constants import (
    READ_MODE_CHIP_INFO,
    READ_MODE_EFUSE_SUMMARY,
    READ_MODE_FLASH_ID,
    READ_MODE_READ_FLASH,
    READ_MODE_SECURITY_INFO,
)

CHIP_INFO_OUTPUT = """\
>>> esptool chip-id
Connected to ESP32-S3 on COM3:
Chip type:          ESP32-S3 (revision v0.1)
Features:           WiFi, BLE, Embedded PSRAM 8MB
Crystal frequency:  40MHz
MAC:                24:0a:c4:00:11:22
Chip ID: 0x00000009
"""

FLASH_ID_OUTPUT = """\
Manufacturer: ef
Device: 4016
Detected flash size: 4MB
Flash type set in eFuse: quad (4 data lines)
Flash voltage set by eFuse: 3.3V
"""

SECURITY_OUTPUT = """\
Security Information:
=====================
Flags: 0x00000000 (0b0)
Chip ID: 9
API Version: 1
Secure Boot: Enabled
Secure Boot Aggressive key revocation: Enabled
Flash Encryption: Disabled
SPI Boot Crypt Count (SPI_BOOT_CRYPT_CNT): 0x0
Dcache in UART download mode: Disabled
Icache in UART download mode: Disabled
JTAG: Permanently Disabled
USB Access: Disabled
"""


def test_chip_info_extracts_all_rows():
    rows = dict(parser.parse_read_output(READ_MODE_CHIP_INFO, CHIP_INFO_OUTPUT))
    assert rows["Chip Model"] == "ESP32-S3"
    assert rows["Silicon Revision"] == "v0.1"
    assert rows["Features"] == "WiFi, BLE, Embedded PSRAM 8MB"
    assert rows["Crystal Frequency"] == "40MHz"
    assert rows["MAC Address"] == "24:0a:c4:00:11:22"
    assert rows["Chip ID"] == "0x00000009"


def test_chip_info_ignores_own_command_echo_lines():
    rows = parser.parse_read_output(READ_MODE_CHIP_INFO, ">>> MAC: aa:bb:cc:dd:ee:ff\n")
    assert rows == []


def test_flash_id_extracts_all_rows():
    rows = dict(parser.parse_read_output(READ_MODE_FLASH_ID, FLASH_ID_OUTPUT))
    assert rows["Flash Manufacturer ID"] == "ef"
    assert rows["Flash Device ID"] == "4016"
    assert rows["Detected Flash Size"] == "4MB"
    assert rows["Flash Type (eFuse)"].startswith("quad")
    assert rows["Flash Voltage"] == "3.3V"


def test_security_info_extracts_labelled_rows():
    rows = dict(parser.parse_read_output(READ_MODE_SECURITY_INFO, SECURITY_OUTPUT))
    assert rows == {
        "Security Flags": "0x00000000",
        "Secure Boot Enabled": "Enabled",
        "Secure Boot Aggressive Revoke": "Enabled",
        "Flash Encryption": "Disabled",
        "Flash Encryption Counter": "0x0",
        "JTAG": "Permanently Disabled",
        "Download-Mode Dcache": "Disabled",
        "Download-Mode Icache": "Disabled",
        "USB Access": "Disabled",
        "Chip ID": "9",
        "Security Info API Version": "1",
    }


def test_mac_skips_eui64_line_and_uses_base_mac():
    text = (
        "MAC:                60:55:f9:ff:fe:f7:2c:a2\n"
        "BASE MAC:           60:55:f9:f7:2c:a2\n"
        "MAC_EXT:            ff:fe\n"
    )
    assert parser.extract_mac_address(text) == "60:55:f9:f7:2c:a2"


def test_efuse_summary_parses_same_line_and_wrapped_values():
    text = (
        "MAC (BLOCK1)    Factory MAC Address   = 24:0a:c4:00:11:22 (OK) R/W\n"
        "FLASH_CRYPT_CNT (BLOCK0)   Flash encryption mode counter\n"
        "   = 0 R/W (0x0)\n"
        "JTAG_DISABLE (BLOCK0)   Disable JTAG   = True R/W\n"
        "UNRELATED_FIELD (BLOCK0)  something   = 5 R/W\n"
    )
    rows = dict(parser.parse_read_output(READ_MODE_EFUSE_SUMMARY, text))
    assert rows["MAC Address"] == "24:0a:c4:00:11:22"
    assert rows["Flash Encryption Counter"] == "0"
    assert rows["JTAG Disabled"] == "True"
    assert "UNRELATED_FIELD" not in rows


def test_efuse_summary_label_not_duplicated_for_aliased_fields():
    text = (
        "MAC (BLOCK1)  mac  = 11:22:33:44:55:66 R/W\n"
        "MAC_FACTORY (BLOCK1)  mac  = aa:bb:cc:dd:ee:ff R/W\n"
    )
    rows = parser.parse_read_output(READ_MODE_EFUSE_SUMMARY, text)
    assert [label for label, _ in rows].count("MAC Address") == 1


def test_efuse_row_with_no_value_anywhere_is_skipped():
    rows = parser.parse_read_output(READ_MODE_EFUSE_SUMMARY, "JTAG_DISABLE (BLOCK0) no value here")
    assert rows == []


def test_extract_efuse_value_returns_none_without_equals():
    assert parser._extract_efuse_value("no equals sign") is None


def test_read_flash_uses_request_context_only():
    rows = dict(
        parser.parse_read_output(
            READ_MODE_READ_FLASH,
            "progress 10%\n",
            address="0x1000",
            size="0x2000",
            output_path="/tmp/out.bin",
            duration_seconds=3.0,
        )
    )
    assert rows["Start Address"] == "0x1000"
    assert rows["Requested Size"] == "0x2000"
    assert rows["Requested Size (bytes)"]
    assert rows["Saved To"] == "/tmp/out.bin"
    assert rows["Duration"]


def test_read_flash_with_unparseable_size_has_no_bytes_row():
    rows = dict(parser.parse_read_output(READ_MODE_READ_FLASH, "", size="lots"))
    assert rows == {"Requested Size": "lots"}


def test_read_flash_with_nothing_returns_empty():
    assert parser.parse_read_output(READ_MODE_READ_FLASH, "") == []


@pytest.mark.parametrize("text", ["", None, "   \n\n"])
def test_blank_output_returns_empty_list(text):
    assert parser.parse_read_output(READ_MODE_CHIP_INFO, text) == []


def test_unknown_mode_returns_empty_list():
    assert parser.parse_read_output("not-a-mode", "Chip is ESP32") == []


@pytest.mark.parametrize(
    "value,expected",
    [("0x10", 16), ("32", 32), ("  7 ", 7), ("zz", None), ("", None), (None, None)],
)
def test_try_parse_int(value, expected):
    assert parser._try_parse_int(value) == expected


def test_extract_mac_address_found_and_missing():
    assert parser.extract_mac_address("MAC: AA:BB:CC:DD:EE:FF") == "AA:BB:CC:DD:EE:FF"
    assert parser.extract_mac_address("nothing here") is None
    assert parser.extract_mac_address("") is None
    assert parser.extract_mac_address(None) is None


def test_extract_mac_address_never_raises(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(parser, "_first_match", boom)
    assert parser.extract_mac_address("MAC: AA:BB:CC:DD:EE:FF") is None
