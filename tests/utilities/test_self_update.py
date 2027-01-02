"""Tests for app/utilities/self_update.py (download checks and file swap)."""

from __future__ import annotations

import hashlib
import io

import pytest

from app.utilities import self_update as su
from app.utilities.constants import UPDATE_DOWNLOAD_URL_PREFIX
from app.utilities.update_checker import UpdateInfo

PAYLOAD = b"new build"


def _info(**changes):
    values = dict(
        version="99.0.0",
        page_url="https://example.test",
        asset_url=UPDATE_DOWNLOAD_URL_PREFIX + "v99.0.0/app.bin",
        asset_name="app.bin",
        asset_size=len(PAYLOAD),
        asset_digest="sha256:" + hashlib.sha256(PAYLOAD).hexdigest(),
    )
    values.update(changes)
    return UpdateInfo(**values)


def test_download_verifies_size_and_checksum(monkeypatch):
    monkeypatch.setattr(su, "urlopen", lambda *a, **k: io.BytesIO(PAYLOAD))
    assert su.download_update(_info()).read_bytes() == PAYLOAD
    for bad in (_info(asset_digest="sha256:00"), _info(asset_size=1), _info(asset_digest=""),
                _info(asset_url="https://example.test/app.bin")):
        with pytest.raises(su.UpdateError):
            su.download_update(bad)


def test_source_checkout_is_never_updated_in_place():
    assert su.plan_install(_info()) is None


def test_replace_file_swaps_the_executable(tmp_path):
    target = tmp_path / "app"
    target.write_bytes(b"old build")
    downloaded = tmp_path / "download"
    downloaded.write_bytes(PAYLOAD)
    su.install_update(su.InstallPlan(su.KIND_REPLACE_FILE, target), downloaded)
    assert target.read_bytes() == PAYLOAD
    assert (tmp_path / "app.old").read_bytes() == b"old build"
