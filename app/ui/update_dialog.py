"""
update_dialog.py
================
The "Software Update" window: shows the new version's release notes and,
where the build can be updated in place, downloads it with a progress bar.
Installing and restarting is left to MainWindow, which has to close the
project safely first.
"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.utilities.constants import APP_NAME, APP_VERSION
from app.utilities.self_update import InstallPlan, UpdateCancelled, UpdateError, download_update
from app.utilities.update_checker import UpdateInfo

RESULT_LATER = "later"
RESULT_SKIP = "skip"
RESULT_INSTALL = "install"
RESULT_OPEN_PAGE = "open_page"


class _DownloadSignals(QObject):
    progress = Signal(int)
    finished = Signal(object)  # Path
    failed = Signal(str)


class UpdateDialog(QDialog):
    """After exec(), `choice` is one of the RESULT_* values and, for
    RESULT_INSTALL, `downloaded` is the verified file."""

    def __init__(self, info: UpdateInfo, plan: InstallPlan | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Software Update")
        self.resize(560, 440)
        self.choice = RESULT_LATER
        self.downloaded: Path | None = None
        self._info = info
        self._plan = plan
        self._cancel = threading.Event()
        self._signals = _DownloadSignals()
        self._signals.progress.connect(self._on_progress)
        self._signals.finished.connect(self._on_finished)
        self._signals.failed.connect(self._on_failed)

        layout = QVBoxLayout(self)
        heading = QLabel(f"{APP_NAME} {info.version} is available")
        heading.setStyleSheet("font-weight: 600; font-size: 15px;")
        layout.addWidget(heading)

        size = f" Download size: {info.asset_size / 1_048_576:.1f} MB." if info.asset_size else ""
        how = (
            "The app will download the update, install it and restart." if plan else
            "This copy can't update itself, so download the new version from the release page."
        )
        summary = QLabel(f"You have {APP_VERSION}.{size} {how}")
        summary.setWordWrap(True)
        layout.addWidget(summary)

        notes = QTextBrowser()
        notes.setOpenExternalLinks(True)
        notes.setMarkdown(info.notes or "No release notes were published for this version.")
        layout.addWidget(notes, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.hide()
        layout.addWidget(self.progress_bar)
        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        layout.addWidget(self.status_label)

        buttons = QHBoxLayout()
        self.skip_button = QPushButton("Skip This Version")
        self.later_button = QPushButton("Remind Me Later")
        self.page_button = QPushButton("Open Download Page")
        self.update_button = QPushButton("Update and Restart")
        self.skip_button.clicked.connect(lambda: self._finish(RESULT_SKIP))
        self.later_button.clicked.connect(self.reject)
        self.page_button.clicked.connect(lambda: self._finish(RESULT_OPEN_PAGE))
        self.update_button.clicked.connect(self._start_download)
        buttons.addWidget(self.skip_button)
        buttons.addStretch(1)
        buttons.addWidget(self.later_button)
        buttons.addWidget(self.page_button)
        buttons.addWidget(self.update_button)
        layout.addLayout(buttons)

        self.update_button.setVisible(plan is not None)
        self.page_button.setVisible(plan is None)
        (self.update_button if plan else self.page_button).setDefault(True)

    def _finish(self, choice: str) -> None:
        self.choice = choice
        self.accept()

    def _start_download(self) -> None:
        self._cancel.clear()
        self.update_button.setEnabled(False)
        self.skip_button.setEnabled(False)
        self.later_button.setText("Cancel")
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        self.status_label.setText("Downloading...")
        self.status_label.show()
        # A daemon thread, so closing the app never waits on a stalled socket.
        threading.Thread(target=self._download, daemon=True).start()

    def _download(self) -> None:
        last = -1

        def progress(received: int, total: int) -> None:
            nonlocal last
            percent = min(100, received * 100 // total)
            if percent != last:
                last = percent
                self._signals.progress.emit(percent)

        try:
            path = download_update(self._info, progress, self._cancel.is_set)
        except UpdateCancelled:
            return
        except UpdateError as exc:
            self._signals.failed.emit(str(exc))
        else:
            self._signals.finished.emit(path)

    def _on_progress(self, percent: int) -> None:
        self.progress_bar.setValue(percent)

    def _on_finished(self, path: Path) -> None:
        if self._cancel.is_set():
            return
        self.downloaded = path
        self._finish(RESULT_INSTALL)

    def _on_failed(self, message: str) -> None:
        self.progress_bar.hide()
        self.status_label.setText(message)
        self.update_button.setEnabled(True)
        self.update_button.setText("Try Again")
        self.skip_button.setEnabled(True)
        self.later_button.setText("Remind Me Later")
        self.page_button.show()

    def reject(self) -> None:  # also Esc and the close button
        self._cancel.set()
        super().reject()
