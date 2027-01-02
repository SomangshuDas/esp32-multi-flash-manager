#!/usr/bin/env python3
"""
scripts/generate_screenshots.py
===============================
Regenerates the README / User Manual screenshots with made-up devices, for
one platform, Windows or Linux::

    python scripts/generate_screenshots.py [output_folder]

Pictures go to docs/images/ by default. The PNGs already there, except
hero.png, are first moved to its previous/ subfolder, replacing any older copy
of the same name. The platform the new pictures show is:

1. ``DEFAULT_PLATFORM`` below, unless
2. the script is running on Windows or Linux, which takes priority over 1.

What differs per platform is the folder paths, the serial port names and the
window frame drawn around each dialog (including the Open/Save ones). The
widgets inside are Qt's own: the app opens the file dialogs captured here with
``DontUseNativeDialog``, so they are not the operating system's choosers.

No ESP32 is needed. The app uses a temporary settings folder, and no port is
opened and nothing is flashed. hero.png is artwork: it is neither generated nor
moved.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Names shown in the file windows.
USER_NAME = "Somangshu"
HOME_NAME = "ESP32 Multi Flash Manager"

# Used when the system running the script is neither Windows nor Linux.
DEFAULT_PLATFORM = "windows"  # "windows" or "linux"

# Pixels per point in the saved pictures. High, so text stays sharp when a page
# scales them down; lower it for smaller files.
IMAGE_SCALE = 2


@dataclass(frozen=True)
class Platform:
    """Everything in a screenshot that depends on the operating system."""

    home: str  # the made-up user's home folder, as that system writes it
    separator: str
    ports: tuple[str, str, str]  # one serial port per made-up station


# --------------------------------------------------------------------------
# The pictures always show these paths and ports, whatever computer runs the
# script. The third station is an ESP32-S3 on its native USB port, which
# Linux names differently from a USB-to-serial adapter.
# --------------------------------------------------------------------------
PLATFORMS = {
    "windows": Platform(
        home=f"C:\\Users\\{USER_NAME}",
        separator="\\",
        ports=("COM3", "COM4", "COM5"),
    ),
    "linux": Platform(
        home=f"/home/{USER_NAME}",
        separator="/",
        ports=("/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyACM0"),
    ),
}

def _detect_platform() -> str:
    """The running system if it is a known platform, else DEFAULT_PLATFORM."""
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return DEFAULT_PLATFORM


PLATFORM_KEY = _detect_platform()
PLATFORM = PLATFORMS[PLATFORM_KEY]
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "docs" / "images").resolve()
SHOWN_ROOT = PLATFORM.separator.join((PLATFORM.home, HOME_NAME))

# Keep the real user's settings out of the pictures. Must run before app imports.
_settings = Path(tempfile.mkdtemp())
for _var in ("APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
    os.environ[_var] = str(_settings)

# A throwaway copy of examples/ under those names. It is removed on exit, and an
# existing folder of the same name is never touched.
_user_dir = Path("/home") / USER_NAME
if not (sys.platform.startswith("linux") and os.access("/home", os.W_OK) and not _user_dir.exists()):
    _user_dir = Path(tempfile.mkdtemp()) / USER_NAME
DEMO = _user_dir / HOME_NAME
shutil.copytree(ROOT / "examples", DEMO / "examples")
atexit.register(shutil.rmtree, _user_dir, ignore_errors=True)
os.environ["HOME"] = os.environ["USERPROFILE"] = str(DEMO)
if sys.platform.startswith("linux"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["QT_SCALE_FACTOR"] = "1"  # IMAGE_SCALE is applied at capture time, see capture_widget()
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEventLoop, QPoint, QRect, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractScrollArea,
    QApplication,
    QComboBox,
    QFileDialog,
    QFileIconProvider,
    QHeaderView,
    QLabel,
    QLineEdit,
    QSplitter,
    QTreeView,
)

from app.device_manager.port_scanner import PortInfo  # noqa: E402
from app.models.firmware_model import FirmwareEntry  # noqa: E402
from app.ui import main_window  # noqa: E402
from app.ui.update_dialog import UpdateDialog  # noqa: E402
from app.utilities.constants import APP_NAME, APP_VERSION  # noqa: E402
from app.utilities.self_update import KIND_REPLACE_FILE, InstallPlan  # noqa: E402
from app.utilities.update_checker import UpdateInfo  # noqa: E402

SIZE = (1680, 900)
TITLE_BAR_HEIGHT = 30
CORNER_RADIUS = 10
SHADOW_MARGIN = 36  # transparent space around the window that holds its shadow

# (device name, chip, bootloader address); the port comes from PLATFORM.ports.
STATIONS = [
    ("Station 1 - Display Board", "auto", "0x1000"),
    ("Station 2 - Relay Controller", "esp32", "0x1000"),
    ("Station 3 - RFID Reader", "esp32s3", "0x0"),
]

app = QApplication([])
app.setApplicationName(APP_NAME)
app.setCursorFlashTime(0)  # a blinking cursor would make identical pictures differ


def wait(ms: int = 150) -> None:
    """Let Qt process events for `ms` milliseconds."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def make_window(kind: str | None):
    """kind: None (empty), "new" (three blank devices) or "stations"."""
    window = main_window.MainWindow()
    window.port_watcher.stop()
    window.autosave_timer.stop()
    window._apply_theme("dark")
    window.settings.setValue("theme", "system")  # Settings dialog shows the default choice
    tick = _settings / "tick.svg"
    tick.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14">'
                    '<path d="M2.5 7.5l3 3 6-7" fill="none" stroke="#111" stroke-width="2.4"/></svg>')
    boxes = ("QCheckBox::indicator", "QTableView::indicator")
    window.setStyleSheet("".join(
        f"{b} {{ width: 14px; height: 14px; background: white; border: 1px solid #ccc; }}"
        f"{b}:checked {{ image: url({tick.as_posix()}); }}" for b in boxes))
    window.resize(*SIZE)
    window.show()
    window.main_splitter.setSizes([870, 810])
    for (name, chip, boot_address), port in zip(STATIONS if kind else [], PLATFORM.ports):
        if kind == "new":
            window.device_controller.add_device()
            continue
        device = window.device_controller.add_device(name)
        device.com_port, device.chip_type = port, chip
        for stem, address in (("bootloader", boot_address), ("partition-table", "0x8000"),
                              ("boot_app0", "0xe000"), ("firmware", "0x10000")):
            entry = FirmwareEntry(file_path=str(DEMO / "examples" / "firmware" / f"{stem}.bin"), address=address)
            entry.refresh()
            device.add_firmware(entry)
        window.device_controller.device_updated.emit(device.id)
    table = window.device_panel.table
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    wait()
    return window


# --------------------------------------------------------------------------
# Window frames. A screen capture without a desktop has none, so each system's
# title bar is drawn here: Windows has a left-aligned title and a plain close
# mark, Linux (GNOME) a centred title and a round close button.
# --------------------------------------------------------------------------
def _paint_windows_title_bar(painter: QPainter, width: int, title: str) -> None:
    painter.fillRect(0, 0, width, TITLE_BAR_HEIGHT, QColor("white"))
    icon = QIcon(str(ROOT / "resources" / "icons" / "app_icon.svg"))
    icon.paint(painter, QRect(8, 7, 16, 16))
    painter.setPen(QColor("black"))
    painter.setFont(QFont(app.font().family(), 9))
    painter.drawText(QRect(30, 0, width - 70, TITLE_BAR_HEIGHT), Qt.AlignmentFlag.AlignVCenter, title)
    painter.drawText(QRect(width - 40, 0, 40, TITLE_BAR_HEIGHT), Qt.AlignmentFlag.AlignCenter, "\u2715")


def _paint_linux_title_bar(painter: QPainter, width: int, title: str) -> None:
    painter.fillRect(0, 0, width, TITLE_BAR_HEIGHT, QColor("#ebebeb"))
    painter.setPen(QColor("#2e3436"))
    painter.setFont(QFont(app.font().family(), 9, QFont.Weight.Bold))
    painter.drawText(QRect(36, 0, width - 72, TITLE_BAR_HEIGHT), Qt.AlignmentFlag.AlignCenter, title)
    close = QRect(width - 28, 5, 20, 20)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#d8d8d8"))
    painter.drawEllipse(close)
    painter.setPen(QColor("#2e3436"))
    painter.setFont(QFont(app.font().family(), 8))
    painter.drawText(close, Qt.AlignmentFlag.AlignCenter, "\u2715")


_TITLE_BAR_PAINTERS = {
    "windows": _paint_windows_title_bar,
    "linux": _paint_linux_title_bar,
}


def _blank(width: int, height: int, ratio: float) -> QPixmap:
    """A transparent high-DPI pixmap that is painted in logical coordinates."""
    pixmap = QPixmap(round(width * ratio), round(height * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    return pixmap


def capture_widget(widget) -> QPixmap:
    """Draw `widget` at IMAGE_SCALE without changing how it is laid out.

    The application itself stays at a scale of 1, because Qt sizes message boxes
    against the screen's size in points.
    """
    picture = _blank(widget.width(), widget.height(), IMAGE_SCALE)
    widget.render(picture)
    return picture


def with_title_bar(widget, body: QPixmap, title: str) -> QPixmap:
    """Return `body`, a capture of `widget`, with the platform's title bar above it."""
    framed = _blank(widget.width(), widget.height() + TITLE_BAR_HEIGHT, body.devicePixelRatio())
    painter = QPainter(framed)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    _TITLE_BAR_PAINTERS[PLATFORM_KEY](painter, widget.width(), title)
    painter.drawPixmap(0, TITLE_BAR_HEIGHT, body)
    painter.end()
    return framed


def with_shadow(framed: QPixmap) -> QPixmap:
    """Round the corners of a framed window and give it a soft drop shadow."""
    size = framed.deviceIndependentSize().toSize()
    picture = _blank(size.width() + 2 * SHADOW_MARGIN, size.height() + 2 * SHADOW_MARGIN, framed.devicePixelRatio())
    window_rect = QRect(QPoint(SHADOW_MARGIN, SHADOW_MARGIN), size)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 4))
    for spread in range(SHADOW_MARGIN - 8, 0, -2):
        rect = window_rect.adjusted(-spread, -spread + 8, spread, spread + 8)
        painter.drawRoundedRect(rect, CORNER_RADIUS + spread, CORNER_RADIUS + spread)
    outline = QPainterPath()
    outline.addRoundedRect(window_rect, CORNER_RADIUS, CORNER_RADIUS)
    painter.setClipPath(outline)
    painter.drawPixmap(window_rect.topLeft(), framed)
    painter.end()
    return picture


def save(name: str, window, *layers) -> None:
    """Write the window, with any (pixmap, position) layers on top, to OUT."""
    for area in window.findChildren(QAbstractScrollArea):
        if area.isVisible() and area.horizontalScrollBar().isVisible():
            print(f"  cut off in {name}: {type(area.parent()).__name__}/{type(area).__name__}")
    picture = capture_widget(window)
    painter = QPainter(picture)
    for pixmap, position in layers:
        painter.drawPixmap(position, pixmap)
    painter.end()
    if not with_shadow(with_title_bar(window, picture, APP_NAME)).save(str(OUT / f"{name}.png")):
        raise RuntimeError(f"could not save {name}.png")
    print("saved", name)


def dialog_shot(name: str, window, open_dialog, prepare=None) -> None:
    """Open a real dialog the way the app does, capture it, then close it."""
    errors: list[str] = []

    def capture() -> None:
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            errors.append(f"{name}: no dialog appeared")
            return
        try:
            if prepare:
                prepare(dialog)
                wait()
            framed = with_title_bar(dialog, capture_widget(dialog), dialog.windowTitle())
            size = framed.deviceIndependentSize().toSize()
            position = QPoint((window.width() - size.width()) // 2, (window.height() - size.height()) // 2)
            save(name, window, (framed, position))
        finally:
            dialog.reject()

    QTimer.singleShot(600, capture)
    open_dialog()
    wait()
    if errors:
        raise RuntimeError(errors[0])


class ProjectIcons(QFileIconProvider):
    """Show .emfm files as an installed copy does, and name .bin files properly."""

    TYPES = {"emfm": "ESP32 Multi Flash Manager Project", "bin": "BIN File"}

    def type(self, info):
        if hasattr(info, "suffix") and info.suffix() in self.TYPES:
            return self.TYPES[info.suffix()]
        return super().type(info)

    def icon(self, info):
        if hasattr(info, "suffix") and info.suffix() == "emfm":
            return QIcon(str(ROOT / "resources" / "icons" / "app_icon.svg"))
        return super().icon(info)


_icons = ProjectIcons()


def shown(path: Path) -> str:
    """Return `path`, inside DEMO, the way the current platform would write it."""
    return PLATFORM.separator.join((SHOWN_ROOT, *path.relative_to(DEMO).parts))


def widen_file_dialog(dialog, folder: Path, filename: str) -> None:
    """Size an open file dialog, select `filename` and show the platform's path."""
    dialog.setIconProvider(_icons)
    dialog.resize(900, 500)
    dialog.setDirectory(str(folder))
    wait(500)
    dialog.findChild(QSplitter).setSizes([240, 640])
    tree = dialog.findChild(QTreeView, "treeView")
    tree.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    dialog.selectFile(filename)
    name_box = dialog.findChild(QLineEdit, "fileNameEdit")
    name_box.setText(filename)
    name_box.deselect()
    wait(300)
    index = tree.model().index(str(folder / filename))
    flags = tree.selectionModel().SelectionFlag
    tree.selectionModel().setCurrentIndex(index, flags.ClearAndSelect | flags.Rows)
    tree.setFocus()
    # The "Look in" box holds the real temporary folder, so cover it with a label.
    combo = dialog.findChild(QComboBox, "lookInCombo")
    colour = combo.grab().toImage().pixelColor(combo.width() - 60, 5).name()
    label = QLabel(shown(folder), combo)
    label.setStyleSheet(f"background: {colour}; padding-left: 4px;")
    label.setGeometry(28, 2, combo.width() - 56, combo.height() - 4)
    label.show()
    wait()


def open_update_dialog(window) -> None:
    """Show the Software Update window for a made-up next release. Nothing is
    fetched or installed."""
    major, minor, _ = APP_VERSION.split(".")
    info = UpdateInfo(
        version=f"{major}.{int(minor) + 1}.0", page_url="", asset_url=None, asset_name=None,
        asset_size=78_000_000,
        notes="## Highlights\n\n- The new version's release notes appear here.",
    )
    UpdateDialog(info, InstallPlan(KIND_REPLACE_FILE, DEMO / "app"), window).exec()


def menu_of(window, title: str):
    """Return the (action, menu) pair of a top-level menu."""
    action = next(a for a in window.menuBar().actions() if a.text().replace("&", "") == title)
    return action, action.menu()


def menu_shot(name: str, window, title: str, submenu_title: str | None = None) -> None:
    """Capture the window with a menu, and optionally one of its submenus, open."""
    action, menu = menu_of(window, title)
    rect = window.menuBar().actionGeometry(action)
    origin = QPoint(rect.left(), rect.bottom())
    menu.popup(window.mapToGlobal(origin))
    wait()
    shade = QPixmap(rect.size())
    shade.fill(QColor(255, 255, 255, 45))
    mark = (shade, rect.topLeft())
    if submenu_title is None:
        save(name, window, mark, (capture_widget(menu), origin))
    else:
        item = next(a for a in menu.actions() if a.text() == submenu_title)
        menu.setActiveAction(item)
        submenu = item.menu()
        offset = origin + QPoint(menu.width(), menu.actionGeometry(item).top())
        submenu.popup(window.mapToGlobal(offset))
        wait()
        save(name, window, mark, (capture_widget(menu), origin), (capture_widget(submenu), offset))
        submenu.close()
    menu.close()


def select_first(window, tab: int = 0) -> None:
    """Select the first device and open one of the right-hand tabs."""
    window.device_panel.table.selectRow(0)
    window.settings_tabs.setCurrentIndex(tab)
    wait()


def move_previous_pictures() -> None:
    """Move the PNGs already in OUT, except hero.png, into OUT/previous/."""
    pictures = [path for path in OUT.glob("*.png") if path.name != "hero.png"]
    if not pictures:
        return
    previous = OUT / "previous"
    previous.mkdir(exist_ok=True)
    for picture in pictures:
        picture.replace(previous / picture.name)
    print(f"moved {len(pictures)} old pictures to {previous}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    move_previous_pictures()
    firmware_dir = DEMO / "examples" / "firmware"

    window = make_window(None)
    save("main-window", window)
    dialog_shot("about-dialog", window, window._on_about)
    window.hide()

    window = make_window("new")
    save("devices-added", window)
    select_first(window, 1)
    save("device-settings-tab", window)
    window.settings_tabs.setCurrentIndex(0)
    first = window.device_controller.devices()[0].id
    dialog_shot("read-no-port-validation", window, lambda: window._on_read_device_requested(first))
    window.hide()

    window = make_window("stations")
    save_window = window

    menu_shot("help-menu", window, "Help")
    dialog_shot("update-dialog", window, lambda: open_update_dialog(window))
    menu_shot("lock-interface-submenu", window, "Tools", "Lock Interface")
    dialog_shot("batch-edit-dialog", window, window._on_batch_edit)
    dialog_shot("keyboard-shortcuts-dialog", window, window._on_open_shortcuts_dialog,
                prepare=lambda d: d.resize(620, 720))
    dialog_shot("settings-dialog", window, window._on_open_settings, prepare=lambda d: d.resize(780, 760))

    # "Assign Firmware Set" asks for a folder first; answer it to reach the chooser.
    real_folder_picker = QFileDialog.getExistingDirectory
    QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: str(firmware_dir))
    dialog_shot("assign-firmware-set-dialog", window, window._on_assign_firmware_set,
                prepare=lambda d: d.setText(d.text().replace(str(firmware_dir), shown(firmware_dir))))
    QFileDialog.getExistingDirectory = real_folder_picker

    # The serial monitor asks for a port, so the made-up ones are offered.
    real_port_list = main_window.list_available_ports
    main_window.list_available_ports = lambda: [
        PortInfo(device=port, description="USB serial", vid=None, pid=None, serial_number="")
        for port in PLATFORM.ports
    ]
    dialog_shot("serial-monitor-port-dialog", window, window._on_open_serial_monitor_dialog)
    main_window.list_available_ports = real_port_list

    os.chdir(DEMO)  # not examples/, so its file types are read after our names are installed
    window.project_controller.project.project_name = "example_project"
    dialog_shot("save-project-dialog", window, window._on_save_project_as,
                prepare=lambda d: widen_file_dialog(d, DEMO / "examples", "example_project.emfm"))

    select_first(window)
    save("firmware-tab-populated", window)
    os.chdir(firmware_dir)
    dialog_shot(
        "add-bin-dialog", window, window.firmware_panel._add_bin,
        prepare=lambda d: widen_file_dialog(d, firmware_dir, "bootloader.bin"),
    )
    select_first(window, 1)
    for field in window.settings_widget.findChildren(QLineEdit):
        field.setCursorPosition(0)
    save("device-settings-rename", window)
    select_first(window, 2)
    save("security-tab", window)

    select_first(window)
    table = window.device_panel.table
    click = QPoint(100, table.rowViewportPosition(0) + 10)
    menu_position = table.viewport().mapTo(window, click)

    def capture_context_menu() -> None:
        menu = QApplication.activePopupWidget()
        save("device-context-menu", save_window, (capture_widget(menu), menu_position))
        menu.close()

    QTimer.singleShot(400, capture_context_menu)
    window.device_panel._show_context_menu(click)

    table.clearSelection()
    window._on_device_selected(None)
    window.history_dock.setVisible(True)
    wait()
    save("flash-history-dock", window)
    window.hide()
    return 0


if __name__ == "__main__":
    sys.exit(main())
