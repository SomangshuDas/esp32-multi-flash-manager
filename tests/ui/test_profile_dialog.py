"""Tests for app/ui/profile_dialog.py."""

from __future__ import annotations

import json

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from app.firmware_manager.profiles import FirmwareProfile, list_profiles, save_profile
from app.models.device_model import DeviceConfig
from app.ui import profile_dialog as pd
from app.ui.profile_dialog import ProfileDialog


@pytest.fixture
def boxes(monkeypatch):
    seen = {"info": [], "critical": [], "question": [], "answer": QMessageBox.StandardButton.Yes}
    monkeypatch.setattr(pd.QMessageBox, "information", staticmethod(lambda *a: seen["info"].append(a)))
    monkeypatch.setattr(pd.QMessageBox, "critical", staticmethod(lambda *a: seen["critical"].append(a)))

    def question(*a):
        seen["question"].append(a)
        return seen["answer"]

    monkeypatch.setattr(pd.QMessageBox, "question", staticmethod(question))
    return seen


@pytest.fixture
def dialog(qtbot, boxes):
    save_profile(FirmwareProfile(name="Alpha", chip_type="esp32"))
    dlg = ProfileDialog(DeviceConfig(name="Dev", com_port="COM1", chip_type="esp32s3"))
    qtbot.addWidget(dlg)
    return dlg


def test_lists_saved_profiles(dialog):
    assert dialog.list_widget.count() == 1
    assert "Alpha" in dialog.list_widget.item(0).text()


def test_save_as_profile(dialog, monkeypatch):
    monkeypatch.setattr(pd.QInputDialog, "getText", staticmethod(lambda *a: ("  Beta  ", True)))
    dialog.save_as_button.click()
    assert {p.name for p in list_profiles()} == {"Alpha", "Beta"}
    assert dialog.list_widget.count() == 2


@pytest.mark.parametrize("result", [("x", False), ("   ", True)])
def test_save_as_cancelled_or_blank(dialog, monkeypatch, result):
    monkeypatch.setattr(pd.QInputDialog, "getText", staticmethod(lambda *a: result))
    dialog._save_as_profile()
    assert dialog.list_widget.count() == 1


def test_delete_requires_selection_and_confirmation(dialog, boxes):
    dialog.list_widget.setCurrentItem(None)
    dialog._delete_selected()
    assert boxes["question"] == []

    dialog.list_widget.setCurrentRow(0)
    boxes["answer"] = QMessageBox.StandardButton.No
    dialog._delete_selected()
    assert len(list_profiles()) == 1

    boxes["answer"] = QMessageBox.StandardButton.Yes
    dialog.delete_button.click()
    assert list_profiles() == [] and dialog.list_widget.count() == 0


def test_export_without_selection(dialog, boxes):
    dialog.list_widget.setCurrentItem(None)
    dialog._export_selected()
    assert "Select a profile first" in boxes["info"][0][2]


def test_export_writes_file(dialog, boxes, monkeypatch, tmp_path):
    target = tmp_path / "alpha.json"
    monkeypatch.setattr(pd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
    dialog.list_widget.setCurrentRow(0)
    dialog.export_button.click()
    assert json.loads(target.read_text())["name"] == "Alpha"
    assert "exported to" in boxes["info"][-1][2]


def test_export_cancel_and_failure(dialog, boxes, monkeypatch, tmp_path):
    dialog.list_widget.setCurrentRow(0)
    monkeypatch.setattr(pd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    dialog._export_selected()
    assert boxes["info"] == [] and boxes["critical"] == []

    monkeypatch.setattr(pd.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(tmp_path / "x.json"), "")))

    def boom(profile, path):
        raise OSError("read-only")

    monkeypatch.setattr(pd, "export_profile_to_file", boom)
    dialog._export_selected()
    assert "Could not export" in boxes["critical"][0][2]


def _import_from(monkeypatch, path):
    monkeypatch.setattr(pd.QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(path), "")))


def test_import_cancelled(dialog, monkeypatch, boxes):
    _import_from(monkeypatch, "")
    dialog._import_profile()
    assert boxes["info"] == [] and dialog.list_widget.count() == 1


def test_import_new_profile(dialog, monkeypatch, boxes, tmp_path):
    path = tmp_path / "new.json"
    path.write_text(json.dumps(FirmwareProfile(name="Gamma").to_dict()))
    _import_from(monkeypatch, path)
    dialog.import_button.click()
    assert dialog.list_widget.count() == 2 and "imported" in boxes["info"][-1][2]


def test_import_existing_name_asks_before_overwriting(dialog, monkeypatch, boxes, tmp_path):
    path = tmp_path / "dup.json"
    path.write_text(json.dumps(FirmwareProfile(name="Alpha", chip_type="esp8266").to_dict()))
    _import_from(monkeypatch, path)

    boxes["answer"] = QMessageBox.StandardButton.No
    dialog._import_profile()
    assert list_profiles()[0].chip_type == "esp32"

    boxes["answer"] = QMessageBox.StandardButton.Yes
    dialog._import_profile()
    assert list_profiles()[0].chip_type == "esp8266"


@pytest.mark.parametrize("content", ["{ not json", "[1]"])
def test_import_bad_files_show_error(dialog, monkeypatch, boxes, tmp_path, content):
    path = tmp_path / "bad.json"
    path.write_text(content)
    _import_from(monkeypatch, path)
    dialog._import_profile()
    assert boxes["critical"] and dialog.list_widget.count() == 1


def test_import_missing_file_shows_error(dialog, monkeypatch, boxes, tmp_path):
    _import_from(monkeypatch, tmp_path / "missing.json")
    dialog._import_profile()
    assert "Could not import" in boxes["critical"][0][2]


def test_apply_requires_selection(dialog, boxes):
    dialog.list_widget.setCurrentItem(None)
    dialog._on_accept()
    assert dialog.chosen_profile is None and boxes["info"]


def test_apply_returns_chosen_profile(dialog):
    dialog.list_widget.setCurrentRow(0)
    dialog._on_accept()
    assert dialog.chosen_profile.name == "Alpha"
    assert dialog.result() == QDialog.DialogCode.Accepted
