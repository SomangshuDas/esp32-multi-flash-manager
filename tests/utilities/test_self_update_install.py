"""
Tests for app/utilities/self_update.py: choosing how to install, the install
steps for each packaging kind, relaunching and cleanup. Every platform is
simulated, so nothing is really installed or started.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import time
from pathlib import Path

import pytest

from app.utilities import self_update as su
from app.utilities.constants import UPDATE_DOWNLOAD_URL_PREFIX, UPDATE_TEMP_PREFIX
from app.utilities.update_checker import UpdateInfo

PAYLOAD = b"new build"


def _info(name="app.bin", **changes):
    values = dict(
        version="99.0.0",
        page_url="https://example.test",
        asset_url=UPDATE_DOWNLOAD_URL_PREFIX + "v99.0.0/" + name,
        asset_name=name,
        asset_size=len(PAYLOAD),
        asset_digest="sha256:" + hashlib.sha256(PAYLOAD).hexdigest(),
    )
    values.update(changes)
    return UpdateInfo(**values)


def _frozen(monkeypatch, platform, executable, portable=False):
    monkeypatch.setattr(su.sys, "frozen", True, raising=False)
    monkeypatch.setattr(su.sys, "platform", platform)
    monkeypatch.setattr(su.sys, "executable", str(executable))
    monkeypatch.setattr(su, "is_portable_build", lambda: portable)
    monkeypatch.delenv("APPIMAGE", raising=False)


def _mac_app(tmp_path):
    executable = tmp_path / "Tool.app" / "Contents" / "MacOS" / "tool"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"old build")
    return tmp_path / "Tool.app", executable


# ----------------------------------------------------------------------
# plan_install
# ----------------------------------------------------------------------
def test_plan_needs_a_complete_asset(monkeypatch, tmp_path):
    _frozen(monkeypatch, "linux", tmp_path / "app")
    assert su.plan_install(_info(asset_digest="")) is None


@pytest.mark.parametrize(
    "portable, name, kind",
    [
        (False, "App-Setup.exe", su.KIND_WINDOWS_INSTALLER),
        (False, "App.exe", None),
        (True, "App.exe", su.KIND_REPLACE_FILE),
        (True, "App-Setup.exe", None),
    ],
)
def test_plan_on_windows(monkeypatch, tmp_path, portable, name, kind):
    _frozen(monkeypatch, "win32", tmp_path / "App.exe", portable)
    plan = su.plan_install(_info(name))
    assert (plan.kind if plan else None) == kind


def test_plan_on_macos(monkeypatch, tmp_path):
    bundle, executable = _mac_app(tmp_path)
    _frozen(monkeypatch, "darwin", executable)
    assert su.plan_install(_info("App.dmg")) == su.InstallPlan(su.KIND_MAC_BUNDLE, bundle.resolve())
    assert su.plan_install(_info("App.zip")) is None
    _frozen(monkeypatch, "darwin", tmp_path / "bare")
    assert su.plan_install(_info("App.dmg")) is None


def test_plan_on_linux(monkeypatch, tmp_path):
    _frozen(monkeypatch, "linux", tmp_path / "app")
    assert su.plan_install(_info("app-linux")).target == (tmp_path / "app").resolve()
    assert su.plan_install(_info("app.deb")) is None
    monkeypatch.setenv("APPIMAGE", str(tmp_path / "Tool.AppImage"))
    assert su.plan_install(_info("Tool.AppImage")).target.name == "Tool.AppImage"
    assert su.plan_install(_info("app-linux")) is None


def test_a_folder_that_refuses_new_files_is_not_updated_in_place(monkeypatch, tmp_path):
    # Windows' Program Files: os.access says yes, creating a file says no.
    _frozen(monkeypatch, "win32", tmp_path / "App.exe", portable=True)

    def refuse(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(su.os, "open", refuse)
    assert su.plan_install(_info("App.exe")) is None


# ----------------------------------------------------------------------
# download_update
# ----------------------------------------------------------------------
def test_download_reports_progress(monkeypatch):
    monkeypatch.setattr(su, "urlopen", lambda *a, **k: io.BytesIO(PAYLOAD))
    seen = []
    path = su.download_update(_info(), lambda done, total: seen.append((done, total)))
    assert seen == [(len(PAYLOAD), len(PAYLOAD))]
    shutil.rmtree(path.parent)


def test_download_can_be_cancelled_and_leaves_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(su.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(su, "urlopen", lambda *a, **k: io.BytesIO(PAYLOAD))
    with pytest.raises(su.UpdateCancelled):
        su.download_update(_info(), cancelled=lambda: True)
    assert list(tmp_path.glob(f"{UPDATE_TEMP_PREFIX}*")) == []


def test_download_reports_network_and_disk_errors(monkeypatch):
    def boom(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(su, "urlopen", boom)
    with pytest.raises(su.UpdateError, match="offline"):
        su.download_update(_info())
    monkeypatch.setattr(su.tempfile, "mkdtemp", boom)
    with pytest.raises(su.UpdateError, match="offline"):
        su.download_update(_info())


# ----------------------------------------------------------------------
# install_update / launch
# ----------------------------------------------------------------------
def test_windows_installer_command_matches_the_install_scope(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(su.subprocess, "Popen", lambda command, **k: started.append(command))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))
    for executable, scope in (
        (tmp_path / "Program Files" / "App" / "App.exe", "/ALLUSERS"),
        (tmp_path / "Local" / "App.exe", "/CURRENTUSER"),
    ):
        plan = su.InstallPlan(su.KIND_WINDOWS_INSTALLER, executable)
        su.install_update(plan, tmp_path / "Setup.exe")()
        assert scope in started[-1] and "/RELAUNCH=1" in started[-1]


def _fake_disk_image_tools(monkeypatch, with_app=True):
    def run(command, **kwargs):
        if command[:2] == ["hdiutil", "attach"] and with_app:
            mount = Path(command[command.index("-mountpoint") + 1])
            (mount / "Tool.app").mkdir(parents=True)
            (mount / "Tool.app" / "marker").write_bytes(PAYLOAD)
        elif command[0] == "ditto":
            shutil.copytree(command[1], command[2])

    monkeypatch.setattr(su.subprocess, "run", run)


def test_mac_bundle_is_replaced(monkeypatch, tmp_path):
    bundle, _ = _mac_app(tmp_path)
    _fake_disk_image_tools(monkeypatch)
    started = []
    monkeypatch.setattr(su.subprocess, "Popen", lambda command, **k: started.append(command))
    su.install_update(su.InstallPlan(su.KIND_MAC_BUNDLE, bundle), tmp_path / "x.dmg")()
    assert (bundle / "marker").read_bytes() == PAYLOAD
    assert started == [["open", "-n", str(bundle)]]


def test_mac_disk_image_without_an_app_is_rejected(monkeypatch, tmp_path):
    bundle, executable = _mac_app(tmp_path)
    _fake_disk_image_tools(monkeypatch, with_app=False)
    with pytest.raises(su.UpdateError, match="does not contain"):
        su.install_update(su.InstallPlan(su.KIND_MAC_BUNDLE, bundle), tmp_path / "x.dmg")
    assert executable.read_bytes() == b"old build"


def test_failed_swap_keeps_the_running_build(monkeypatch, tmp_path):
    target = tmp_path / "app"
    target.write_bytes(b"old build")
    downloaded = tmp_path / "download"
    downloaded.write_bytes(PAYLOAD)
    real_replace = os.replace

    def replace(source, destination):
        if str(source).endswith(".new"):
            raise OSError("locked")
        real_replace(source, destination)

    monkeypatch.setattr(su.os, "replace", replace)
    with pytest.raises(su.UpdateError, match="locked"):
        su.install_update(su.InstallPlan(su.KIND_REPLACE_FILE, target), downloaded)
    assert target.read_bytes() == b"old build"


def test_launch_failure_is_reported(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise OSError("denied")

    monkeypatch.setattr(su.subprocess, "Popen", boom)
    plan = su.InstallPlan(su.KIND_WINDOWS_INSTALLER, tmp_path / "App.exe")
    launch = su.install_update(plan, tmp_path / "Setup.exe")
    with pytest.raises(su.UpdateError, match="denied"):
        launch()


@pytest.mark.parametrize("original", ["/system/lib", None])
def test_relaunch_environment_drops_pyinstaller_paths(monkeypatch, original):
    monkeypatch.setattr(su.sys, "platform", "linux")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/unpacked")
    if original:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    else:
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    env = su._clean_environment()
    assert env.get("LD_LIBRARY_PATH") == original
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


# ----------------------------------------------------------------------
# cleanup_after_update
# ----------------------------------------------------------------------
def test_cleanup_removes_leftovers(monkeypatch, tmp_path):
    temp = tmp_path / "temp"
    stale = temp / f"{UPDATE_TEMP_PREFIX}stale"
    fresh = temp / f"{UPDATE_TEMP_PREFIX}fresh"
    stale.mkdir(parents=True)
    fresh.mkdir()
    two_days_ago = time.time() - 2 * 24 * 60 * 60
    os.utime(stale, (two_days_ago, two_days_ago))
    monkeypatch.setattr(su.tempfile, "tempdir", str(temp))

    _frozen(monkeypatch, "linux", tmp_path / "app")
    (tmp_path / "app.old").write_bytes(b"old")
    (tmp_path / "app.new").mkdir()
    su.cleanup_after_update()
    assert not (tmp_path / "app.old").exists() and not (tmp_path / "app.new").exists()
    assert not stale.exists() and fresh.exists()


def test_cleanup_on_macos_and_from_source(monkeypatch, tmp_path):
    su.cleanup_after_update()  # not frozen: does nothing
    bundle, executable = _mac_app(tmp_path)
    (tmp_path / "Tool.app.old").mkdir()
    monkeypatch.setattr(su.tempfile, "tempdir", str(tmp_path / "temp"))
    _frozen(monkeypatch, "darwin", executable)

    def boom(path):
        raise OSError("busy")

    monkeypatch.setattr(su.shutil, "rmtree", boom)
    su.cleanup_after_update()  # a failed removal is only logged
    assert (tmp_path / "Tool.app.old").exists() and bundle.exists()
