"""Tests for app/ui/live_console.py (LiveConsoleWidget)."""

from __future__ import annotations

import pytest
from PySide6.QtGui import QGuiApplication

from app.ui import live_console as lc
from app.ui.live_console import LiveConsoleWidget
from app.utilities.constants import STATUS_COLORS, STATUS_UPLOADING, STATUS_WAITING


@pytest.fixture
def console(qtbot):
    widget = LiveConsoleWidget("Bench 1")
    qtbot.addWidget(widget)
    return widget


def test_initial_state(console):
    assert "Bench 1" in console.windowTitle()
    assert console.status_label.text() == STATUS_WAITING
    assert console.progress_bar.value() == 0
    assert console.autoscroll_check.isChecked()


def test_set_status_updates_label_and_colour(console):
    console.set_status(STATUS_UPLOADING)
    assert console.status_label.text() == STATUS_UPLOADING
    assert STATUS_COLORS.get(STATUS_UPLOADING, "#8a8f98") in console.status_label.styleSheet()
    console.set_status("some-unknown-status")
    assert "#8a8f98" in console.status_label.styleSheet()


@pytest.mark.parametrize("percent,expected", [(-5, 0), (0, 0), (42, 42), (100, 100), (250, 100)])
def test_set_progress_clamps(console, percent, expected):
    console.set_progress(percent, "0x1000")
    assert console.progress_bar.value() == expected


def test_progress_format_with_and_without_address(console):
    console.set_progress(10, "0x1000")
    assert "0x1000" in console.progress_bar.format()
    console.set_progress(10, "")
    assert console.progress_bar.format() == "%p%"


def test_append_line_writes_and_counts(console):
    console.append_line("hello")
    console.append_line("world")
    assert console.text_edit.toPlainText().splitlines() == ["hello", "world"]
    assert console._line_count == 2


def test_autoscroll_off_still_appends(console):
    console.autoscroll_check.setChecked(False)
    console.append_line("quiet")
    assert "quiet" in console.text_edit.toPlainText()


def test_pause_buffers_then_resume_flushes(console):
    console.pause_button.click()
    assert console.pause_button.text() == "Resume"
    console.append_line("buffered 1")
    console.append_line("buffered 2")
    assert console.text_edit.toPlainText() == ""

    console.pause_button.click()
    assert console.pause_button.text() == "Pause"
    assert console.text_edit.toPlainText().splitlines() == ["buffered 1", "buffered 2"]
    assert console._pending_lines == []


def test_resume_with_nothing_buffered(console):
    console.pause_button.click()
    console.pause_button.click()
    assert console.text_edit.toPlainText() == ""


def test_start_new_run_resets_everything(console):
    console.append_line("old")
    console.set_status(STATUS_UPLOADING)
    console.set_progress(80, "0x2000")
    console.pause_button.click()
    console.append_line("pending")

    console.start_new_run()

    assert console.text_edit.toPlainText() == ""
    assert console._pending_lines == [] and console._paused is False
    assert console.pause_button.text() == "Pause"
    assert console.progress_bar.value() == 0 and console.progress_bar.format() == "Waiting to start..."
    assert console.status_label.text() == STATUS_WAITING


def test_clear_button(console):
    console.append_line("x")
    console.clear_button.click()
    assert console.text_edit.toPlainText() == "" and console._line_count == 0


def test_copy_all_puts_text_on_clipboard_and_clears_selection(console):
    console.append_line("copy me")
    console.copy_button.click()
    assert "copy me" in QGuiApplication.clipboard().text()
    assert not console.text_edit.textCursor().hasSelection()


class TestSearch:
    def test_empty_term_does_nothing(self, console, monkeypatch):
        shown = []
        monkeypatch.setattr(lc.QMessageBox, "information", staticmethod(lambda *a: shown.append(a)))
        console.search_box.setText("")
        console._on_search()
        assert shown == []

    def test_finds_term_and_wraps_around(self, console, monkeypatch):
        shown = []
        monkeypatch.setattr(lc.QMessageBox, "information", staticmethod(lambda *a: shown.append(a)))
        console.append_line("alpha")
        console.append_line("beta")
        console.search_box.setText("alpha")
        console._on_search()  # found from the end only via wrap-around
        console._on_search()  # and again
        assert shown == []
        assert console.text_edit.textCursor().selectedText() == "alpha"

    def test_missing_term_shows_message(self, console, monkeypatch):
        shown = []
        monkeypatch.setattr(lc.QMessageBox, "information", staticmethod(lambda *a: shown.append(a)))
        console.append_line("alpha")
        console.search_box.setText("zzz")
        console.search_box.returnPressed.emit()
        assert len(shown) == 1 and "zzz" in shown[0][2]


class TestSaveLog:
    def test_cancelled_dialog_writes_nothing(self, console, monkeypatch, tmp_path):
        monkeypatch.setattr(lc.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
        console._save_log()
        assert list(tmp_path.glob('*.log')) == []

    def test_writes_log_contents(self, console, monkeypatch, tmp_path):
        target = tmp_path / "out.log"
        monkeypatch.setattr(lc.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
        console.append_line("line A")
        console.append_line("line B")
        console.save_button.click()
        assert target.read_text(encoding="utf-8") == "line A\nline B"

    def test_default_filename_is_sanitised(self, console, monkeypatch):
        seen = {}

        def fake(parent, title, default_name, *a, **k):
            seen["name"] = default_name
            return "", ""

        monkeypatch.setattr(lc.QFileDialog, "getSaveFileName", staticmethod(fake))
        weird = LiveConsoleWidget("Dev/1:*?")
        weird._save_log()
        assert seen["name"].endswith(".log") and "/" not in seen["name"] and ":" not in seen["name"]

    def test_write_failure_shows_error(self, console, monkeypatch, tmp_path):
        monkeypatch.setattr(
            lc.QFileDialog, "getSaveFileName",
            staticmethod(lambda *a, **k: (str(tmp_path / "no-such-dir" / "x.log"), "")),
        )
        errors = []
        monkeypatch.setattr(lc.QMessageBox, "critical", staticmethod(lambda *a: errors.append(a)))
        console._save_log()
        assert len(errors) == 1 and "Could not save log" in errors[0][2]
