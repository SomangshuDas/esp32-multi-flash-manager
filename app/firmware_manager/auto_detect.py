"""
auto_detect.py
===============
Builds FirmwareEntry objects from BIN files or a firmware folder,
automatically assigning well-known addresses to recognized filenames
(bootloader.bin, partition-table.bin, firmware.bin, ...) while leaving
unknown .bin files present but with an editable placeholder address so
the user can assign one manually.
"""

from __future__ import annotations

from pathlib import Path

from app.logging_setup.logger import get_logger
from app.models.firmware_model import FirmwareEntry
from app.utilities.constants import KNOWN_FIRMWARE_ADDRESSES

logger = get_logger(__name__)

# Fallback address offered to unrecognized .bin files so the field is never
# blank; the user is expected to edit it before flashing (validator will
# flag duplicate/blank addresses).
UNKNOWN_BIN_PLACEHOLDER_ADDRESS = "0x0"

_BOOTLOADER_BIN_NAME = "bootloader.bin"


def resolve_bootloader_address(chip_type: str | None) -> str:
    """
    Return the correct default bootloader flash address for `chip_type`.

    The offset differs by chip (0x1000 on the ESP32 and ESP32-S2, 0x0 on
    e.g. the ESP32-S3/C3/C6/H2, 0x2000 on e.g. the ESP32-C5/P4), so it is
    read from the installed esptool's own chip definitions rather than
    kept in a list here. An unknown chip, "auto" or None gets the classic
    0x1000 default from KNOWN_FIRMWARE_ADDRESSES.
    """
    chip = (chip_type or "").strip().lower()
    try:
        from esptool.targets import CHIP_DEFS  # type: ignore[import-not-found]

        return hex(CHIP_DEFS[chip].BOOTLOADER_FLASH_OFFSET)
    except (ImportError, KeyError, AttributeError):
        return KNOWN_FIRMWARE_ADDRESSES[_BOOTLOADER_BIN_NAME]


def apply_bootloader_address(entries: list[FirmwareEntry], chip_type: str | None) -> list[FirmwareEntry]:
    """
    Return independent copies of `entries` for a device with `chip_type`,
    moving a `bootloader.bin` that still sits at the classic default
    (0x1000) to that chip's own offset. Any other address was chosen
    deliberately and is left alone.
    """
    default = KNOWN_FIRMWARE_ADDRESSES[_BOOTLOADER_BIN_NAME]
    target = resolve_bootloader_address(chip_type)
    copies = [entry.duplicate() for entry in entries]
    for entry in copies:
        if entry.file_name.lower() == _BOOTLOADER_BIN_NAME and entry.address.strip().lower() == default:
            entry.address = target
    return copies


def detect_firmware_files(paths: list[str], chip_type: str | None = None) -> list[FirmwareEntry]:
    """
    Build FirmwareEntry objects for `paths`, assigning each the default
    address for its file name. Every way of adding a BIN from disk (Add
    BIN..., drag and drop, folder scan) goes through here, so they all
    detect addresses the same way.

    Recognized files are ordered by their flash address; unknown files are
    appended afterwards in the order given, with
    UNKNOWN_BIN_PLACEHOLDER_ADDRESS.

    `chip_type` only changes the address of a recognized `bootloader.bin`
    (see resolve_bootloader_address()).
    """
    known: list[FirmwareEntry] = []
    unknown: list[FirmwareEntry] = []

    for path in paths:
        lower_name = Path(path).name.lower()
        if lower_name == _BOOTLOADER_BIN_NAME:
            address = resolve_bootloader_address(chip_type)
        else:
            address = KNOWN_FIRMWARE_ADDRESSES.get(lower_name)
        entry = FirmwareEntry(file_path=str(path), address=address or UNKNOWN_BIN_PLACEHOLDER_ADDRESS)
        entry.refresh()
        if address:
            known.append(entry)
        else:
            unknown.append(entry)

    # Sort known entries by their numeric address so bootloader comes first.
    known.sort(key=lambda e: int(e.address, 16))
    return known + unknown


def scan_firmware_folder(folder_path: str, chip_type: str | None = None) -> list[FirmwareEntry]:
    """
    Scan `folder_path` (non-recursive) for .bin files and return a list of
    FirmwareEntry objects with addresses pre-assigned for recognized names.
    Recognized files are ordered by their flash address; unknown files are
    appended afterwards in alphabetical order.

    `chip_type` is the target device's chip (e.g. "esp32s3"), if known at
    scan time -- see resolve_bootloader_address(): it only changes the
    default address offered for a recognized `bootloader.bin`, nothing
    else. Pass None (the default) when no specific device/chip is known
    yet (e.g. Assign Firmware Set to Devices, which applies one imported
    set across possibly-mixed-chip devices and adjusts the bootloader
    address per device with apply_bootloader_address()); the classic
    0x1000 default is used until then.
    """
    folder = Path(folder_path)
    if not folder.is_dir():
        logger.warning("scan_firmware_folder called on non-directory: %s", folder_path)
        return []

    bin_files = sorted(
        [f for f in folder.iterdir() if f.is_file() and f.suffix.lower() == ".bin"],
        key=lambda f: f.name.lower(),
    )

    result = detect_firmware_files([str(f) for f in bin_files], chip_type)
    logger.info("Auto-detected %d firmware file(s) in %s", len(result), folder_path)
    return result
