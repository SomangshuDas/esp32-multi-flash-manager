"""
validation_dialog.py
=====================
Modal dialog shown before any upload begins, listing every ERROR and
WARNING found by flash_engine.validator. Errors block the upload;
warnings can be acknowledged and proceeded past.
"""

from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.flash_engine.validator import Severity, ValidationReport
from app.ui.widgets import fit_table_columns, make_scrollable, prepare_table_for_full_content


class ValidationReportDialog(QDialog):
    def __init__(self, report: ValidationReport, parent=None, dry_run: bool | None = None) -> None:
        """`dry_run` controls the dialog's framing (title/buttons). If not
        given explicitly it's read off `report.dry_run` -- ValidationReport
        already carries that flag when it came from a
        validate_devices(..., dry_run=True) call (see CHANGELOG.md's
        [0.15.0] entry, "Dry-run / pre-flight simulation mode"). A dry run is purely
        informational (it isn't gating an Upload click), so it always shows
        a single Close button regardless of whether errors were found."""
        super().__init__(parent)
        self.report = report
        self.dry_run = report.dry_run if dry_run is None else dry_run
        self.setWindowTitle("Bench Validation (Dry Run)" if self.dry_run else "Pre-Upload Validation Report")
        self.resize(650, 400)

        outer_layout = QVBoxLayout(self)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)

        error_count = sum(1 for i in report.issues if i.severity == Severity.ERROR)
        warning_count = sum(1 for i in report.issues if i.severity == Severity.WARNING)
        summary = QLabel(f"<b>{error_count} error(s), {warning_count} warning(s) found.</b>")
        layout.addWidget(summary)

        table = QTableWidget(len(report.issues), 3)
        table.setHorizontalHeaderLabels(["Severity", "Device", "Message"])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for row, issue in enumerate(report.issues):
            severity_item = QTableWidgetItem(issue.severity.value)
            if issue.severity == Severity.ERROR:
                severity_item.setForeground(QColor("#e03131"))
            else:
                severity_item.setForeground(QColor("#e0a300"))
            table.setItem(row, 0, severity_item)
            table.setItem(row, 1, QTableWidgetItem(issue.device_name))
            table.setItem(row, 2, QTableWidgetItem(issue.message))
        # Explicit (rather than relying on Qt defaults) so both scrollbars
        # are guaranteed to appear whenever the row/column content is
        # bigger than the table's current viewport, however small the
        # dialog is resized. Columns are never stretched/shrunk to fit -
        # they grow to fit the widest cell (including long messages) so
        # nothing is ever truncated; the scrollbar takes over instead.
        prepare_table_for_full_content(table)
        fit_table_columns(table, min_widths={0: 90, 1: 130, 2: 260})
        table.setMinimumHeight(120)
        layout.addWidget(table, 1)

        if self.dry_run:
            note = QLabel(
                "Dry run: live port availability was not checked (no hardware needs to be "
                "connected). Every other check ran normally, exactly as it would before a "
                "real upload."
            )
            note.setWordWrap(True)
            layout.addWidget(note)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(self.reject)
            buttons.button(QDialogButtonBox.StandardButton.Close).clicked.connect(self.reject)
        elif report.has_errors:
            note = QLabel("Errors must be resolved before uploading. This upload has been blocked.")
            note.setStyleSheet("color: #e03131; font-weight: 600;")
            note.setWordWrap(True)
            layout.addWidget(note)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
            buttons.accepted.connect(self.reject)
        else:
            note = QLabel("No blocking errors. You may proceed, or cancel to review warnings first.")
            note.setWordWrap(True)
            layout.addWidget(note)
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
            )
            buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Proceed With Upload")
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)

        outer_layout.addWidget(make_scrollable(content), 1)
        outer_layout.addWidget(buttons)
