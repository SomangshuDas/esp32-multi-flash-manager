"""
tests/workers/test_security_worker.py
=====================================
Covers app/workers/security_worker.py (ProvisionWorker): key generation,
eFuse-burn sequencing, cancel points, stall handling, keychain opt-in and
error paths -- all against fakes, never real espefuse/hardware.
"""

from __future__ import annotations

import pytest

from app.flash_engine.security_manager import OfflineSecurityResult
from app.models.device_model import DeviceConfig, SecurityConfig
from app.utilities.constants import (
    STATUS_BURNING,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_GENERATING_KEY,
)
from app.workers import security_worker as sw
from app.workers.security_worker import ProvisionWorker


def _fake_process(lines=(), return_code=0, start_error=None):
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


def _ok(text="generated\n\nkey ok"):
    return lambda *a, **k: OfflineSecurityResult(success=True, command=["x"], output_text=text)


def _fail():
    return lambda *a, **k: OfflineSecurityResult(
        success=False, command=["x"], output_text="bad output", error_message="it broke"
    )


def _make(chip="esp32s3", **sec):
    device = DeviceConfig(name="Dev", com_port="COM5", chip_type=chip)
    device.security = SecurityConfig(**sec)
    worker = ProvisionWorker(device, stall_timeout=1)
    events = {"status": [], "log": [], "done": []}
    worker.status_changed.connect(lambda d, s: events["status"].append(s))
    worker.log_line.connect(lambda d, l: events["log"].append(l))
    worker.finished_provision.connect(lambda d, ok, msg, dur: events["done"].append((ok, msg)))
    return worker, events


def test_default_stall_timeout_comes_from_settings():
    device = DeviceConfig(name="D", com_port="COM1")
    assert ProvisionWorker(device)._stall_timeout > 0


def test_full_success_generate_and_burn_both(qapp, monkeypatch):
    monkeypatch.setattr(sw, "generate_flash_encryption_key", _ok())
    monkeypatch.setattr(sw, "generate_signing_key", _ok())
    fake = _fake_process(["burning..."], 0)
    monkeypatch.setattr(sw, "FlashProcess", fake)
    worker, ev = _make(
        enable_flash_encryption=True, enable_secure_boot=True, key_source="generate",
        flash_encryption_key_path="/k.bin", secure_boot_key_path="/s.pem",
    )
    worker._run_impl()
    assert ev["done"] == [(True, "Provisioning completed successfully.")]
    assert ev["status"].count(STATUS_GENERATING_KEY) == 2
    assert ev["status"].count(STATUS_BURNING) == 2
    assert ev["status"][-1] == STATUS_COMPLETED
    assert len(fake.instances) == 2
    assert "burning..." in ev["log"]


def test_existing_keys_skip_generation(qapp, monkeypatch):
    def must_not_run(*a, **k):
        raise AssertionError("key generation must be skipped for existing keys")

    monkeypatch.setattr(sw, "generate_flash_encryption_key", must_not_run)
    monkeypatch.setattr(sw, "FlashProcess", _fake_process([], 0))
    worker, ev = _make(enable_flash_encryption=True, key_source="existing", flash_encryption_key_path="/k.bin")
    worker._run_impl()
    assert ev["done"][0][0] is True
    assert STATUS_GENERATING_KEY not in ev["status"]


def test_flash_key_generation_failure_stops(qapp, monkeypatch):
    monkeypatch.setattr(sw, "generate_flash_encryption_key", _fail())
    worker, ev = _make(enable_flash_encryption=True, key_source="generate", flash_encryption_key_path="/k")
    worker._run_impl()
    assert ev["done"][0][0] is False and "Key generation failed: it broke" in ev["done"][0][1]
    assert ev["status"][-1] == STATUS_FAILED
    assert "bad output" in ev["log"]


def test_signing_key_generation_failure_stops(qapp, monkeypatch):
    monkeypatch.setattr(sw, "generate_signing_key", _fail())
    worker, ev = _make(enable_secure_boot=True, key_source="generate", secure_boot_key_path="/s")
    worker._run_impl()
    assert "Signing key generation failed" in ev["done"][0][1]


def test_cancel_before_burning(qapp, monkeypatch):
    monkeypatch.setattr(sw, "FlashProcess", _fake_process([], 0))
    worker, ev = _make(enable_flash_encryption=True, key_source="existing", flash_encryption_key_path="/k")
    worker._cancel_requested = True
    worker._run_impl()
    assert ev["done"] == [(False, "Cancelled before burning any eFuses.")]


def test_cancel_after_flash_encryption_burn(qapp, monkeypatch):
    fake = _fake_process([], 0)
    monkeypatch.setattr(sw, "FlashProcess", fake)
    worker, ev = _make(
        enable_flash_encryption=True, enable_secure_boot=True, key_source="existing",
        flash_encryption_key_path="/k", secure_boot_key_path="/s",
    )

    original = worker._run_subprocess

    def run_then_cancel(device_id, command):
        result = original(device_id, command)
        worker._cancel_requested = True
        return result

    # Cancel only becomes visible after the first burn, i.e. past the
    # pre-burn cancel check.
    worker._run_subprocess = run_then_cancel
    worker._run_impl()
    assert ev["done"] == [(False, "Cancelled after flash encryption key burn.")]
    assert len(fake.instances) == 1


def test_flash_encryption_burn_failure(qapp, monkeypatch):
    monkeypatch.setattr(sw, "FlashProcess", _fake_process(["err"], 1))
    worker, ev = _make(enable_flash_encryption=True, key_source="existing", flash_encryption_key_path="/k")
    worker._run_impl()
    assert "Burning the flash encryption key failed" in ev["done"][0][1]


def test_secure_boot_burn_failure(qapp, monkeypatch):
    monkeypatch.setattr(sw, "FlashProcess", _fake_process(["err"], 1))
    worker, ev = _make(enable_secure_boot=True, key_source="existing", secure_boot_key_path="/s")
    worker._run_impl()
    assert "Burning the secure boot key digest failed" in ev["done"][0][1]


def test_missing_executable_reported(qapp, monkeypatch):
    monkeypatch.setattr(sw, "FlashProcess", _fake_process([], start_error=FileNotFoundError("gone")))
    worker, ev = _make(enable_flash_encryption=True, key_source="existing", flash_encryption_key_path="/k")
    worker._run_impl()
    assert "could not be launched" in ev["done"][0][1]
    assert any("ERROR: gone" in l for l in ev["log"])


def test_unexpected_exception_reported(qapp, monkeypatch):
    monkeypatch.setattr(sw, "FlashProcess", _fake_process([], start_error=RuntimeError("kapow")))
    worker, ev = _make(enable_flash_encryption=True, key_source="existing", flash_encryption_key_path="/k")
    worker._run_impl()
    assert ev["done"][0] == (False, "Unexpected error: kapow")


def test_subprocess_cancel_and_stall_paths(qapp, monkeypatch):
    # cancel mid-stream
    fake = _fake_process(["a", "b"], 0)
    monkeypatch.setattr(sw, "FlashProcess", fake)
    worker, ev = _make()
    worker._cancel_requested = True
    assert worker._run_subprocess("id", ["cmd"]) is False
    assert fake.instances[0].terminated

    # stall (None sentinel)
    fake = _fake_process(["a", None], 0)
    monkeypatch.setattr(sw, "FlashProcess", fake)
    worker, ev = _make()
    assert worker._run_subprocess("id", ["cmd"]) is False
    assert any("No response" in l for l in ev["log"])


def test_request_cancel(qapp):
    worker, _ = _make()
    worker.request_cancel()
    assert worker._cancel_requested

    class Proc:
        terminated = False

        def terminate(self):
            self.terminated = True

    worker._process = Proc()
    worker.request_cancel()
    assert worker._process.terminated


@pytest.mark.parametrize("stored,fragment", [(True, "Also stored"), (False, "Could not store")])
def test_keychain_opt_in(qapp, monkeypatch, stored, fragment):
    monkeypatch.setattr(sw.key_vault, "store_key_file", lambda path: stored)
    worker, ev = _make(store_keys_in_os_keychain=True)
    worker._maybe_vault_key("id", worker.device.security, "/some/key")
    assert any(fragment in l for l in ev["log"])


def test_keychain_skipped_when_not_opted_in_or_no_path(qapp, monkeypatch):
    def must_not_run(path):
        raise AssertionError("keychain must not be touched")

    monkeypatch.setattr(sw.key_vault, "store_key_file", must_not_run)
    worker, ev = _make(store_keys_in_os_keychain=False)
    worker._maybe_vault_key("id", worker.device.security, "/key")
    worker.device.security.store_keys_in_os_keychain = True
    worker._maybe_vault_key("id", worker.device.security, "")
    assert ev["log"] == []


def test_generated_key_is_vaulted_when_opted_in(qapp, monkeypatch):
    monkeypatch.setattr(sw, "generate_flash_encryption_key", _ok())
    monkeypatch.setattr(sw, "generate_signing_key", _ok())
    monkeypatch.setattr(sw.key_vault, "store_key_file", lambda path: True)
    monkeypatch.setattr(sw, "FlashProcess", _fake_process([], 0))
    worker, ev = _make(
        enable_flash_encryption=True, enable_secure_boot=True, key_source="generate",
        flash_encryption_key_path="/k", secure_boot_key_path="/s", store_keys_in_os_keychain=True,
    )
    worker._run_impl()
    assert sum("Also stored" in l for l in ev["log"]) == 2


def test_run_delegates_to_run_impl(qapp, monkeypatch):
    monkeypatch.setattr(sw, "FlashProcess", _fake_process([], 0))
    worker, ev = _make(enable_flash_encryption=True, key_source="existing", flash_encryption_key_path="/k")
    worker.run()
    assert ev["done"][0][0] is True


def _revision_process(revision_line, return_code=0):
    lines = [revision_line] if revision_line else []
    return _fake_process(lines, return_code)


def _make_v2():
    return _make(
        chip="esp32", enable_flash_encryption=True, enable_secure_boot=True,
        secure_boot_version="2", key_source="existing",
    )


def test_esp32_v2_supported_revision_burns_after_check(qapp, monkeypatch):
    fake = _revision_process("Chip type:          ESP32-D0WD-V3 (revision v3.0)")
    monkeypatch.setattr(sw, "FlashProcess", fake)
    worker, events = _make_v2()
    worker._run_impl()
    assert events["done"][0][0] is True
    assert [p.command[-1] for p in fake.instances][0] == "chip-id"
    assert len(fake.instances) == 3


@pytest.mark.parametrize(
    "line, return_code, fragment",
    [
        ("Chip type:          ESP32-D0WDQ6 (revision v1.0)", 0, "this chip is v1.0"),
        ("", 0, "Could not read the chip revision"),
        ("Chip type:          ESP32-D0WD-V3 (revision v3.1)", 1, "Could not read the chip revision"),
    ],
)
def test_esp32_v2_refused_before_any_burn(qapp, monkeypatch, line, return_code, fragment):
    fake = _revision_process(line, return_code)
    monkeypatch.setattr(sw, "FlashProcess", fake)
    worker, events = _make_v2()
    worker._run_impl()
    ok, message = events["done"][0]
    assert ok is False and fragment in message
    assert len(fake.instances) == 1


def test_esp32_v2_cancel_during_revision_check(qapp, monkeypatch):
    fake = _revision_process("Connecting...")
    monkeypatch.setattr(sw, "FlashProcess", fake)
    worker, events = _make_v2()
    worker._cancel_requested = True
    worker._run_impl()
    assert "Cancelled" in events["done"][0][1]
    assert len(fake.instances) == 1
