"""jirio desktop window."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import __version__, credentials
from .client import JiraClient, JiraError, normalise_site
from .exporter import DEFAULT_FIELDS, csv_columns, fetch_issues, write_csv, write_json
from .fieldpicker import FieldPickerDialog
from .fieldspec import plan_fields
from .importer import IMPORTABLE_FIELDS, ImportResult, ImportRow, import_rows, load_rows
from .presets import DEFAULT_PRESETS, ExportPreset, dump_presets, load_presets

TOKEN_URL = "https://id.atlassian.com/manage-profile/security/api-tokens"


class Worker(QThread):
    """Run one blocking job off the UI thread. The job gets a progress(done,
    total) callback; total 0 means unknown."""

    progress = Signal(int, int)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, job: Callable[[Callable[[int, int], None]], Any], parent=None):
        super().__init__(parent)
        self._job = job

    def run(self) -> None:
        try:
            self.succeeded.emit(self._job(self.progress.emit))
        except JiraError as e:
            self.failed.emit(str(e))
        except Exception as e:  # surface anything else in the log, don't crash
            self.failed.emit(f"{type(e).__name__}: {e}")


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"jirio {__version__}")
        self.resize(900, 700)
        self.settings = QSettings("jirio", "jirio")
        self.worker: Worker | None = None
        self.rows: list[ImportRow] = []
        self.known_fields: dict[str, list[dict]] = {}  # per site, fetched on demand
        if self.settings.contains("presets"):
            self.presets = load_presets(self.settings.value("presets", ""))
        else:  # first run: start with the built-in formats (deletable like any other)
            self.presets = dict(DEFAULT_PRESETS)
            self.settings.setValue("presets", dump_presets(self.presets))

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addWidget(self._connection_box())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._export_tab(), "Export")
        self.tabs.addTab(self._import_tab(), "Import")

        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(2000)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.tabs)
        splitter.addWidget(self.log)
        splitter.setSizes([520, 140])
        layout.addWidget(splitter)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)
        self.setCentralWidget(central)

        self._load_settings()

    # --- connection -------------------------------------------------------

    def _connection_box(self) -> QGroupBox:
        box = QGroupBox("Jira Cloud connection")
        form = QFormLayout(box)
        self.site = QLineEdit(placeholderText="your-company.atlassian.net")
        self.email = QLineEdit(placeholderText="you@example.com")
        self.token = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        token_row = QHBoxLayout()
        token_row.addWidget(self.token)
        get_token = QPushButton("Create a token…")
        get_token.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(TOKEN_URL)))
        token_row.addWidget(get_token)
        self.remember = QCheckBox("Remember token in the system keychain")
        self.test_btn = QPushButton("Test connection")
        self.test_btn.clicked.connect(self.test_connection)
        actions = QHBoxLayout()
        actions.addWidget(self.remember)
        actions.addStretch()
        actions.addWidget(self.test_btn)
        form.addRow("Site", self.site)
        form.addRow("Email", self.email)
        form.addRow("API token", token_row)
        form.addRow(actions)
        return box

    def _load_settings(self) -> None:
        self.site.setText(self.settings.value("site", ""))
        self.email.setText(self.settings.value("email", ""))
        self.jql.setPlainText(self.settings.value("jql", "project = ABC ORDER BY key"))
        self.fields.setText(self.settings.value("fields", ", ".join(DEFAULT_FIELDS)))
        self.project.setText(self.settings.value("project", ""))
        remember = self.settings.value("remember", False, type=bool)
        self.remember.setChecked(remember)
        if remember and self.site.text() and self.email.text():
            self.token.setText(credentials.load_token(self._site(), self.email.text().strip()))

    def _save_settings(self) -> None:
        self.settings.setValue("site", self.site.text().strip())
        self.settings.setValue("email", self.email.text().strip())
        self.settings.setValue("jql", self.jql.toPlainText())
        self.settings.setValue("fields", self.fields.text())
        self.settings.setValue("project", self.project.text().strip())
        self.settings.setValue("remember", self.remember.isChecked())
        site, email = self._site(), self.email.text().strip()
        if site and email:
            if self.remember.isChecked() and self.token.text():
                if not credentials.save_token(site, email, self.token.text()):
                    self._log("Couldn't save the token: no system keychain available")
            elif not self.remember.isChecked():
                credentials.forget_token(site, email)

    def _site(self) -> str:
        try:
            return normalise_site(self.site.text())
        except ValueError:
            return ""

    def _client(self) -> JiraClient | None:
        site, email, token = self.site.text(), self.email.text().strip(), self.token.text()
        if not (site.strip() and email and token):
            QMessageBox.warning(self, "jirio", "Enter the site, email and API token first.")
            return None
        self._save_settings()
        return JiraClient(site, email, token)

    def test_connection(self) -> None:
        client = self._client()
        if client:
            self._run(
                lambda _: client.myself(),
                lambda me: self._log(f"Connected to {client.base} as {me.get('displayName')}"),
            )

    # --- export -----------------------------------------------------------

    def _export_tab(self) -> QWidget:
        tab = QWidget()
        form = QFormLayout(tab)
        self.jql = QPlainTextEdit()
        self.jql.setMaximumHeight(90)
        self.fields = QLineEdit()
        self.fields.setToolTip(
            "Comma-separated field ids or names, e.g. summary, status, Story Points.\n"
            "parent.summary reads a linked issue's field; Epic=parent.summary names "
            "the CSV column.\n*all exports every field (JSON is best for that)."
        )
        choose = QPushButton("Choose…")
        choose.setToolTip("Browse the fields on your Jira site")
        choose.clicked.connect(self.choose_fields)
        fields_row = QHBoxLayout()
        fields_row.addWidget(self.fields)
        fields_row.addWidget(choose)
        self.fmt_json = QRadioButton("JSON (lossless, re-importable)")
        self.fmt_csv = QRadioButton("CSV (for Excel; rich text flattened)")
        self.fmt_json.setChecked(True)
        fmt = QHBoxLayout()
        fmt.addWidget(self.fmt_json)
        fmt.addWidget(self.fmt_csv)
        fmt.addStretch()

        self.preset = QComboBox()
        self.preset.setMinimumWidth(220)
        self.preset.activated.connect(self.apply_preset)
        save_preset = QPushButton("Save as…")
        save_preset.clicked.connect(self.save_preset)
        delete_preset = QPushButton("Delete")
        delete_preset.clicked.connect(self.delete_preset)
        preset_row = QHBoxLayout()
        preset_row.addWidget(self.preset)
        preset_row.addWidget(save_preset)
        preset_row.addWidget(delete_preset)
        preset_row.addStretch()
        self._refresh_presets()

        self.export_btn = QPushButton("Export…")
        self.export_btn.clicked.connect(self.export)
        form.addRow("JQL", self.jql)
        form.addRow("Saved format", preset_row)
        form.addRow("Fields", fields_row)
        form.addRow("Format", fmt)
        form.addRow(self.export_btn)
        return tab

    def choose_fields(self) -> None:
        client = self._client()
        if not client:
            return
        if client.base in self.known_fields:
            self._open_field_picker(self.known_fields[client.base])
            return

        def loaded(fields: list[dict]) -> None:
            self.known_fields[client.base] = fields
            self._open_field_picker(fields)

        self._run(lambda _: client.fields(), loaded)

    def _open_field_picker(self, known: list[dict]) -> None:
        current = [f for f in self.fields.text().split(",") if f.strip()]
        dialog = FieldPickerDialog(known, current, self)
        if dialog.exec():
            self.fields.setText(", ".join(dialog.selected_tokens()))

    def _refresh_presets(self, select: str = "") -> None:
        self.preset.clear()
        self.preset.addItem("(none)" if self.presets else "(no saved formats yet)", "")
        for name in sorted(self.presets, key=str.lower):
            self.preset.addItem(name, name)
        self.preset.setCurrentIndex(max(self.preset.findData(select), 0))

    def apply_preset(self) -> None:
        preset = self.presets.get(self.preset.currentData() or "")
        if preset:
            self.fields.setText(", ".join(preset.fields))
            (self.fmt_csv if preset.format == "csv" else self.fmt_json).setChecked(True)

    def save_preset(self) -> None:
        fields = [f.strip() for f in self.fields.text().split(",") if f.strip()]
        if not fields:
            QMessageBox.warning(self, "jirio", "Choose some fields first.")
            return
        name, ok = QInputDialog.getText(
            self, "Save export format", "Name:", text=self.preset.currentData() or ""
        )
        name = name.strip()
        if not ok or not name:
            return
        if name in self.presets and name != self.preset.currentData():
            answer = QMessageBox.question(self, "jirio", f"Replace the saved format '{name}'?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        fmt = "csv" if self.fmt_csv.isChecked() else "json"
        self.presets[name] = ExportPreset(fields, fmt)
        self.settings.setValue("presets", dump_presets(self.presets))
        self._refresh_presets(select=name)
        self._log(f"Saved export format '{name}' ({len(fields)} fields, {fmt.upper()})")

    def delete_preset(self) -> None:
        name = self.preset.currentData()
        if not name:
            return
        answer = QMessageBox.question(self, "jirio", f"Delete the saved format '{name}'?")
        if answer == QMessageBox.StandardButton.Yes:
            del self.presets[name]
            self.settings.setValue("presets", dump_presets(self.presets))
            self._refresh_presets()

    def export(self) -> None:
        client = self._client()
        jql = self.jql.toPlainText().strip()
        if not client or not jql:
            return
        csv_out = self.fmt_csv.isChecked()
        ext = "csv" if csv_out else "json"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export to", f"jira-export.{ext}", f"{ext.upper()} (*.{ext})"
        )
        if not path:
            return
        requested = [f for f in self.fields.text().split(",") if f.strip()] or DEFAULT_FIELDS

        def job(progress):
            plan = plan_fields(requested, client.fields())
            if not plan.request:
                raise ValueError("none of the fields are on this Jira site")
            try:
                total = client.count(jql)
            except JiraError:  # only feeds the progress bar
                total = 0
            issues = fetch_issues(client, jql, plan.request, lambda n: progress(n, total))
            if csv_out:
                write_csv(Path(path), issues, csv_columns(plan, issues))
            else:
                write_json(
                    Path(path),
                    issues,
                    site=client.base,
                    jql=jql,
                    entries=requested,
                    request=plan.request,
                )
            return len(issues), plan.skipped

        def done(result) -> None:
            count, skipped = result
            if skipped:
                self._log("Left out: " + "; ".join(skipped))
            self._log(f"Exported {count} issues to {path}")

        self._log(f"Exporting: {jql}")
        self._run(job, done)

    # --- import -----------------------------------------------------------

    def _import_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        file_row = QHBoxLayout()
        self.import_path = QLineEdit(readOnly=True, placeholderText="A jirio .json or .csv export")
        browse = QPushButton("Open file…")
        browse.clicked.connect(self.choose_import_file)
        file_row.addWidget(self.import_path)
        file_row.addWidget(browse)
        layout.addLayout(file_row)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Source", "Summary", "Type", "Priority", "Labels", "Result"]
        )
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table)

        form = QFormLayout()
        self.project = QLineEdit(placeholderText="Target project key, e.g. ABC")
        carry_row = QHBoxLayout()
        self.carry: dict[str, QCheckBox] = {}
        for name in IMPORTABLE_FIELDS:
            box = QCheckBox(name)
            box.setChecked(True)
            self.carry[name] = box
            carry_row.addWidget(box)
        carry_row.addStretch()
        self.extra_label = QLineEdit(placeholderText="optional, e.g. imported-2026-11")
        self.extra_label.setToolTip("Added to every created issue, so you can find them later")
        self.import_btn = QPushButton("Create issues")
        self.import_btn.clicked.connect(self.run_import)
        form.addRow("Project", self.project)
        form.addRow("Copy fields", carry_row)
        form.addRow("Add label", self.extra_label)
        form.addRow(self.import_btn)
        layout.addLayout(form)
        return tab

    def choose_import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import from", "", "jirio export (*.json *.csv)"
        )
        if not path:
            return
        try:
            self.rows = load_rows(Path(path))
        except Exception as e:
            QMessageBox.critical(self, "jirio", f"Couldn't read {path}:\n{e}")
            return
        self.import_path.setText(path)
        self.table.setRowCount(len(self.rows))
        for i, row in enumerate(self.rows):
            cells = [
                row.source_key,
                row.summary,
                row.issuetype,
                row.priority,
                ", ".join(row.labels),
                "",
            ]
            for col, text in enumerate(cells):
                self.table.setItem(i, col, QTableWidgetItem(text))
        self._log(f"Loaded {len(self.rows)} issues from {path}")

    def run_import(self) -> None:
        project = self.project.text().strip().upper()
        if not self.rows:
            QMessageBox.warning(self, "jirio", "Open an export file first.")
            return
        if not project:
            QMessageBox.warning(self, "jirio", "Enter the target project key.")
            return
        client = self._client()
        if not client:
            return
        answer = QMessageBox.question(
            self, "jirio", f"Create {len(self.rows)} issues in {project} on {client.base}?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        carry = [name for name, box in self.carry.items() if box.isChecked()]
        extra = [self.extra_label.text().strip()] if self.extra_label.text().strip() else []
        rows = self.rows
        self._log(f"Importing {len(rows)} issues into {project}")
        self._run(
            lambda progress: import_rows(client, rows, project, carry, extra, progress),
            self._show_import_results,
        )

    def _show_import_results(self, results: list[ImportResult]) -> None:
        ok = 0
        for i, result in enumerate(results):
            text = result.created_key or f"failed: {result.error}"
            self.table.setItem(i, 5, QTableWidgetItem(text))
            if result.created_key:
                ok += 1
            else:
                self._log(f"{result.row.source_key or f'row {i + 1}'}: {result.error}")
        self._log(f"Created {ok} of {len(results)} issues")

    # --- plumbing ---------------------------------------------------------

    def _run(self, job, on_success) -> None:
        if self.worker and self.worker.isRunning():
            return
        self._set_busy(True)
        self.worker = Worker(job, self)
        self.worker.progress.connect(self._on_progress)
        self.worker.succeeded.connect(on_success)
        self.worker.failed.connect(lambda msg: self._log(f"Error: {msg}"))
        self.worker.finished.connect(lambda: self._set_busy(False))
        self.worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        if total <= 0:
            self.progress.setRange(0, 0)  # unknown total: busy indicator
            return
        self.progress.setRange(0, max(total, done))
        self.progress.setValue(done)

    def _set_busy(self, busy: bool) -> None:
        for button in (self.test_btn, self.export_btn, self.import_btn):
            button.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.progress.setRange(0, 0)

    def _log(self, message: str) -> None:
        self.log.appendPlainText(message)

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._save_settings()
        if self.worker and self.worker.isRunning():
            self.worker.wait(5000)
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("jirio")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
