"""
update_checker.py
==================
Checks GitHub Releases for a newer version of this application and picks
the release asset for the running OS and build kind. Downloading and
installing that asset is app/utilities/self_update.py's job.

"Build kind" means portable vs. installer. release.yml uploads BOTH a raw
portable PyInstaller build and a proper OS installer for every platform.
Handing an installed user the portable exe (no Start Menu entry, no file
association, no clean uninstall) or handing a portable user the installer
(admin prompt, registry writes) is the wrong asset either way, so
`check_for_update()` picks the pattern order using `is_portable_build()`:
installed users get installer-first matching, portable users get
portable-first matching. The exception is a packaged AppImage or macOS
.app, which get installer-first matching (.AppImage / .dmg) although they
have no install marker. Either list still falls through to the other
kind as a last resort, so a release that only shipped one kind of asset
still resolves to *something* instead of nothing.

Network access always fails soft: any error (offline, rate-limited,
malformed response) returns None rather than raising, or raises
UpdateCheckError if the caller passes `raise_errors`, which the manual
"Check for Updates" does so it can report the failure.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.logging_setup.logger import get_logger
from app.utilities.constants import APP_VERSION, GITHUB_REPO, INSTALL_MARKER_FILENAME

logger = get_logger(__name__)

_RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
_RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
_REQUEST_TIMEOUT_SECONDS = 6

# Asset-name patterns per platform, split by build kind. Order within each
# tuple matters (first match wins); the two tuples are concatenated in the
# preferred order for the running build kind by _pick_asset() below.
_INSTALLER_ASSET_PATTERNS = {
    "win32": (r"setup.*\.exe$",),
    "darwin": (r"\.dmg$", r"\.pkg$"),
    "linux": (r"\.appimage$", r"\.deb$"),
}
_PORTABLE_ASSET_PATTERNS = {
    "win32": (r"windows.*\.exe$", r"win64", r"win", r"\.exe$"),
    "darwin": (r"macos", r"mac"),
    "linux": (r"linux(?!.*appimage)", r"\.tar\.gz$"),
}


def is_portable_build() -> bool:
    """
    True if this running build should be treated as "portable" (a bare
    single-file executable / AppImage / .app with no OS install step),
    False if it should be treated as "installed" (put there by an OS
    installer such as Windows' Setup.exe).

    - Running from source (not frozen by PyInstaller) is always
      "portable" -- there is no install step to speak of.
    - A frozen build is "installed" only if INSTALL_MARKER_FILENAME sits
      next to the executable. Windows' installer.iss drops that marker at
      install time; nothing does on macOS/Linux today (the .dmg/.AppImage
      builds are drag-and-run, not a true install step), so those always
      resolve to "portable" unless a future installer starts dropping the
      same marker file.
    """
    if not getattr(sys, "frozen", False):
        return True
    exe_dir = Path(sys.executable).resolve().parent
    return not (exe_dir / INSTALL_MARKER_FILENAME).is_file()


@dataclass
class UpdateInfo:
    version: str
    page_url: str
    asset_url: str | None
    asset_name: str | None
    notes: str = ""
    asset_size: int = 0
    asset_digest: str = ""  # "sha256:<hex>" as published by GitHub

    @property
    def target_url(self) -> str:
        """Best URL to send the user to: the matching asset if one was
        found, otherwise the release page itself."""
        return self.asset_url or self.page_url


def _parse_version(version: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """
    Parse a version string into a sortable key that correctly orders
    pre-release tags *below* their corresponding plain release, e.g.
    "1.2.3-rc1" < "1.2.3".

    Naively extracting every digit group via regex would parse
    "v1.2.3-rc1" as (1, 2, 3, 1) -- which sorts as
    *newer* than the plain "1.2.3" release (1, 2, 3), the opposite of
    correct semver-ish ordering. This splits the numeric release core
    from any "-suffix" first, so a pre-release suffix only ever makes a
    version compare as *lower* than the same numeric core with no
    suffix, never higher.

    Returns (release_tuple, prerelease_tuple):
      - release_tuple is the dotted numeric core (e.g. (1, 2, 3)).
      - prerelease_tuple is empty for a plain release (which is *newer*
        than any pre-release of the same core, matching semver's rule),
        or the pre-release suffix's own digit groups for a tagged build
        (e.g. "-rc1" -> (1,), "-beta2" -> (2,)) so "rc1" < "rc2" also
        sorts correctly among pre-releases of the same core version.
    """
    cleaned = version.strip().lstrip("vV")
    # Split off the first "-" or "+" delimited suffix (pre-release /
    # build metadata), matching common tag shapes like "1.2.3-rc1",
    # "1.2.3-beta.2", "1.2.3+build5".
    core, sep, suffix = re.match(r"^([^\-+]*)([\-+]?)(.*)$", cleaned).groups()

    release_parts = re.findall(r"\d+", core)
    release_tuple = tuple(int(p) for p in release_parts) or (0,)

    if not sep:
        # No suffix at all -- a plain release, ranks above any
        # pre-release of the same numeric core.
        return (release_tuple, ())

    prerelease_parts = re.findall(r"\d+", suffix)
    prerelease_tuple = tuple(int(p) for p in prerelease_parts) or (0,)
    return (release_tuple, prerelease_tuple)


def _version_sort_key(version: str) -> tuple:
    """Turn _parse_version's (release, prerelease) pair into a single key
    where a plain release always outranks a pre-release of the same
    release_tuple, and an absent prerelease_tuple (plain release) sorts
    after any non-empty one."""
    release_tuple, prerelease_tuple = _parse_version(version)
    is_plain_release = not prerelease_tuple
    # (release, "is this a plain release?", prerelease numbers) -- False <
    # True, so a plain release (is_plain_release=True) always outranks a
    # pre-release (False) sharing the same release_tuple.
    return (release_tuple, is_plain_release, prerelease_tuple)


def is_newer(remote_version: str, local_version: str = APP_VERSION) -> bool:
    """True if `remote_version` (e.g. 'v1.3.0', '1.3.0', or a pre-release
    tag like '1.3.0-rc1') is strictly newer than `local_version`,
    correctly ranking pre-release tags below their plain release."""
    return _version_sort_key(remote_version) > _version_sort_key(local_version)


def _pick_asset(assets: list[dict], prefer_portable: bool) -> tuple[str | None, str | None]:
    """
    Return (download_url, filename) for the asset that best matches both
    the OS this build is running on and its build kind (portable vs.
    installer), or (None, None) if nothing matched.

    `prefer_portable` controls which kind's patterns are tried first; the
    other kind's patterns are still appended afterwards as a fallback, so
    a release that only shipped one kind of asset still resolves.
    """
    installer_patterns = _INSTALLER_ASSET_PATTERNS.get(sys.platform, ())
    portable_patterns = _PORTABLE_ASSET_PATTERNS.get(sys.platform, ())
    patterns = (portable_patterns + installer_patterns) if prefer_portable else (installer_patterns + portable_patterns)
    for pattern in patterns:
        for asset in assets:
            name = asset.get("name", "")
            if re.search(pattern, name, re.IGNORECASE):
                return asset.get("browser_download_url"), name
    return None, None


class UpdateCheckError(Exception):
    """The release information could not be fetched or read."""


def check_for_update(raise_errors: bool = False) -> UpdateInfo | None:
    """
    Query GitHub's "latest release" endpoint. Returns None if the request
    fails, the response is malformed, or the app is already up to date. With
    `raise_errors`, a failed or malformed request raises UpdateCheckError
    instead, so the caller can tell "couldn't check" from "up to date".
    Otherwise returns an UpdateInfo describing the newer version and the
    release asset most likely matching the platform running this build.
    """
    request = Request(
        _RELEASES_API_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "ESP32MultiFlashManager"},
    )
    try:
        with urlopen(request, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.load(response)
    except (URLError, HTTPError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        logger.warning("Update check failed: %s", exc)
        if raise_errors:
            raise UpdateCheckError(str(exc)) from exc
        return None

    raw_tag = str(payload.get("tag_name", "")).strip()
    if not raw_tag or not is_newer(raw_tag):
        return None

    # GitHub tag names are "v"-prefixed (e.g. "v1.3.0"). Callers that display
    # this value prepend their own "v" (e.g. f"v{info.version}"), so strip
    # the prefix here rather than storing it raw -- otherwise the UI ends up
    # showing a doubled "vv1.3.0".
    remote_version = raw_tag.lstrip("vV")

    page_url = payload.get("html_url", _RELEASES_PAGE_URL)
    portable = is_portable_build()
    # An AppImage and a macOS .app carry no install marker, but must be
    # replaced by the .AppImage / .dmg rather than a bare binary or zip.
    packaged_as_installer = getattr(sys, "frozen", False) and (
        sys.platform == "darwin" or bool(os.environ.get("APPIMAGE"))
    )
    assets = payload.get("assets", []) or []
    asset_url, asset_name = _pick_asset(assets, prefer_portable=portable and not packaged_as_installer)
    asset = next((a for a in assets if asset_name and a.get("name") == asset_name), {})

    logger.info(
        "Update available: %s -> %s (build kind: %s)",
        APP_VERSION, remote_version, "portable" if portable else "installed",
    )
    return UpdateInfo(
        version=remote_version,
        page_url=page_url,
        asset_url=asset_url,
        asset_name=asset_name,
        notes=str(payload.get("body") or ""),
        asset_size=int(asset.get("size") or 0),
        asset_digest=str(asset.get("digest") or ""),
    )
