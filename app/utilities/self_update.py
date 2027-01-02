"""
self_update.py
==============
Downloads a release asset, verifies it, and installs it over the running
build, so an update finishes without a trip to the browser.

What "install" means depends on how the app was packaged:

  - Windows installer build: run the new Setup.exe silently; it relaunches
    the app (see RelaunchRequested in packaging/windows/installer.iss).
  - Windows / Linux portable binary and Linux AppImage: swap the executable
    for the downloaded one, keeping the old one until the next launch.
  - macOS .app: copy the app out of the downloaded .dmg and swap bundles.

Anything else (running from source, a read-only folder, an unexpected
asset) cannot be updated in place; the caller opens the release page.

A download is installed only if it comes from this repository's release
assets and matches the size and SHA-256 digest GitHub publishes for it.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen

from app.logging_setup.logger import get_logger
from app.utilities.constants import UPDATE_DOWNLOAD_URL_PREFIX, UPDATE_TEMP_PREFIX
from app.utilities.update_checker import UpdateInfo, is_portable_build

logger = get_logger(__name__)

KIND_WINDOWS_INSTALLER = "windows_installer"
KIND_REPLACE_FILE = "replace_file"
KIND_MAC_BUNDLE = "mac_bundle"

_CHUNK_BYTES = 64 * 1024
_TIMEOUT_SECONDS = 30
_STALE_DOWNLOAD_SECONDS = 24 * 60 * 60


class UpdateError(Exception):
    """The update could not be downloaded, verified or installed."""


class UpdateCancelled(UpdateError):
    """The user cancelled the download."""


@dataclass(frozen=True)
class InstallPlan:
    kind: str
    target: Path  # the executable or .app bundle being updated


def _mac_bundle() -> Path | None:
    return next((p for p in Path(sys.executable).resolve().parents if p.suffix == ".app"), None)


def _writable(folder: Path) -> bool:
    # os.access ignores folder permissions on Windows, so try creating a file.
    probe = folder / f".update-probe-{os.getpid()}"
    try:
        os.close(os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        probe.unlink()
    except OSError:
        return False
    return True


def plan_install(info: UpdateInfo) -> InstallPlan | None:
    """How `info`'s asset would replace the running build, or None if it
    can't be installed in place."""
    if not getattr(sys, "frozen", False):
        return None
    if not (info.asset_url and info.asset_name and info.asset_size and info.asset_digest):
        return None
    name = info.asset_name.lower()
    executable = Path(sys.executable).resolve()

    if sys.platform == "win32":
        is_setup = "setup" in name and name.endswith(".exe")
        if not is_portable_build():
            return InstallPlan(KIND_WINDOWS_INSTALLER, executable) if is_setup else None
        if name.endswith(".exe") and not is_setup and _writable(executable.parent):
            return InstallPlan(KIND_REPLACE_FILE, executable)
        return None

    if sys.platform == "darwin":
        bundle = _mac_bundle()
        # A quarantined app runs from a read-only "AppTranslocation" copy.
        if bundle is None or "AppTranslocation" in str(bundle) or not _writable(bundle.parent):
            return None
        return InstallPlan(KIND_MAC_BUNDLE, bundle) if name.endswith(".dmg") else None

    appimage = os.environ.get("APPIMAGE")
    if appimage:
        target = Path(appimage).resolve()
        matches = name.endswith(".appimage")
    else:
        target = executable
        matches = not name.endswith((".appimage", ".deb", ".tar.gz"))
    return InstallPlan(KIND_REPLACE_FILE, target) if matches and _writable(target.parent) else None


def download_update(
    info: UpdateInfo,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> Path:
    """
    Download `info`'s asset into a fresh temporary folder and verify it.
    `progress(received, total)` is called as data arrives. Raises
    UpdateError (or UpdateCancelled); nothing is left behind on failure.
    """
    url = info.asset_url or ""
    algorithm, _, expected = info.asset_digest.partition(":")
    if not url.startswith(UPDATE_DOWNLOAD_URL_PREFIX):
        raise UpdateError("The download is not one of this project's release files.")
    if algorithm != "sha256" or not expected:
        raise UpdateError("The release has no SHA-256 checksum to verify the download against.")

    try:
        folder = Path(tempfile.mkdtemp(prefix=UPDATE_TEMP_PREFIX))
    except OSError as exc:
        raise UpdateError(f"Download failed: {exc}") from exc
    destination = folder / Path(info.asset_name or "update").name
    digest = hashlib.sha256()
    received = 0
    try:
        request = Request(url, headers={"User-Agent": "ESP32MultiFlashManager"})
        with urlopen(request, timeout=_TIMEOUT_SECONDS) as response, destination.open("wb") as output:
            while chunk := response.read(_CHUNK_BYTES):
                if cancelled and cancelled():
                    raise UpdateCancelled("Download cancelled.")
                output.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                if progress:
                    progress(received, info.asset_size)
        if received != info.asset_size:
            raise UpdateError(f"The download is incomplete ({received} of {info.asset_size} bytes).")
        if digest.hexdigest() != expected.lower():
            raise UpdateError("The downloaded file does not match its published checksum.")
    except UpdateError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except (OSError, HTTPException, ValueError) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError(f"Download failed: {exc}") from exc
    logger.info("Downloaded and verified update %s", destination)
    return destination


def _sibling(target: Path, suffix: str) -> Path:
    return target.with_name(target.name + suffix)


def _remove(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not remove %s: %s", path, exc)


def _swap(staged: Path, target: Path) -> None:
    """Move `staged` to `target`, keeping the previous one as `<name>.old`.
    A running Windows .exe can be renamed, just not overwritten."""
    old = _sibling(target, ".old")
    _remove(old)
    os.replace(target, old)
    try:
        os.replace(staged, target)
    except OSError:
        os.replace(old, target)
        raise


def _clean_environment() -> dict[str, str]:
    """The environment for a process that outlives this PyInstaller build."""
    env = dict(os.environ)
    # Without this a relaunched one-file build reuses our unpacked folder.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    if sys.platform.startswith("linux"):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is not None:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def _spawn(command: list[str]) -> None:
    subprocess.Popen(command, env=_clean_environment(), close_fds=True, start_new_session=True)


def _windows_installer_command(installer: Path, executable: Path) -> list[str]:
    program_files = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
    all_users = any(
        root and str(executable).lower().startswith(root.lower() + os.sep) for root in program_files
    )
    return [
        str(installer), "/SP-", "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        "/CLOSEAPPLICATIONS", "/RELAUNCH=1", "/ALLUSERS" if all_users else "/CURRENTUSER",
    ]


def _extract_mac_app(dmg: Path, destination: Path) -> None:
    mount = dmg.parent / "mount"
    subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mount), str(dmg)],
        check=True, capture_output=True,
    )
    try:
        apps = sorted(mount.glob("*.app"))
        if not apps:
            raise UpdateError("The disk image does not contain an application.")
        subprocess.run(["ditto", str(apps[0]), str(destination)], check=True, capture_output=True)
    finally:
        subprocess.run(["hdiutil", "detach", str(mount)], check=False, capture_output=True)


def install_update(plan: InstallPlan, downloaded: Path) -> Callable[[], None]:
    """
    Install `downloaded` according to `plan` and return a function that
    starts the new version. Call that function just before quitting. If
    this raises UpdateError, the running installation is unchanged.
    """
    try:
        if plan.kind == KIND_WINDOWS_INSTALLER:
            command = _windows_installer_command(downloaded, plan.target)
        elif plan.kind == KIND_MAC_BUNDLE:
            staged = _sibling(plan.target, ".new")
            _remove(staged)
            _extract_mac_app(downloaded, staged)
            _swap(staged, plan.target)
            command = ["open", "-n", str(plan.target)]
        else:
            staged = _sibling(plan.target, ".new")
            shutil.move(str(downloaded), str(staged))
            staged.chmod(0o755)
            _swap(staged, plan.target)
            command = [str(plan.target)]
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(f"Could not install the update: {exc}") from exc

    def launch() -> None:
        try:
            _spawn(command)
        except OSError as exc:
            raise UpdateError(f"Could not start {command[0]}: {exc}") from exc

    return launch


def cleanup_after_update() -> None:
    """Remove what an earlier update left behind. Never raises."""
    if not getattr(sys, "frozen", False):
        return
    if sys.platform == "darwin":
        target = _mac_bundle()
    else:
        target = Path(os.environ.get("APPIMAGE") or sys.executable).resolve()
    if target is not None:
        for suffix in (".old", ".new"):
            leftover = _sibling(target, suffix)
            if leftover.exists():
                _remove(leftover)
    for folder in Path(tempfile.gettempdir()).glob(f"{UPDATE_TEMP_PREFIX}*"):
        try:
            if time.time() - folder.stat().st_mtime > _STALE_DOWNLOAD_SECONDS:
                _remove(folder)
        except OSError:
            pass
