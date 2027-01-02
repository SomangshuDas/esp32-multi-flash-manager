"""
Tests for the in-app update flow: the Software Update dialog, MainWindow's
startup check and install-and-restart steps, the startup setting and the
Delete-key shortcut.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QTableWidget

from app.ui import main_window as mw
from app.ui import update_dialog as ud
from app.ui import widgets
from app.ui.settings_dialog import SettingsDialog
from app.utilities.constants import SETTINGS_KEY_AUTO_UPDATE_CHECK, SETTINGS_KEY_SKIPPED_UPDATE_VERSION
from app.utilities.self_update import KIND_REPLACE_FILE, InstallPlan, UpdateCancelled, UpdateError
from app.utilities.update_checker import UpdateInfo


def _info():
    return UpdateInfo(
        version="99.0.0", page_url="https://example.test", asset_url=None, asset_name=None,
        asset_size=100, notes="Notes",
    )


@pytest.fixture
def plan(tmp_path):
    return InstallPlan(KIND_REPLACE_FILE, tmp_path / "app")


def _dialog(qtbot, plan):
    dialog = ud.UpdateDialog(_info(), plan)
    qtbot.addWidget(dialog)
    return dialog


# ----------------------------------------------------------------------
# Software Update dialog
# ----------------------------------------------------------------------
def test_dialog_without_a_plan_offers_the_download_page(qtbot):
    dialog = _dialog(qtbot, None)
    assert dialog.update_button.isHidden() and not dialog.page_button.isHidden()
    dialog.page_button.click()
    assert dialog.choice == ud.RESULT_OPEN_PAGE


def test_dialog_skip_and_later(qtbot, plan):
    skipped = _dialog(qtbot, plan)
    skipped.skip_button.click()
    assert skipped.choice == ud.RESULT_SKIP
    later = _dialog(qtbot, plan)
    later.later_button.click()
    assert later.choice == ud.RESULT_LATER


def test_dialog_downloads_then_asks_to_install(qtbot, plan, tmp_path, monkeypatch):
    def download(info, progress, cancelled):
        progress(50, 100)
        progress(50, 100)
        progress(100, 100)
        return tmp_path / "new"

    monkeypatch.setattr(ud, "download_update", download)
    dialog = _dialog(qtbot, plan)
    dialog.update_button.click()
    qtbot.waitUntil(lambda: dialog.choice == ud.RESULT_INSTALL, timeout=5000)
    assert dialog.downloaded == tmp_path / "new"
    assert dialog.progress_bar.value() == 100


def test_dialog_failed_download_can_be_retried(qtbot, plan, monkeypatch):
    def download(*args):
        raise UpdateError("offline")

    monkeypatch.setattr(ud, "download_update", download)
    dialog = _dialog(qtbot, plan)
    dialog.update_button.click()
    qtbot.waitUntil(lambda: dialog.update_button.text() == "Try Again", timeout=5000)
    assert dialog.status_label.text() == "offline"
    assert dialog.update_button.isEnabled() and not dialog.page_button.isHidden()


def test_dialog_ignores_a_cancelled_download(qtbot, plan, tmp_path, monkeypatch):
    def download(*args):
        raise UpdateCancelled("cancelled")

    monkeypatch.setattr(ud, "download_update", download)
    dialog = _dialog(qtbot, plan)
    dialog._download()
    dialog.reject()
    dialog._on_finished(tmp_path / "late")  # arrived after Cancel
    assert dialog.downloaded is None and dialog.choice == ud.RESULT_LATER


# ----------------------------------------------------------------------
# MainWindow
# ----------------------------------------------------------------------
@pytest.fixture
def boxes(monkeypatch):
    shown = []
    for kind in ("warning", "critical"):
        monkeypatch.setattr(mw.QMessageBox, kind, lambda *a, _kind=kind: shown.append(_kind))
    return shown


@pytest.mark.parametrize("choice", [ud.RESULT_SKIP, ud.RESULT_OPEN_PAGE, ud.RESULT_INSTALL])
def test_offer_update_acts_on_the_choice(main_window, plan, tmp_path, monkeypatch, choice):
    opened, installed = [], []

    class FakeDialog:
        def __init__(self, *args):
            self.choice = choice
            self.downloaded = tmp_path / "new"

        def exec(self):
            return 1

    monkeypatch.setattr(mw, "UpdateDialog", FakeDialog)
    monkeypatch.setattr(mw, "plan_install", lambda info: plan)
    monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    monkeypatch.setattr(main_window, "_install_update_and_restart", lambda *a: installed.append(a))
    main_window.settings.remove(SETTINGS_KEY_SKIPPED_UPDATE_VERSION)

    main_window._offer_update(_info())

    skipped = main_window.settings.value(SETTINGS_KEY_SKIPPED_UPDATE_VERSION, "")
    assert (skipped == "99.0.0") == (choice == ud.RESULT_SKIP)
    assert bool(opened) == (choice == ud.RESULT_OPEN_PAGE)
    assert bool(installed) == (choice == ud.RESULT_INSTALL)
    main_window.settings.remove(SETTINGS_KEY_SKIPPED_UPDATE_VERSION)


def test_install_is_refused_while_flashing_or_when_changes_are_kept(
    main_window, plan, tmp_path, monkeypatch, boxes
):
    installed = []
    monkeypatch.setattr(mw, "install_update", lambda *a: installed.append(a))
    monkeypatch.setattr(main_window.flash_controller, "any_busy", lambda: True)
    main_window._install_update_and_restart(plan, tmp_path / "new")
    assert boxes == ["warning"]

    monkeypatch.setattr(main_window.flash_controller, "any_busy", lambda: False)
    monkeypatch.setattr(main_window, "_confirm_discard_changes", lambda: False)
    main_window._install_update_and_restart(plan, tmp_path / "new")
    assert installed == []


def test_failed_install_keeps_the_app_open(main_window, plan, tmp_path, monkeypatch, boxes):
    def fail(*args):
        raise UpdateError("read-only")

    monkeypatch.setattr(mw, "install_update", fail)
    main_window.project_controller.dirty = False
    main_window._install_update_and_restart(plan, tmp_path / "new")
    assert boxes == ["critical"] and main_window.isVisible()
    assert not main_window._discard_confirmed


@pytest.mark.parametrize("launches", [True, False])
def test_install_releases_the_lock_and_restarts(
    main_window, plan, tmp_path, monkeypatch, boxes, launches
):
    events = []
    app = QApplication.instance()

    def launch():
        events.append("launch")
        if not launches:
            raise UpdateError("blocked")

    monkeypatch.setattr(mw, "install_update", lambda *a: launch)
    monkeypatch.setattr(app, "instance_lock", SimpleNamespace(unlock=lambda: events.append("unlock")),
                        raising=False)
    monkeypatch.setattr(app, "quit", lambda: events.append("quit"))
    monkeypatch.setattr(main_window, "close", lambda: True)
    main_window.project_controller.dirty = False

    main_window._install_update_and_restart(plan, tmp_path / "new")

    assert events == ["unlock", "launch", "quit"]
    assert boxes == ([] if launches else ["critical"])
    assert main_window._confirm_discard_changes()


def test_startup_check_only_runs_in_packaged_builds_with_the_setting_on(
    main_window, qtbot, monkeypatch
):
    found = []
    monkeypatch.setattr(mw, "cleanup_after_update", lambda: None)
    monkeypatch.setattr(mw, "check_for_update", _info)
    monkeypatch.setattr(main_window, "_on_startup_update_found", found.append)
    main_window._check_for_updates_on_startup()  # running from source

    monkeypatch.setattr(mw.sys, "frozen", True, raising=False)
    main_window.settings.setValue(SETTINGS_KEY_AUTO_UPDATE_CHECK, False)
    main_window._check_for_updates_on_startup()
    assert found == []

    main_window.settings.setValue(SETTINGS_KEY_AUTO_UPDATE_CHECK, True)
    main_window._check_for_updates_on_startup()
    qtbot.waitUntil(lambda: len(found) == 1, timeout=5000)
    main_window.settings.remove(SETTINGS_KEY_AUTO_UPDATE_CHECK)


def test_startup_result_respects_skip_and_open_dialogs(main_window, monkeypatch):
    offered = []
    monkeypatch.setattr(main_window, "_offer_update", offered.append)
    main_window.settings.setValue(SETTINGS_KEY_SKIPPED_UPDATE_VERSION, "99.0.0")
    main_window._on_startup_update_found(_info())
    main_window.settings.remove(SETTINGS_KEY_SKIPPED_UPDATE_VERSION)

    monkeypatch.setattr(QApplication, "activeModalWidget", staticmethod(lambda: main_window))
    main_window._on_startup_update_found(_info())
    assert offered == [] and "99.0.0" in main_window.statusBar().currentMessage()

    monkeypatch.setattr(QApplication, "activeModalWidget", staticmethod(lambda: None))
    main_window._on_startup_update_found(_info())
    assert len(offered) == 1


def test_failed_manual_check_is_reported(main_window, monkeypatch, boxes):
    def fail(**kwargs):
        raise mw.UpdateCheckError("offline")

    monkeypatch.setattr(mw, "check_for_update", fail)
    main_window._on_check_updates()
    assert boxes == ["warning"]


# ----------------------------------------------------------------------
# Setting and Delete key
# ----------------------------------------------------------------------
def test_startup_check_setting_is_saved(qtbot):
    dialog = SettingsDialog()
    qtbot.addWidget(dialog)
    dialog.auto_update_check.setChecked(False)
    dialog.save()
    assert dialog.settings.value(SETTINGS_KEY_AUTO_UPDATE_CHECK, True, type=bool) is False
    dialog.settings.remove(SETTINGS_KEY_AUTO_UPDATE_CHECK)


def test_macos_also_deletes_with_backspace(qtbot, monkeypatch):
    table = QTableWidget()
    qtbot.addWidget(table)
    monkeypatch.setattr(widgets.sys, "platform", "darwin")
    widgets.add_delete_shortcut(table, lambda: None)
    assert any(key.key().toString() == "Backspace" for key in table.findChildren(widgets.QShortcut))
