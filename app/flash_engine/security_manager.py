"""
security_manager.py
====================
Flash encryption / secure boot provisioning, built entirely on top of the
official `espsecure` and `espefuse` command-line tools (both ship inside
the same `esptool` PyPI package this app already depends on). This module
never implements any cryptographic primitive, key-derivation, or eFuse
wire-protocol logic itself -- it only builds argument lists for those
tools and (for the offline, no-hardware operations) runs them, exactly the
same design as FlashCommandBuilder / bin_merge.py do for `esptool` itself.

Command mapping (espsecure/espefuse 5.x, hyphenated Click-style names --
matches the `esptool>=5.6.0` pin in requirements.txt):

  Key generation (offline, no device):
    espsecure generate-flash-encryption-key <keyfile>
    espsecure generate-signing-key --version {1,2} [--scheme ...] <keyfile>

  Image signing for Secure Boot (offline, no device):
    espsecure sign-data --version {1,2} --keyfile <key> -o <out> <in>

  Burning eFuses (ONLINE -- talks to real hardware, irreversible):
    Legacy ESP32:
      espefuse --port P burn-key flash_encryption <keyfile> [--no-protect-key]
      espefuse --port P burn-key secure_boot_v1   <32-byte keyfile>
      espefuse --port P burn-key-digest <signing key>         (Secure Boot V2)
    Unified eFuse table chips (S2/S3/C3/C6/H2/...):
      espefuse --port P burn-key-digest BLOCK_KEYn <signing key> SECURE_BOOT_DIGEST0
      espefuse --port P burn-key BLOCK_KEYn <keyfile> XTS_AES_128_KEY [--no-read-protect]
        (XTS_AES_256_KEY for a 64-byte key on the chips in XTS_AES_256_CHIPS)
    Secure Boot is not provisioned on ESP32-C2.

  Reading back (ONLINE, read-only):
    espefuse --port P summary
    espefuse --port P dump

Everything that touches real hardware (burn-key / burn-key-digest /
burn-efuse) is run through the same FlashProcess/QThread pattern as actual
flashing (see app/workers/security_worker.py), never synchronously, and is
always preceded by this app's own explicit UI confirmation (see
app/ui/provision_confirm_dialog.py) plus `--do-not-confirm` passed to
espefuse itself -- that flag *skips espefuse's own interactive terminal
prompt*, which would otherwise hang forever against a piped subprocess; it
does not skip any safety check inside espefuse, and it is never used
without this app's own confirmation dialog having already been accepted.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.flash_engine.esptool_wrapper import espsecure_command_prefix
from app.logging_setup.logger import get_logger
from app.models.device_model import DeviceConfig
from app.utilities.constants import (
    LEGACY_BLOCK_FLASH_ENCRYPTION,
    LEGACY_BLOCK_SECURE_BOOT_V1,
    LEGACY_BLOCK_SECURE_BOOT_V2,
    LEGACY_EFUSE_CHIPS,
    UNIFIED_KEY_PURPOSE_FLASH_ENCRYPTION,
    UNIFIED_KEY_PURPOSE_FLASH_ENCRYPTION_256,
    UNIFIED_KEY_PURPOSE_SECURE_BOOT_V2,
    XTS_AES_256_CHIPS,
)
from app.utilities.helpers import validate_extra_esptool_args

logger = get_logger(__name__)

# Offline key-gen/signing is fast, local, and CPU-bound -- capped generously
# the same way bin_merge.py caps its own offline esptool call.
OFFLINE_TIMEOUT_SECONDS = 60


def _custom_efuse_args_tokens(sec) -> list[str]:
    """
    Shared by both burn-key command builders below, as the single source
    of truth for splitting ``sec.custom_efuse_args``. Validates first
    (see app.utilities.helpers.validate_extra_esptool_args) as a
    defense-in-depth check on top of validator.py's own pre-upload
    check, since this is also reachable from a script driving
    SecurityCommandBuilder directly without going through the UI's
    pre-upload validation first.
    """
    raw = sec.custom_efuse_args.strip()
    if not raw:
        return []
    error = validate_extra_esptool_args(raw)
    if error:
        raise ValueError(f"Refusing to build espefuse command: custom eFuse arguments are invalid: {error}")
    import shlex
    return shlex.split(raw)


def is_legacy_efuse_chip(chip_type: str) -> bool:
    """True if `chip_type` uses espefuse's legacy fixed-block-name scheme
    (currently just the original ESP32) rather than the unified eFuse
    table (BLOCK_KEYn + explicit key-purpose) every newer chip uses."""
    return (chip_type or "").lower() in LEGACY_EFUSE_CHIPS


def _flash_encryption_key_purpose(device: DeviceConfig) -> str:
    """The espefuse key purpose matching this chip and key file size. A 64-byte
    key is XTS-AES-256 (chips in XTS_AES_256_CHIPS only); every other case is XTS-AES-128, which
    takes the 32-byte key that `generate-flash-encryption-key` produces."""
    try:
        size = Path(device.security.flash_encryption_key_path).stat().st_size
    except OSError:
        size = 32
    if size == 64 and (device.chip_type or "").lower() in XTS_AES_256_CHIPS:
        return UNIFIED_KEY_PURPOSE_FLASH_ENCRYPTION_256
    return UNIFIED_KEY_PURPOSE_FLASH_ENCRYPTION


class SecurityCommandBuilder:
    """Builds `espsecure`/`espefuse` CLI argument lists. Mirrors
    FlashCommandBuilder's role for `esptool` -- see this module's
    docstring for the exact commands each method maps to."""

    # ------------------------------------------------------------------
    # Offline: key generation / image signing (no device connection)
    # ------------------------------------------------------------------
    @staticmethod
    def build_generate_flash_encryption_key_args(output_path: str) -> list[str]:
        args = espsecure_command_prefix()
        args += ["generate-flash-encryption-key", output_path]
        return args

    @staticmethod
    def build_generate_signing_key_args(output_path: str, version: str, scheme: str = "") -> list[str]:
        args = espsecure_command_prefix()
        args += ["generate-signing-key", "--version", version]
        # --scheme only applies to Secure Boot V2; V1 is always RSA-3072.
        if version == "2" and scheme:
            args += ["--scheme", scheme]
        args += [output_path]
        return args

    @staticmethod
    def build_sign_data_args(input_path: str, output_path: str, keyfile: str, version: str) -> list[str]:
        args = espsecure_command_prefix()
        args += ["sign-data", "--version", version, "--keyfile", keyfile, "--output", output_path, input_path]
        return args

    # ------------------------------------------------------------------
    # Online: burning eFuses (irreversible -- see module docstring)
    # ------------------------------------------------------------------
    @staticmethod
    def build_burn_flash_encryption_key_args(device: DeviceConfig) -> list[str]:
        """
        Burn the flash-encryption AES key into the correct eFuse block for
        `device.chip_type`. Uses the legacy fixed-block form for the
        original ESP32, and the unified BLOCK_KEYn + explicit purpose form
        for every other supported chip.
        """
        sec = device.security
        args = ["--port", device.com_port, "--baud", str(device.baud_rate)]
        if device.chip_type and device.chip_type != "auto":
            args = ["--chip", device.chip_type] + args
        args += ["--do-not-confirm"]  # this app's own dialog is the confirmation gate -- see module docstring
        from app.flash_engine.esptool_wrapper import espefuse_command_prefix
        prefix = espefuse_command_prefix()

        if is_legacy_efuse_chip(device.chip_type):
            args += ["burn-key", LEGACY_BLOCK_FLASH_ENCRYPTION, sec.flash_encryption_key_path]
        else:
            # Unified eFuse table chips: burn-key takes an explicit
            # key-purpose alongside the block + keyfile.
            args += [
                "burn-key",
                sec.flash_encryption_key_block,
                sec.flash_encryption_key_path,
                _flash_encryption_key_purpose(device),
            ]
        # espefuse read/write-protects a burned key by default (recommended for
        # production). keep_key_readable opts out; the flags are options of
        # burn-key, so they must follow it.
        if sec.keep_key_readable:
            args += ["--no-protect-key" if is_legacy_efuse_chip(device.chip_type) else "--no-read-protect"]
        args += _custom_efuse_args_tokens(sec)
        return prefix + args

    @staticmethod
    def build_burn_secure_boot_key_args(device: DeviceConfig) -> list[str]:
        """Burn the secure-boot (signing) public-key digest into the
        correct eFuse block, legacy or unified scheme as above."""
        sec = device.security
        args = ["--port", device.com_port, "--baud", str(device.baud_rate)]
        if device.chip_type and device.chip_type != "auto":
            args = ["--chip", device.chip_type] + args
        args += ["--do-not-confirm"]

        from app.flash_engine.esptool_wrapper import espefuse_command_prefix
        prefix = espefuse_command_prefix()

        if is_legacy_efuse_chip(device.chip_type):
            if sec.secure_boot_version == "1":
                args += ["burn-key", LEGACY_BLOCK_SECURE_BOOT_V1, sec.secure_boot_key_path]
            else:
                # ESP32 V2 stores a digest of the signing key, in a fixed block.
                args += ["burn-key-digest", sec.secure_boot_key_path]
        else:
            # burn-key-digest computes the digest of the given public-key
            # file at burn time -- the correct form for Secure Boot V2,
            # which stores a key digest in eFuse, not the raw key itself.
            args += [
                "burn-key-digest",
                sec.secure_boot_key_block,
                sec.secure_boot_key_path,
                UNIFIED_KEY_PURPOSE_SECURE_BOOT_V2,
            ]
        args += _custom_efuse_args_tokens(sec)
        return prefix + args

    @staticmethod
    def build_burn_efuse_flag_args(device: DeviceConfig, efuse_name: str, value: str = "1") -> list[str]:
        """
        Burn a single boolean/enum-style eFuse (e.g. enabling Secure Boot
        or locking Flash Encryption into release mode). This is a
        deliberately generic passthrough -- the exact eFuse name to burn
        differs per chip family and espefuse itself is the authority on
        what's valid (`espefuse --chip <chip> burn-efuse --help` lists the
        allowed names), so this app does not hardcode a fixed set.
        """
        from app.flash_engine.esptool_wrapper import espefuse_command_prefix
        prefix = espefuse_command_prefix()
        args = ["--port", device.com_port, "--baud", str(device.baud_rate)]
        if device.chip_type and device.chip_type != "auto":
            args = ["--chip", device.chip_type] + args
        args += ["--do-not-confirm", "burn-efuse", efuse_name, value]
        return prefix + args

    # ------------------------------------------------------------------
    # Online, read-only
    # ------------------------------------------------------------------
    @staticmethod
    def build_efuse_summary_args(device: DeviceConfig, output_path: str = "") -> list[str]:
        from app.flash_engine.esptool_wrapper import espefuse_command_prefix
        prefix = espefuse_command_prefix()
        args = ["--port", device.com_port, "--baud", str(device.baud_rate)]
        if device.chip_type and device.chip_type != "auto":
            args = ["--chip", device.chip_type] + args
        args += ["summary"]
        if output_path:
            args += ["--file", output_path]
        return prefix + args

    @staticmethod
    def build_efuse_dump_args(device: DeviceConfig, output_path: str = "") -> list[str]:
        from app.flash_engine.esptool_wrapper import espefuse_command_prefix
        prefix = espefuse_command_prefix()
        args = ["--port", device.com_port, "--baud", str(device.baud_rate)]
        if device.chip_type and device.chip_type != "auto":
            args = ["--chip", device.chip_type] + args
        args += ["dump"]
        if output_path:
            args += ["--file-name", output_path]
        return prefix + args


@dataclass
class OfflineSecurityResult:
    success: bool
    command: list[str]
    output_text: str
    error_message: str = ""


def _run_offline(command: list[str]) -> OfflineSecurityResult:
    """Run an offline (no hardware) espsecure command synchronously --
    synchronous because key generation/signing completes in well under a
    second and needs no cancel/progress UI."""
    logger.info("Running offline security command: %s", " ".join(command))
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=OFFLINE_TIMEOUT_SECONDS,
            creationflags=creationflags,
        )
    except FileNotFoundError as exc:
        logger.exception("espsecure executable/module not found")
        return OfflineSecurityResult(
            success=False, command=command, output_text="",
            error_message=f"espsecure could not be launched (is it installed?): {exc}",
        )
    except subprocess.TimeoutExpired as exc:
        logger.exception("Offline security command timed out")
        return OfflineSecurityResult(
            success=False, command=command, output_text=exc.output or "",
            error_message=f"Command timed out after {OFFLINE_TIMEOUT_SECONDS}s.",
        )
    except Exception as exc:  # noqa: BLE001 - must never crash the app
        logger.exception("Unexpected error running offline security command")
        return OfflineSecurityResult(
            success=False, command=command, output_text="", error_message=f"Unexpected error: {exc}",
        )

    output_text = completed.stdout or ""
    if completed.returncode == 0:
        return OfflineSecurityResult(success=True, command=command, output_text=output_text)
    return OfflineSecurityResult(
        success=False, command=command, output_text=output_text,
        error_message=f"espsecure exited with code {completed.returncode}.",
    )


def generate_flash_encryption_key(output_path: str) -> OfflineSecurityResult:
    """Generate a new random AES flash-encryption key file via
    `espsecure generate-flash-encryption-key`. The key material itself is
    produced entirely by espsecure -- this function only invokes it."""
    Path(output_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    command = SecurityCommandBuilder.build_generate_flash_encryption_key_args(output_path)
    return _run_offline(command)


def generate_signing_key(output_path: str, version: str, scheme: str = "") -> OfflineSecurityResult:
    """Generate a new secure-boot signing key via
    `espsecure generate-signing-key`."""
    Path(output_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    command = SecurityCommandBuilder.build_generate_signing_key_args(output_path, version, scheme)
    return _run_offline(command)


def sign_firmware_image(input_path: str, output_path: str, keyfile: str, version: str) -> OfflineSecurityResult:
    """Sign a bootloader/app image for Secure Boot via `espsecure
    sign-data`. The signature itself is computed entirely by espsecure."""
    Path(output_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    command = SecurityCommandBuilder.build_sign_data_args(input_path, output_path, keyfile, version)
    return _run_offline(command)


# --------------------------------------------------------------------------
# Pre-provisioning validation -- see app/flash_engine/validator.py for how
# this is wired into the shared pre-upload/pre-provision report. Kept in
# this module (rather than validator.py) since it is specific to security
# settings and needs no hardware/port state, only the device's own config.
# --------------------------------------------------------------------------


def expected_key_sizes_bytes() -> tuple[int, ...]:
    """Flash-encryption key file sizes the app expects: 32 bytes (what key
    generation produces; XTS-AES-128 on unified eFuse table chips) or 64 bytes
    (XTS-AES-256, chips in XTS_AES_256_CHIPS only). Used
    only as a loose sanity check, not a hard chip-specific validation --
    espefuse itself is the final authority when the key is actually burned.
    """
    return (32, 64)


def parse_security_state_from_output(text: str) -> tuple[bool | None, bool | None]:
    """
    Best-effort parse of `esptool get-security-info` / `espefuse summary`
    text output into (flash_encryption_enabled, secure_boot_enabled).
    Returns None for either value when it can't be determined confidently
    from the text -- callers must treat None as "unknown", not "disabled".
    This only feeds the pre-upload "device already encrypted" warning
    (see validate_security_settings); it is never used to decide whether
    it's safe to burn anything.
    """
    flash_encryption: bool | None = None
    secure_boot: bool | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip().lower()

        # get-security-info prints an explicit verdict.
        verdict = re.match(r"(flash encryption|secure boot):\s*(enabled|disabled)\b", line)
        if verdict:
            if verdict.group(1) == "flash encryption":
                flash_encryption = verdict.group(2) == "enabled"
            else:
                secure_boot = verdict.group(2) == "enabled"
            continue

        # espefuse summary: judge by the eFuse's value only. The description
        # text on the same row contains words such as "enabled" even on a
        # blank chip. Encryption is on when an odd number of counter bits is set.
        counter = re.match(r"(?:flash_crypt_cnt|spi_boot_crypt_cnt)\s.*=.*\(0b([01]+)\)", line)
        if counter:
            flash_encryption = counter.group(1).count("1") % 2 == 1
            continue
        enable_bit = re.match(r"(?:secure_boot_en|abs_done_[01])\s.*=\s*(true|false)\b", line)
        if enable_bit:
            # ESP32 has two such bits (V1 and V2); either one means enabled.
            secure_boot = bool(secure_boot) or enable_bit.group(1) == "true"
    return flash_encryption, secure_boot


@dataclass
class SecurityValidationIssue:
    is_error: bool
    message: str


@dataclass
class SecurityValidationReport:
    issues: list[SecurityValidationIssue] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(i.is_error for i in self.issues)

    def add_error(self, message: str) -> None:
        self.issues.append(SecurityValidationIssue(True, message))

    def add_warning(self, message: str) -> None:
        self.issues.append(SecurityValidationIssue(False, message))


def needs_esp32_revision_check(device: DeviceConfig) -> bool:
    """True when provisioning must read the chip revision before burning:
    Secure Boot V2 on the original ESP32."""
    sec = device.security
    return (
        sec.enable_secure_boot
        and sec.secure_boot_version == "2"
        and (device.chip_type or "").lower() == "esp32"
    )


def parse_chip_revision(text: str) -> tuple[int, int] | None:
    """Return (major, minor) from esptool's "Chip type: ... (revision vX.Y)"
    line, or None when no such line is present."""
    match = re.search(r"chip type:.*\(revision v(\d+)\.(\d+)\)", text, re.IGNORECASE)
    return (int(match.group(1)), int(match.group(2))) if match else None


def _check_key_block_overlap(device: DeviceConfig, report: SecurityValidationReport) -> None:
    """Refuse a job whose secure-boot digest would land in a block the flash
    encryption key already uses. Flash encryption burns first, so espefuse
    would only reject the second burn after the first was made permanent."""
    sec = device.security
    fe_block = sec.flash_encryption_key_block.strip().upper()
    sb_block = sec.secure_boot_key_block.strip().upper()
    used = {fe_block}
    # Only an existing key file can be 64 bytes; a generated key is 32.
    numbered = re.fullmatch(r"BLOCK_KEY(\d)", fe_block)
    if (
        numbered and sec.key_source == "existing"
        and _flash_encryption_key_purpose(device) == UNIFIED_KEY_PURPOSE_FLASH_ENCRYPTION_256
    ):
        used.add(f"BLOCK_KEY{int(numbered.group(1)) + 1}")
    if sb_block and sb_block in used:
        report.add_error(
            f"The Secure Boot key block {sb_block} is also used by the flash encryption key "
            f"({' and '.join(sorted(used))}). Choose a different block."
        )


def validate_security_settings(device: DeviceConfig) -> SecurityValidationReport:
    """
    Pre-flight sanity checks for a device's SecurityConfig, run before any
    key generation, signing, or eFuse burning. Pure and offline -- reads
    only the local filesystem (to check key files) and the device's own
    in-memory config/runtime state, never touches hardware. Checks for
    missing key files, key/chip size mismatches, and flashing unencrypted
    firmware to a device already showing flash encryption enabled.
    """
    report = SecurityValidationReport()
    sec = device.security

    if not sec.enable_flash_encryption and not sec.enable_secure_boot:
        # Nothing security-related requested for this device -- still worth
        # flagging the single most dangerous foot-gun even when the user
        # hasn't touched these settings at all: a device this app has
        # previously read back as flash-encryption-enabled, about to
        # receive a plain, unencrypted write-flash.
        if device.runtime.flash_encryption_detected is True:
            report.add_error(
                "This device was last read back as having Flash Encryption ENABLED, but this "
                "flash job has Flash Encryption turned off. An encrypted device generally "
                "refuses (or corrupts) a plaintext write. Enable Flash Encryption for this "
                "device below, or re-read its current state via Read Flash / eFuse / Chip Info "
                "if you believe this is stale."
            )
        return report

    if sec.enable_flash_encryption:
        if sec.key_source == "existing":
            if not sec.flash_encryption_key_path.strip():
                report.add_error("Flash Encryption is enabled but no key file has been selected.")
            elif not Path(sec.flash_encryption_key_path).is_file():
                report.add_error(f"Flash encryption key file not found: {sec.flash_encryption_key_path}")
            else:
                size = Path(sec.flash_encryption_key_path).stat().st_size
                if size not in expected_key_sizes_bytes():
                    report.add_warning(
                        f"Flash encryption key file is {size} bytes; typical AES-XTS keys for "
                        f"esptool/espefuse are {' or '.join(str(s) for s in expected_key_sizes_bytes())} "
                        "bytes. Double-check this is the correct key for this chip before burning it."
                    )
        if not is_legacy_efuse_chip(device.chip_type) and not sec.flash_encryption_key_block.strip():
            report.add_error("Select an eFuse key block to burn the flash encryption key into.")

    if sec.enable_secure_boot:
        if sec.key_source == "existing":
            if not sec.secure_boot_key_path.strip():
                report.add_error("Secure Boot is enabled but no signing key file has been selected.")
            elif not Path(sec.secure_boot_key_path).is_file():
                report.add_error(f"Secure boot key file not found: {sec.secure_boot_key_path}")
        # ESP32 V1 burns a raw 32-byte key, not the PEM signing key this app
        # generates. Refuse up front, before any other eFuse has been burned.
        if is_legacy_efuse_chip(device.chip_type) and sec.secure_boot_version == "1":
            key = Path(sec.secure_boot_key_path)
            if sec.key_source != "existing" or (key.is_file() and key.stat().st_size != 32):
                report.add_error(
                    "Secure Boot V1 on ESP32 needs an existing 32-byte raw key file. "
                    "A generated PEM signing key cannot be burned for V1."
                )
        # ESP32-C2 keeps the digest in half of BLOCK_KEY0 and takes a different
        # espefuse command. Refuse up front rather than fail part-way through.
        if (device.chip_type or "").lower() == "esp32c2":
            report.add_error("Secure Boot provisioning is not supported for ESP32-C2.")
        if not is_legacy_efuse_chip(device.chip_type) and not sec.secure_boot_key_block.strip():
            report.add_error("Select an eFuse key block to burn the secure boot key digest into.")

    if (
        sec.enable_flash_encryption and sec.enable_secure_boot
        and not is_legacy_efuse_chip(device.chip_type)
        and (device.chip_type or "").lower() != "esp32c2"
    ):
        _check_key_block_overlap(device, report)

    if device.chip_type == "auto" and (sec.enable_flash_encryption or sec.enable_secure_boot):
        report.add_error(
            "A specific chip must be selected (not \"auto\") before provisioning -- espefuse needs "
            "to know the exact target to pick the correct eFuse layout."
        )

    return report
