"""jirio desktop window."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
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
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import __version__, credentials
from .client import JiraClient, JiraError, normalise_site
from .exporter import DEFAULT_FIELDS, csv_columns, fetch_issues, write_csv, write_json
from .fieldpicker import FieldPickerDialog
from .fieldspec import plan_fields
from .history import CONTEXT_LINES, Change, changes_html, fetch_history
from .importer import (
    IMPORTABLE_FIELDS,
    ImportResult,
    ImportRow,
    columns_in,
    import_rows,
    load_rows,
    other_columns,
    ticked_by_default,
)
from .presets import DEFAULT_PRESETS, ExportPreset, dump_presets, load_presets
from .updater import UpdatePlan, apply_updates, prepare_updates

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
        self.created_keys: dict[int, str] = {}  # import table row -> issue it created
        self.known_fields: dict[str, list[dict]] = {}  # per site, fetched on demand
        self.history: list[Change] = []  # the loaded issue's changes, oldest first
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
        self.history_tab = self._history_tab()
        self.tabs.addTab(self.history_tab, "History")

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
        requested = [
            f.strip() for f in self.fields.text().split(",") if f.strip()
        ] or DEFAULT_FIELDS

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
        self.table.setToolTip("Double-click a row to see that issue's change history")
        self.table.cellDoubleClicked.connect(lambda row, _col: self.open_row_history(row))
        layout.addWidget(self.table)

        form = QFormLayout()
        self.mode_create = QRadioButton("Create new issues")
        self.mode_update = QRadioButton("Update existing issues, matched on key")
        self.mode_create.setChecked(True)
        mode_row = QHBoxLayout()
        mode_row.addWidget(self.mode_create)
        mode_row.addWidget(self.mode_update)
        mode_row.addStretch()
        self.mode_update.toggled.connect(self._on_mode_changed)
        self.project = QLineEdit(placeholderText="Target project key, e.g. ABC")
        carry_row = self.carry_row = QHBoxLayout()
        self.carry: dict[str, QCheckBox] = {}
        for name in IMPORTABLE_FIELDS:
            box = QCheckBox(name)
            box.setChecked(True)
            self.carry[name] = box
            carry_row.addWidget(box)
        carry_row.addStretch()
        self.extra_label = QLineEdit(placeholderText="optional, e.g. imported-2026-11")
        self.extra_label.setToolTip("Added to every issue, so you can find them later")
        self.import_btn = QPushButton()
        self.import_btn.clicked.connect(self.run_import)
        form.addRow("Mode", mode_row)
        form.addRow("Project", self.project)
        form.addRow("Copy fields", carry_row)
        self.other_fields = self._column_list(
            "Other columns from the file. Each ticked one that names a field on the "
            "project's create screen is copied: parent, fix versions, custom fields…\n"
            "Status, people and dates are unticked by default."
        )
        form.addRow("Other fields", self.other_fields)
        self.update_columns = self._column_list(
            "Columns from the file. Each one that names an editable field updates it; "
            "blank cells leave the field alone.\nstatus moves the issue through its workflow."
        )
        form.addRow("Update columns", self.update_columns)
        self.import_form = form
        form.addRow("Add label", self.extra_label)
        form.addRow(self.import_btn)
        layout.addLayout(form)
        self._on_mode_changed()
        return tab

    def _on_mode_changed(self) -> None:
        update = self.mode_update.isChecked()
        self.project.setEnabled(not update)
        self.import_form.setRowVisible(self.carry_row, not update)
        self.import_form.setRowVisible(self.other_fields, not update)
        self.import_form.setRowVisible(self.update_columns, update)
        self.import_btn.setText("Preview updates…" if update else "Create issues")

    @staticmethod
    def _column_list(tooltip: str) -> QListWidget:
        columns = QListWidget()
        columns.setFlow(QListWidget.Flow.LeftToRight)
        columns.setWrapping(True)
        columns.setMaximumHeight(72)
        columns.setToolTip(tooltip)
        return columns

    @staticmethod
    def _checked(columns: QListWidget) -> list[str]:
        return [
            item.data(Qt.ItemDataRole.UserRole)
            for item in (columns.item(i) for i in range(columns.count()))
            if item.checkState() == Qt.CheckState.Checked
        ]

    def _fill_other_fields(self) -> None:
        self.other_fields.clear()
        for header in other_columns(self.rows):
            item = QListWidgetItem(header)
            item.setData(Qt.ItemDataRole.UserRole, header)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            ticked = ticked_by_default(header)
            item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
            self.other_fields.addItem(item)

    def _fill_update_columns(self) -> None:
        self.update_columns.clear()
        for header in columns_in(self.rows):
            status = header.strip().lower() == "status"
            item = QListWidgetItem(f"{header} (via workflow transition)" if status else header)
            item.setData(Qt.ItemDataRole.UserRole, header)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.update_columns.addItem(item)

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
        self.created_keys = {}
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
        self._fill_update_columns()
        self._fill_other_fields()
        self._log(f"Loaded {len(self.rows)} issues from {path}")

    def run_import(self) -> None:
        project = self.project.text().strip().upper()
        if not self.rows:
            QMessageBox.warning(self, "jirio", "Open an export file first.")
            return
        if self.mode_update.isChecked():
            self.run_update()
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
        carry, extra, rows = self._carried(IMPORTABLE_FIELDS), self._extra_labels(), self.rows
        other, ignored = self._checked(self.other_fields), []
        self._log(f"Importing {len(rows)} issues into {project}")

        def done(results: list[ImportResult]) -> None:
            if ignored:
                self._log("Columns not used: " + "; ".join(ignored))
            self._show_import_results(results)

        self._run(
            lambda progress: import_rows(
                client, rows, project, carry, extra, progress, other, ignored
            ),
            done,
        )

    def _show_import_results(self, results: list[ImportResult]) -> None:
        ok = 0
        partial = 0
        for i, result in enumerate(results):
            self._set_result(i, result.describe())
            if result.notes:
                partial += 1
                self._log(
                    f"{result.created_key or f'row {i + 1}'}: not applied: "
                    + "; ".join(result.notes)
                )
            if result.created_key:
                self.created_keys[i] = result.created_key
                ok += 1
            else:
                self._log(f"{result.row.source_key or f'row {i + 1}'}: {result.error}")
        self._log(
            f"Created {ok} of {len(results)} issues"
            + (f" ({partial} with values not applied)" if partial else "")
        )

    def _carried(self, names: list[str]) -> list[str]:
        return [n for n in names if self.carry[n].isChecked()]

    def _extra_labels(self) -> list[str]:
        return [self.extra_label.text().strip()] if self.extra_label.text().strip() else []

    def run_update(self) -> None:
        """Read the current values, show what would change, then ask before
        applying anything."""
        client = self._client()
        if not client:
            return
        headers = self._checked(self.update_columns)
        rows, extra = self.rows, self._extra_labels()

        def confirm(result) -> None:
            plans, ignored = result
            if ignored:
                self._log("Columns not used: " + "; ".join(ignored))
            for i, plan in enumerate(plans):
                self._set_result(i, plan.describe())
            todo = [p for p in plans if p.has_changes]
            skipped = sum(1 for p in plans if p.error)
            unchanged = len(plans) - len(todo) - skipped
            partial = sum(1 for p in todo if p.notes)
            self._log(
                f"Preview: {len(todo)} to update ({partial} with values not applied), "
                f"{unchanged} with nothing to change, {skipped} skipped"
            )
            if not todo:
                return
            moves = sum(1 for p in todo if p.transition)
            answer = QMessageBox.question(
                self,
                "jirio",
                f"Update {len(todo)} issues on {client.base}"
                + (f", moving {moves} to a new status" if moves else "")
                + "?\n\nThe Result column shows each row's changes, and any values "
                "that can't be applied.",
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._log(f"Updating {len(todo)} issues")
                self._run(
                    lambda progress: apply_updates(client, plans, progress),
                    self._show_update_results,
                )

        self._log("Reading the current values to compare")
        self._run(lambda progress: prepare_updates(client, rows, headers, extra, progress), confirm)

    def _set_result(self, row: int, text: str) -> None:
        item = QTableWidgetItem(text)
        item.setToolTip(text)  # results can be longer than the column
        self.table.setItem(row, 5, item)

    def _show_update_results(self, plans: list[UpdatePlan]) -> None:
        updated = 0
        for i, plan in enumerate(plans):
            if plan.done:
                updated += 1
                self._set_result(i, plan.describe())
            elif plan.error and (plan.fields or plan.transition):
                self._set_result(i, f"failed: {plan.error}")
                self._log(f"{plan.key}: {plan.error}")
        self._log(f"Updated {updated} issues")

    # --- history ----------------------------------------------------------

    def _history_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        top = QHBoxLayout()
        self.history_key = QLineEdit(placeholderText="Issue key, e.g. ABC-123")
        self.history_key.setMaximumWidth(220)
        self.history_key.returnPressed.connect(self.load_history)
        self.history_btn = QPushButton("Load history")
        self.history_btn.clicked.connect(self.load_history)
        self.history_field = QComboBox()
        self.history_field.setMinimumWidth(180)
        self.history_field.setToolTip("Show the changes to one field only")
        self.history_field.currentIndexChanged.connect(self._fill_history_table)
        top.addWidget(QLabel("Issue"))
        top.addWidget(self.history_key)
        top.addWidget(self.history_btn)
        top.addSpacing(16)
        top.addWidget(QLabel("Field"))
        top.addWidget(self.history_field)
        top.addStretch()
        layout.addLayout(top)
        self.history_title = QLabel()
        self.history_title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.history_title)

        self.history_table = QTableWidget(0, 4)
        self.history_table.setHorizontalHeaderLabels(["When", "Who", "Field", "Change"])
        header = self.history_table.horizontalHeader()
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        rows = self.history_table.verticalHeader()
        rows.setVisible(False)
        rows.setDefaultSectionSize(self.fontMetrics().height() + 8)
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.history_table.setWordWrap(False)
        self.history_table.itemSelectionChanged.connect(self._show_diff)
        self.history_table.setToolTip(
            "Select a change to see its diff. Select several changes to one field "
            "(Ctrl/Shift-click) to see the net change across them."
        )

        diff_pane = QWidget()
        diff_layout = QVBoxLayout(diff_pane)
        diff_layout.setContentsMargins(0, 0, 0, 0)
        view_row = QHBoxLayout()
        self.diff_split = QRadioButton("Side by side")
        self.diff_unified = QRadioButton("Unified")
        self.diff_split.setChecked(True)
        self.diff_all = QCheckBox("Show unchanged lines")
        for toggle in (self.diff_split, self.diff_all):
            toggle.toggled.connect(self._show_diff)
        view_row.addWidget(self.diff_split)
        view_row.addWidget(self.diff_unified)
        view_row.addWidget(self.diff_all)
        view_row.addStretch()
        diff_layout.addLayout(view_row)
        self.diff_view = QTextBrowser()
        self.diff_view.setOpenLinks(False)
        diff_layout.addWidget(self.diff_view)

        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.history_table)
        split.addWidget(diff_pane)
        split.setSizes([150, 400])
        layout.addWidget(split)
        self._show_diff()
        return tab

    def open_row_history(self, row: int) -> None:
        """Show the history of the issue an import row created or updates. A
        source key in create mode may belong to another site, so it isn't used."""
        key = self.created_keys.get(row)
        if not key and self.mode_update.isChecked() and row < len(self.rows):
            key = self.rows[row].source_key
        if not key:
            self._log(f"Row {row + 1}: no issue yet (create it, or switch to update mode)")
            return
        self.history_key.setText(key)
        self.tabs.setCurrentWidget(self.history_tab)
        self.load_history()

    def load_history(self) -> None:
        key = self.history_key.text().strip().upper()
        if not key:
            return
        client = self._client()
        if not client:
            return

        def loaded(result) -> None:
            issue, changes = result
            self.history = changes
            summary = (issue.get("fields") or {}).get("summary") or ""
            self.history_title.setText(f"<b>{issue.get('key', key)}</b> {summary}")
            fields = sorted({c.field for c in changes}, key=str.lower)
            self.history_field.blockSignals(True)
            self.history_field.clear()
            self.history_field.addItem(f"All fields ({len(fields)})", "")
            for name in fields:
                self.history_field.addItem(name, name)
            self.history_field.blockSignals(False)
            self._fill_history_table()
            self._log(f"{issue.get('key', key)}: {len(changes)} changes")

        self._log(f"Reading the history of {key}")
        self._run(lambda progress: fetch_history(client, key, progress), loaded)

    def _fill_history_table(self) -> None:
        field = self.history_field.currentData() or ""
        shown = [(i, c) for i, c in enumerate(self.history) if not field or c.field == field]
        table = self.history_table
        table.blockSignals(True)
        table.clearSelection()
        table.setRowCount(len(shown))
        for row, (index, change) in enumerate(reversed(shown)):  # newest first
            summary = change.summary()
            for col, text in enumerate([change.when_local, change.author, change.field, summary]):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, index)
                table.setItem(row, col, item)
            table.item(row, 3).setToolTip(summary)
        table.resizeColumnsToContents()
        table.blockSignals(False)
        if shown:
            table.selectRow(0)  # the latest change
        else:
            self._show_diff()

    def _selected_changes(self) -> list[Change]:
        rows = {index.row() for index in self.history_table.selectionModel().selectedRows()}
        return [
            self.history[self.history_table.item(r, 0).data(Qt.ItemDataRole.UserRole)]
            for r in sorted(rows)
        ]

    def _show_diff(self) -> None:
        if not self.history:
            self.diff_view.setHtml("<p><i>Load an issue to see its change history.</i></p>")
            return
        dark = self.palette().color(QPalette.ColorRole.Base).lightness() < 128
        self.diff_view.setHtml(
            changes_html(
                self._selected_changes(),
                side_by_side=self.diff_split.isChecked(),
                context=None if self.diff_all.isChecked() else CONTEXT_LINES,
                dark=dark,
            )
        )

    # --- plumbing ---------------------------------------------------------

    def _run(self, job, on_success) -> None:
        if self.worker and self.worker.isRunning():
            # Started from the previous job's success callback (preview ->
            # apply): that thread has emitted its result and is just exiting.
            self.worker.wait()
        self._set_busy(True)
        worker = self.worker = Worker(job, self)
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(on_success)
        worker.failed.connect(lambda msg: self._log(f"Error: {msg}"))
        # only the latest job's end clears the busy state
        worker.finished.connect(lambda: self._set_busy(False) if self.worker is worker else None)
        worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        if total <= 0:
            self.progress.setRange(0, 0)  # unknown total: busy indicator
            return
        self.progress.setRange(0, max(total, done))
        self.progress.setValue(done)

    def _set_busy(self, busy: bool) -> None:
        for button in (self.test_btn, self.export_btn, self.import_btn, self.history_btn):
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
