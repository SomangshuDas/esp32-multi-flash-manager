"""
Network-path tests for app/utilities/update_checker.py: build-kind
detection, asset selection, and check_for_update() with urlopen mocked
(no real network access).
"""

from __future__ import annotations

import io
import json
import sys
from urllib.error import HTTPError, URLError

import pytest

from app.utilities import update_checker as uc


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _payload(**overrides):
    data = {
        "tag_name": "v99.0.0",
        "html_url": "https://example.test/release",
        "assets": [],
    }
    data.update(overrides)
    return _Resp(json.dumps(data).encode())


# ----------------------------------------------------------------------
# is_portable_build
# ----------------------------------------------------------------------
def test_source_run_is_portable(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert uc.is_portable_build() is True


def test_frozen_without_marker_is_portable(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "app.exe"))
    assert uc.is_portable_build() is True


def test_frozen_with_marker_is_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "app.exe"))
    (tmp_path / uc.INSTALL_MARKER_FILENAME).write_text("x")
    assert uc.is_portable_build() is False


# ----------------------------------------------------------------------
# UpdateInfo / _parse_version edge cases
# ----------------------------------------------------------------------
def test_update_info_target_url_prefers_asset():
    assert uc.UpdateInfo("2", "page", "asset", "n").target_url == "asset"
    assert uc.UpdateInfo("2", "page", None, None).target_url == "page"


def test_parse_version_without_digits_defaults_to_zero():
    assert uc._parse_version("garbage") == ((0,), ())
    assert uc._parse_version("1.0.0-beta") == ((1, 0, 0), (0,))
    assert uc._parse_version("1.0.0+build5") == ((1, 0, 0), (5,))


# ----------------------------------------------------------------------
# _pick_asset
# ----------------------------------------------------------------------
def test_pick_asset_no_assets():
    assert uc._pick_asset([], prefer_portable=True) == (None, None)


def test_pick_asset_unmatched_names():
    assets = [{"name": "notes.txt", "browser_download_url": "u"}]
    assert uc._pick_asset(assets, prefer_portable=False) == (None, None)


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
@pytest.mark.parametrize("prefer_portable", [True, False])
def test_pick_asset_matches_each_platform(monkeypatch, platform, prefer_portable):
    monkeypatch.setattr(uc.sys, "platform", platform)
    patterns = uc._INSTALLER_ASSET_PATTERNS[platform] + uc._PORTABLE_ASSET_PATTERNS[platform]
    # Build one asset name matching the first pattern of each kind.
    import re

    def name_for(pattern):
        # Craft a filename that satisfies simple extension-style patterns.
        ext = re.sub(r"[\\$^]|\(\?i\)", "", pattern)
        return "ESP32MultiFlashManager" + ext

    assets = [{"name": name_for(p), "browser_download_url": f"url-{i}"} for i, p in enumerate(patterns)]
    url, name = uc._pick_asset(assets, prefer_portable=prefer_portable)
    assert url is not None and name is not None


def test_pick_asset_prefers_requested_kind(monkeypatch):
    monkeypatch.setattr(uc.sys, "platform", "win32")
    monkeypatch.setattr(uc, "_INSTALLER_ASSET_PATTERNS", {"win32": (r"setup\.exe$",)})
    monkeypatch.setattr(uc, "_PORTABLE_ASSET_PATTERNS", {"win32": (r"portable\.exe$",)})
    assets = [
        {"name": "App-Setup.exe", "browser_download_url": "installer"},
        {"name": "App-portable.exe", "browser_download_url": "portable"},
    ]
    assert uc._pick_asset(assets, prefer_portable=True)[0] == "portable"
    assert uc._pick_asset(assets, prefer_portable=False)[0] == "installer"
    # Falls back to the other kind when the preferred one is absent.
    assert uc._pick_asset(assets[:1], prefer_portable=True)[0] == "installer"


def test_pick_asset_unknown_platform(monkeypatch):
    monkeypatch.setattr(uc.sys, "platform", "plan9")
    assert uc._pick_asset([{"name": "x", "browser_download_url": "u"}], True) == (None, None)


# ----------------------------------------------------------------------
# check_for_update
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "error",
    [URLError("offline"), HTTPError("u", 403, "rate limited", {}, None), TimeoutError(), OSError("x")],
)
def test_network_errors_fail_soft(monkeypatch, error):
    def boom(*a, **k):
        raise error

    monkeypatch.setattr(uc, "urlopen", boom)
    assert uc.check_for_update() is None


def test_malformed_json_fails_soft(monkeypatch):
    monkeypatch.setattr(uc, "urlopen", lambda *a, **k: _Resp(b"not json"))
    assert uc.check_for_update() is None


@pytest.mark.parametrize("payload", [{}, {"tag_name": ""}, {"tag_name": "v0.0.1"}])
def test_missing_or_old_tag_means_no_update(monkeypatch, payload):
    monkeypatch.setattr(uc, "urlopen", lambda *a, **k: _Resp(json.dumps(payload).encode()))
    assert uc.check_for_update() is None


def test_newer_release_returns_info_with_stripped_v_prefix(monkeypatch):
    monkeypatch.setattr(uc, "urlopen", lambda *a, **k: _payload())
    monkeypatch.setattr(uc, "is_portable_build", lambda: True)
    info = uc.check_for_update()
    assert info is not None
    assert info.version == "99.0.0"
    assert info.page_url == "https://example.test/release"
    assert info.asset_url is None and info.target_url == "https://example.test/release"


def test_newer_release_picks_matching_asset(monkeypatch):
    monkeypatch.setattr(uc.sys, "platform", "linux")
    monkeypatch.setattr(uc, "is_portable_build", lambda: True)
    assets = [{"name": "ESP32MultiFlashManager-x86_64.AppImage", "browser_download_url": "dl"}]
    monkeypatch.setattr(uc, "urlopen", lambda *a, **k: _payload(assets=assets))
    info = uc.check_for_update()
    assert info.asset_url == "dl" and info.asset_name.endswith(".AppImage")


def test_null_assets_and_missing_html_url_are_tolerated(monkeypatch):
    monkeypatch.setattr(uc, "urlopen", lambda *a, **k: _Resp(json.dumps({"tag_name": "v99.0.0", "assets": None}).encode()))
    monkeypatch.setattr(uc, "is_portable_build", lambda: False)
    info = uc.check_for_update()
    assert info.page_url == uc._RELEASES_PAGE_URL and info.asset_url is None


def test_raise_errors_reports_a_failed_check(monkeypatch):
    def boom(*a, **k):
        raise URLError("offline")

    monkeypatch.setattr(uc, "urlopen", boom)
    with pytest.raises(uc.UpdateCheckError, match="offline"):
        uc.check_for_update(raise_errors=True)
