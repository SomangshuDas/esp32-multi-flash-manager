"""
tests/test_main_entry.py
========================
Covers app/main.py: the esptool/espsecure/espefuse re-exec fast path
(run via runpy, in-process, with the real tools replaced by recorders),
argv project detection, the global exception hook, the single-instance
lock, the focus-the-running-instance local-socket handshake and main()'s
startup branches -- all without opening a real window or starting a
real event loop.
"""

from __future__ import annotations

import io
import runpy
import sys
import types
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtGui import QFileOpenEvent

from app import main as app_main
from app.utilities.constants import PROJECT_FILE_EXTENSION


# ----------------------------------------------------------------------
# Re-exec fast path (module-level code, executed via runpy)
# ----------------------------------------------------------------------
@pytest.mark.filterwarnings("ignore:.*found in sys.modules.*:RuntimeWarning")
@pytest.mark.parametrize(
    "flag,module_name",
    [
        ("--_run-esptool", "esptool"),
        ("--_run-espsecure", "espsecure"),
        ("--_run-espefuse", "espefuse"),
    ],
)
def test_reexec_fast_path_dispatches_to_tool(monkeypatch, flag, module_name):
    calls = []
    fake = types.ModuleType(module_name)
    fake._main = lambda: calls.append(sys.argv[1:]) or 7
    monkeypatch.setitem(sys.modules, module_name, fake)
    monkeypatch.setattr(sys, "argv", ["prog", flag, "chip-id", "--port", "COM1"])

    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("app.main", run_name="reexec_under_test")

    assert exc_info.value.code == 7
    assert calls == [["chip-id", "--port", "COM1"]]


@pytest.mark.filterwarnings("ignore:.*found in sys.modules.*:RuntimeWarning")
def test_reexec_rebinds_missing_stdio(monkeypatch):
    fake = types.ModuleType("esptool")
    fake._main = lambda: 0
    monkeypatch.setitem(sys.modules, "esptool", fake)
    monkeypatch.setattr(sys, "argv", ["prog", "--_run-esptool"])
    # Never wrap the real fd 1/2 (closing them on GC would break pytest).
    monkeypatch.setattr(io, "FileIO", lambda fd, mode: io.BytesIO())
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    with pytest.raises(SystemExit):
        runpy.run_module("app.main", run_name="reexec_stdio_under_test")

    assert sys.stdout is not None and sys.stderr is not None


# ----------------------------------------------------------------------
# _project_path_from_argv
# ----------------------------------------------------------------------
def test_project_path_from_argv_variants():
    ext = PROJECT_FILE_EXTENSION
    assert app_main._project_path_from_argv(["app"]) is None
    assert app_main._project_path_from_argv(["app", "--debug"]) is None
    assert app_main._project_path_from_argv(["app", "notes.txt"]) is None
    assert app_main._project_path_from_argv(["app", "--debug", f"my.{ext}"]) == f"my.{ext}"
    assert app_main._project_path_from_argv(["app", f"UP.{ext.upper()}"]) == f"UP.{ext.upper()}"
    # argv[0] (the script) is never considered.
    assert app_main._project_path_from_argv([f"script.{ext}"]) is None


def test_load_app_icon_is_populated(qapp):
    assert not app_main._load_app_icon().isNull()


def test_load_app_icon_tolerates_missing_assets(qapp, monkeypatch, tmp_path):
    monkeypatch.setattr(app_main, "resource_path", lambda *parts: tmp_path / "missing" / parts[-1])
    assert app_main._load_app_icon().isNull()


# ----------------------------------------------------------------------
# Global exception hook
# ----------------------------------------------------------------------
def test_exception_hook_logs_and_shows_dialog(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # restored after the test
    monkeypatch.setattr(app_main.QMessageBox, "critical", staticmethod(lambda *a: shown.append(a)))
    app_main._install_exception_hook(qapp)
    try:
        raise ValueError("kaboom")
    except ValueError:
        sys.excepthook(*sys.exc_info())
    assert shown and "ValueError: kaboom" in shown[0][2]


def test_exception_hook_survives_broken_dialog(qapp, monkeypatch):
    def broken(*a):
        raise RuntimeError("no display")

    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(app_main.QMessageBox, "critical", staticmethod(broken))
    app_main._install_exception_hook(qapp)
    try:
        raise KeyError("x")
    except KeyError:
        sys.excepthook(*sys.exc_info())  # must not raise


def test_exception_hook_delegates_keyboard_interrupt(qapp, monkeypatch):
    delegated = []
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(sys, "__excepthook__", lambda *a: delegated.append(a))
    dialogs = []
    monkeypatch.setattr(app_main.QMessageBox, "critical", staticmethod(lambda *a: dialogs.append(a)))
    app_main._install_exception_hook(qapp)
    try:
        raise KeyboardInterrupt()
    except KeyboardInterrupt:
        sys.excepthook(*sys.exc_info())
    assert delegated and not dialogs


# ----------------------------------------------------------------------
# Single-instance lock
# ----------------------------------------------------------------------
def test_single_instance_lock_acquire_and_contend(qapp):
    first = app_main._acquire_single_instance_lock()
    assert first is not None
    try:
        assert app_main._acquire_single_instance_lock() is None
    finally:
        first.unlock()
    # Once released it can be taken again.
    again = app_main._acquire_single_instance_lock()
    assert again is not None
    again.unlock()


def test_single_instance_lock_removes_legacy_lock_file(qapp):
    from app.utilities.helpers import get_app_data_dir

    legacy = get_app_data_dir() / "app.lock"
    legacy.write_text("old")
    lock = app_main._acquire_single_instance_lock()
    try:
        assert not legacy.exists()
    finally:
        lock.unlock()


def test_single_instance_lock_ignores_unremovable_legacy_file(qapp, monkeypatch):
    from pathlib import Path

    real_unlink = Path.unlink

    def flaky_unlink(self, *args, **kwargs):
        if self.name == "app.lock":
            raise OSError("locked")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    lock = app_main._acquire_single_instance_lock()
    try:
        assert lock is not None
    finally:
        lock.unlock()


# ----------------------------------------------------------------------
# Focus server / client handshake
# ----------------------------------------------------------------------
class _FakeWindow:
    def __init__(self, minimized=False):
        self.minimized = minimized
        self.calls = []

    def isMinimized(self):
        return self.minimized

    def showNormal(self):
        self.calls.append("showNormal")

    def raise_(self):
        self.calls.append("raise")

    def activateWindow(self):
        self.calls.append("activate")


@pytest.mark.parametrize("minimized", [False, True])
def test_focus_handshake_raises_running_window(qapp, monkeypatch, qtbot, minimized):
    monkeypatch.setattr(app_main, "_FOCUS_SERVER_NAME", f"emfm-test-focus-{minimized}-{id(qapp)}")
    window = _FakeWindow(minimized=minimized)
    server = app_main._start_focus_server(window)
    try:
        assert app_main._try_focus_running_instance(timeout_ms=1000) is True
        qtbot.waitUntil(lambda: "activate" in window.calls, timeout=3000)
        assert ("showNormal" in window.calls) is minimized
        assert "raise" in window.calls
    finally:
        server.close()


def test_try_focus_returns_false_when_nothing_listens(qapp, monkeypatch):
    monkeypatch.setattr(app_main, "_FOCUS_SERVER_NAME", "emfm-test-nobody-home")
    assert app_main._try_focus_running_instance(timeout_ms=50) is False


# ----------------------------------------------------------------------
# ESPFlashApplication (unbound calls: only one QApplication may exist)
# ----------------------------------------------------------------------
def _self_stub(main_window=None, pending=None):
    return SimpleNamespace(_main_window=main_window, pending_open_path=pending)


def test_set_main_window_flushes_pending_path():
    opened = []
    window = SimpleNamespace(open_project_at_startup=opened.append)
    stub = _self_stub(pending="/p/a.emfm")
    app_main.ESPFlashApplication.set_main_window(stub, window)
    assert opened == ["/p/a.emfm"] and stub.pending_open_path is None and stub._main_window is window


def test_set_main_window_without_pending_path():
    opened = []
    window = SimpleNamespace(open_project_at_startup=opened.append)
    stub = _self_stub()
    app_main.ESPFlashApplication.set_main_window(stub, window)
    assert opened == []


def test_file_open_event_before_window_is_queued():
    stub = _self_stub()
    event = QFileOpenEvent("/p/b.emfm")
    assert event.type() == QEvent.Type.FileOpen
    assert app_main.ESPFlashApplication.event(stub, event) is True
    assert stub.pending_open_path == "/p/b.emfm"


def test_file_open_event_after_window_opens_immediately():
    opened = []
    stub = _self_stub(main_window=SimpleNamespace(open_project_at_startup=opened.append))
    assert app_main.ESPFlashApplication.event(stub, QFileOpenEvent("/p/c.emfm")) is True
    assert opened == ["/p/c.emfm"] and stub.pending_open_path is None


# ----------------------------------------------------------------------
# main()
# ----------------------------------------------------------------------
class _FakeApp:
    def __init__(self, argv):
        self.argv = argv
        self.names = []
        self.window = None

    def setApplicationName(self, name):  # noqa: N802
        self.names.append(name)

    def setOrganizationName(self, name):  # noqa: N802
        self.names.append(name)

    def setWindowIcon(self, icon):  # noqa: N802
        pass

    def set_main_window(self, window):
        self.window = window

    def exec(self):
        return 42


class _MainWindowStub:
    instances: list = []

    def __init__(self):
        self.opened = []
        self.started = False
        _MainWindowStub.instances.append(self)

    def show_startup(self):
        self.started = True

    def open_project_at_startup(self, path):
        self.opened.append(path)


@pytest.fixture
def patched_main(monkeypatch):
    _MainWindowStub.instances.clear()
    seen = SimpleNamespace(debug=None, warnings=[])
    monkeypatch.setattr(app_main, "configure_logging", lambda debug=False: seen.__setattr__("debug", debug) or "/logs")
    monkeypatch.setattr(app_main, "ESPFlashApplication", _FakeApp)
    monkeypatch.setattr(app_main, "_load_app_icon", lambda: None)
    monkeypatch.setattr(app_main, "_install_exception_hook", lambda app: None)
    monkeypatch.setattr(app_main, "MainWindow", _MainWindowStub)
    monkeypatch.setattr(app_main, "_start_focus_server", lambda window: "focus-server")
    monkeypatch.setattr(app_main.QMessageBox, "warning", staticmethod(lambda *a: seen.warnings.append(a)))
    return seen


def test_main_normal_start_with_project_argument(monkeypatch, patched_main):
    monkeypatch.setattr(app_main, "_acquire_single_instance_lock", lambda: "lock")
    monkeypatch.setattr(sys, "argv", ["app", "--debug", f"proj.{PROJECT_FILE_EXTENSION}"])
    assert app_main.main() == 42
    window = _MainWindowStub.instances[0]
    assert window.started and window.opened == [f"proj.{PROJECT_FILE_EXTENSION}"]
    assert patched_main.debug is True


def test_main_normal_start_without_project(monkeypatch, patched_main):
    monkeypatch.setattr(app_main, "_acquire_single_instance_lock", lambda: "lock")
    monkeypatch.setattr(sys, "argv", ["app"])
    assert app_main.main() == 42
    assert _MainWindowStub.instances[0].opened == []
    assert patched_main.debug is False


def test_main_second_instance_focuses_first(monkeypatch, patched_main):
    monkeypatch.setattr(app_main, "_acquire_single_instance_lock", lambda: None)
    monkeypatch.setattr(app_main, "_try_focus_running_instance", lambda: True)
    monkeypatch.setattr(sys, "argv", ["app"])
    assert app_main.main() == 1
    assert patched_main.warnings == [] and not _MainWindowStub.instances


def test_main_second_instance_unreachable_warns(monkeypatch, patched_main):
    monkeypatch.setattr(app_main, "_acquire_single_instance_lock", lambda: None)
    monkeypatch.setattr(app_main, "_try_focus_running_instance", lambda: False)
    monkeypatch.setattr(sys, "argv", ["app"])
    assert app_main.main() == 1
    assert len(patched_main.warnings) == 1
