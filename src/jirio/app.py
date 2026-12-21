"""jirio desktop window.

One window, three jobs (Export, Import, History), with the connection in a
chip in the header, as in confluio. Export and Import keep their main action
in a footer that says what it will do; results show on the rows they belong
to, and everything is also written to the Activity panel.
"""

from __future__ import annotations

import html
import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QObject,
    QRunnable,
    QSettings,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    QUrl,
    QUrlQuery,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QGuiApplication,
    QKeySequence,
    QPalette,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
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
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import __version__, credentials, icons, theme
from .client import JiraClient, JiraError, normalise_site
from .exporter import (
    DEFAULT_FIELDS,
    csv_columns,
    fetch_issues,
    flatten,
    write_csv,
    write_json,
)
from .fieldpicker import FieldPickerDialog
from .fieldspec import is_passthrough, plan_fields, select, split_entry
from .history import CONTEXT_LINES, Change, changes_html, fetch_history, field_label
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
from .widgets import (
    ChipBox,
    ChoiceCard,
    ConnectionChip,
    CountButton,
    Segmented,
    button,
    card,
    divider,
    label,
    tile,
)

TOKEN_URL = "https://id.atlassian.com/manage-profile/security/api-tokens"
CONNECT, EXPORT, IMPORT, HISTORY = range(4)
PRIMARY_SHORTCUT = "Ctrl+Enter"  # runs the page's main action
OPEN_FILE = "Open file…"

# The import's own field ids, as Jira labels them
CARRY_NAMES = {
    "issuetype": "Issue Type",
    "description": "Description",
    "priority": "Priority",
    "labels": "Labels",
    "components": "Components",
    "duedate": "Due date",
}
RESULT_COLUMN = 4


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


class _LookupSignals(QObject):
    done = Signal(int, bool, object)


class _LookupJob(QRunnable):
    def __init__(self, serial: int, fn: Callable[[], Any], signals: _LookupSignals):
        super().__init__()
        self.serial, self.fn, self.signals = serial, fn, signals

    def run(self) -> None:
        try:
            value, ok = self.fn(), True
        except Exception as e:  # reported to the callback, which says why
            value, ok = (str(e) if isinstance(e, JiraError) else f"{type(e).__name__}: {e}"), False
        self.signals.done.emit(self.serial, ok, value)


class Lookups(QObject):
    """Quick reads beside the main job: the query's match count, the site's
    fields, the first issue. Only the latest answer of each kind is used, so
    typing doesn't queue up stale results."""

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(3)
        self.signals = _LookupSignals()
        self.signals.done.connect(self._done)
        self._serial = 0
        self._latest: dict[str, int] = {}
        self._callbacks: dict[int, tuple[str, Callable[[bool, Any], None]]] = {}

    def run(self, kind: str, fn: Callable[[], Any], callback: Callable[[bool, Any], None]):
        self._serial += 1
        self._latest[kind] = self._serial
        self._callbacks[self._serial] = (kind, callback)
        self.pool.start(_LookupJob(self._serial, fn, self.signals))

    def forget(self, kind: str) -> None:
        self._latest.pop(kind, None)

    def _done(self, serial: int, ok: bool, value: Any) -> None:
        kind, callback = self._callbacks.pop(serial, ("", None))
        if callback is not None and self._latest.get(kind) == serial:
            callback(ok, value)

    def stop(self) -> None:
        self._latest.clear()
        self.pool.clear()
        self.pool.waitForDone(5000)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("jirio")
        self.resize(1180, 820)
        self.setMinimumSize(820, 600)
        self.settings = QSettings("jirio", "jirio")
        self.worker: Worker | None = None
        self.rows: list[ImportRow] = []
        self.import_path = ""
        self.created_keys: dict[int, str] = {}  # import table row -> issue it created
        self.plans: list[UpdatePlan] = []  # the latest update preview, row by row
        self.known_fields: dict[str, list[dict]] = {}  # per site, fetched on connect
        self.history: list[Change] = []  # the loaded issue's changes, oldest first
        self.history_key = ""
        self.connection = "none"  # none, connecting, connected, failed
        self.me = ""
        self.confirming = ""  # "create" or "update" while the footer asks to confirm
        self.match_count: int | None = None
        self.sample: tuple[Any, dict | None] | None = None  # (plan, first issue)
        self.export_note = ("", "")  # the latest export's result: text, role
        self.saved_path = ""
        self.unseen = 0  # warnings and errors logged while Activity was hidden
        self.unseen_tone = ""
        self.lookups = Lookups(self)
        self._previous_view = EXPORT
        if self.settings.contains("presets"):
            self.presets = load_presets(self.settings.value("presets", ""))
        else:  # first run: start with the built-in formats (deletable like any other)
            self.presets = dict(DEFAULT_PRESETS)
            self.settings.setValue("presets", dump_presets(self.presets))

        root = QWidget(objectName="root")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header())
        self.stack = QStackedWidget()
        self.stack.addWidget(self._connect_view())
        self.stack.addWidget(self._export_view())
        self.stack.addWidget(self._import_view())
        self.stack.addWidget(self._history_view())
        self.activity = self._activity_panel()
        self.body = QSplitter(Qt.Orientation.Vertical)
        self.body.addWidget(self.stack)
        self.body.addWidget(self.activity)
        self.body.setChildrenCollapsible(False)
        self.body.setStretchFactor(0, 1)
        self.body.setSizes([640, 170])
        layout.addWidget(self.body, 1)
        self.footers = QStackedWidget()
        self.footers.addWidget(self._export_footer())
        self.footers.addWidget(self._import_footer())
        self.footers.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout.addWidget(self.footers)
        self.setCentralWidget(root)

        self._count_timer = QTimer(self, singleShot=True, interval=500)
        self._count_timer.timeout.connect(self._look_up_query)
        self._shortcuts()
        self._load_settings()
        self._on_mode_changed()
        self._fields_changed()
        self._show_sample()
        self._show_diff()
        self._start()

    # --- header -----------------------------------------------------------

    def _header(self) -> QFrame:
        bar = QFrame(objectName="header")
        row = QHBoxLayout(bar)
        row.setContentsMargins(20, 10, 20, 10)
        row.setSpacing(12)
        mark = QLabel()
        mark.setProperty("role", "logomark")
        mark.setFixedSize(28, 28)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icons.set_icon(mark, "logo", "on_accent", 18, 2.2)
        mark.setToolTip(f"jirio {__version__}")
        row.addWidget(mark)
        row.addWidget(label("jirio", "logo"))
        row.addSpacing(8)

        nav = QFrame()
        nav.setProperty("segmented", True)
        nav_row = QHBoxLayout(nav)
        nav_row.setContentsMargins(3, 3, 3, 3)
        nav_row.setSpacing(2)
        self.nav_export = CountButton("Export", "download")
        self.nav_import = CountButton("Import", "upload")
        self.nav_history = CountButton("History", "clock")
        self.nav = QButtonGroup(self)
        for view, nav_button in (
            (EXPORT, self.nav_export),
            (IMPORT, self.nav_import),
            (HISTORY, self.nav_history),
        ):
            nav_button.setCheckable(True)
            self.nav.addButton(nav_button, view)
            nav_row.addWidget(nav_button)
        self.nav_export.setChecked(True)
        self.nav.idClicked.connect(self._show_view)
        row.addWidget(nav)
        row.addStretch()

        self.activity_btn = CountButton("Activity", "activity", "ghost")
        self.activity_btn.setCheckable(True)
        self.activity_btn.setToolTip("Show what jirio has done (Ctrl+L)")
        self.activity_btn.toggled.connect(self._show_activity)
        row.addWidget(self.activity_btn)
        self.chip = ConnectionChip()
        self.chip.clicked.connect(lambda: self._show_view(CONNECT))
        row.addWidget(self.chip)
        return bar

    def _show_view(self, view: int) -> None:
        if view == CONNECT and self.stack.currentIndex() != CONNECT:
            self._previous_view = self.stack.currentIndex() or EXPORT
            self.connect_cancel.setVisible(self.connection == "connected")
        self.stack.setCurrentIndex(view)
        self.footers.setVisible(view in (EXPORT, IMPORT))
        if view in (EXPORT, IMPORT):
            self.footers.setCurrentIndex(0 if view == EXPORT else 1)
        if view != CONNECT:
            self.nav.button(view).setChecked(True)
        else:
            (self.site if not self.site.text() else self.token).setFocus()
        if view == HISTORY and not self.history:
            self.history_input.setFocus()

    def _shortcuts(self) -> None:
        bindings = [
            ("Ctrl+O", self.choose_import_file),
            ("Ctrl+Return", self._primary_action),
            (PRIMARY_SHORTCUT, self._primary_action),
            ("Ctrl+1", lambda: self._show_view(EXPORT)),
            ("Ctrl+2", lambda: self._show_view(IMPORT)),
            ("Ctrl+3", lambda: self._show_view(HISTORY)),
            ("Ctrl+L", self.activity_btn.toggle),
            ("Escape", self._cancel_confirm),
        ]
        for keys, slot in bindings:
            QShortcut(QKeySequence(keys), self, activated=slot)

    def _primary_action(self) -> None:
        target = {
            CONNECT: self.connect_btn,
            EXPORT: self.export_btn,
            IMPORT: self.import_btn,
            HISTORY: self.history_btn,
        }[self.stack.currentIndex()]
        if target.isEnabled() and target.isVisible():
            target.click()

    # --- connection -------------------------------------------------------

    def _connect_view(self) -> QWidget:
        scroll = QScrollArea(widgetResizable=True)
        view = QWidget(objectName="view")
        scroll.setWidget(view)
        outer = QHBoxLayout(view)
        outer.setContentsMargins(24, 48, 24, 24)
        outer.setSpacing(32)
        outer.addStretch()

        box = card()
        box.setMaximumWidth(520)
        box.setMinimumWidth(400)
        form = QVBoxLayout(box)
        form.setContentsMargins(32, 30, 32, 30)
        form.setSpacing(6)
        form.addWidget(label("Connect to Jira Cloud", "h1"))
        form.addWidget(
            label(
                "With your email and an API token. The same token works for confluio.",
                "muted",
                True,
            )
        )
        form.addSpacing(14)

        self.site = QLineEdit(placeholderText="your-company.atlassian.net")
        self.email = QLineEdit(placeholderText="you@example.com")
        self.token = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Paste your API token")
        self.token_eye = QAction(self)
        self.token_eye.setCheckable(True)
        self.token_eye.setToolTip("Show the token")
        self.token_eye.toggled.connect(self._show_token)
        self.token.addAction(self.token_eye, QLineEdit.ActionPosition.TrailingPosition)
        self._paint_token_eye()

        form.addWidget(self._field_label("Site", self.site))
        form.addWidget(self.site)
        form.addWidget(label("The address you open Jira at. An issue link works too.", "muted"))
        form.addSpacing(12)
        form.addWidget(self._field_label("Email", self.email))
        form.addWidget(self.email)
        form.addSpacing(12)
        token_head = QHBoxLayout()
        token_head.addWidget(self._field_label("API token", self.token))
        token_head.addStretch()
        create = button("Create a token", "link", "external")
        create.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        create.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(TOKEN_URL)))
        token_head.addWidget(create)
        form.addLayout(token_head)
        form.addWidget(self.token)
        form.addWidget(label("A password for apps. jirio sends it only to your site.", "muted"))
        form.addSpacing(14)
        self.remember = QCheckBox(f"Remember the token in {_keychain()}")
        form.addWidget(self.remember)
        remember_help = label(
            "Never in a settings file. Untick to paste it each time jirio opens.", "muted", True
        )
        remember_help.setContentsMargins(26, 0, 0, 0)
        form.addWidget(remember_help)
        form.addSpacing(14)
        self.connect_status = label("", "error", True)
        self.connect_status.hide()
        form.addWidget(self.connect_status)
        actions = QHBoxLayout()
        self.connect_cancel = button("Back", "secondary")
        self.connect_cancel.clicked.connect(lambda: self._show_view(self._previous_view))
        self.connect_cancel.hide()
        self.connect_btn = button("Connect", "primary")
        self.connect_btn.setMinimumHeight(42)
        self.connect_btn.clicked.connect(lambda: self.sign_in())
        actions.addWidget(self.connect_cancel)
        actions.addWidget(self.connect_btn, 1)
        form.addSpacing(4)
        form.addLayout(actions)
        for field in (self.site, self.email, self.token):
            field.returnPressed.connect(lambda: self.sign_in())
        outer.addWidget(box, 0, Qt.AlignmentFlag.AlignTop)

        aside = QVBoxLayout()
        aside.setSpacing(18)
        aside.addSpacing(8)
        aside.addWidget(label("ONCE YOU'RE CONNECTED", "overline"))
        for icon, tone, title, text in (
            (
                "download",
                "accent",
                "Export issues",
                "Any JQL query, to CSV for Excel or JSON that keeps everything. Save the "
                "fields you use as a format.",
            ),
            (
                "refresh",
                "neutral",
                "Edit in Excel and send back",
                "Import the file to create issues in another project, or to update the ones "
                "it came from. You see every change before it's sent.",
            ),
            (
                "clock",
                "neutral",
                "Read an issue's history",
                "Who changed what, and when, with the changed words highlighted, even in tables.",
            ),
        ):
            item = QHBoxLayout()
            item.setSpacing(12)
            item.addWidget(tile(icon, tone, 36), 0, Qt.AlignmentFlag.AlignTop)
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addWidget(label(title, "strong"))
            words.addWidget(label(text, "secondary", True))
            item.addLayout(words, 1)
            aside.addLayout(item)
        aside.addStretch()
        side = QWidget()
        side.setLayout(aside)
        side.setMaximumWidth(340)
        side.setMinimumWidth(240)
        outer.addWidget(side, 0, Qt.AlignmentFlag.AlignTop)
        outer.addStretch()
        return scroll

    def _field_label(self, text: str, buddy: QWidget) -> QLabel:
        widget = label(text, "field")
        widget.setBuddy(buddy)
        buddy.setAccessibleName(text)
        return widget

    def _show_token(self, on: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
        self.token.setEchoMode(mode)
        self.token_eye.setToolTip("Hide the token" if on else "Show the token")
        self._paint_token_eye()

    def _paint_token_eye(self) -> None:
        name = "eye-off" if self.token_eye.isChecked() else "eye"
        self.token_eye.setIcon(icons.icon(name, theme.color("muted")))

    def _load_settings(self) -> None:
        self.site.setText(self.settings.value("site", ""))
        self.email.setText(self.settings.value("email", ""))
        self.jql.setPlainText(self.settings.value("jql", "project = ABC ORDER BY key"))
        self.fields.setText(self.settings.value("fields", ", ".join(DEFAULT_FIELDS)))
        self.project.setText(self.settings.value("project", ""))
        csv_out = self.settings.value("format", "json") == "csv"
        (self.fmt_csv if csv_out else self.fmt_json).setChecked(True)
        remember = self.settings.value("remember", False, type=bool)
        self.remember.setChecked(remember)
        if remember and self.site.text() and self.email.text():
            self.token.setText(credentials.load_token(self._site(), self.email.text().strip()))
        if self.settings.value("activity", False, type=bool):
            self.activity_btn.setChecked(True)
        else:
            self.activity.hide()
        geometry = self.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

    def _save_settings(self) -> None:
        self.settings.setValue("site", self.site.text().strip())
        self.settings.setValue("email", self.email.text().strip())
        self.settings.setValue("jql", self.jql.toPlainText())
        self.settings.setValue("fields", self.fields.text())
        self.settings.setValue("project", self.project.text().strip())
        self.settings.setValue("format", "csv" if self.fmt_csv.isChecked() else "json")
        self.settings.setValue("remember", self.remember.isChecked())
        self.settings.setValue("activity", self.activity_btn.isChecked())
        self.settings.setValue("geometry", self.saveGeometry())
        site, email = self._site(), self.email.text().strip()
        if site and email:
            if self.remember.isChecked() and self.token.text():
                if not credentials.save_token(site, email, self.token.text()):
                    self._log("Couldn't save the token: no system keychain available", "warn")
            elif not self.remember.isChecked():
                credentials.forget_token(site, email)

    def _site(self) -> str:
        try:
            return normalise_site(self.site.text())
        except ValueError:
            return ""

    def _host(self) -> str:
        return self._site().split("://", 1)[-1] or "Jira"

    def _has_credentials(self) -> bool:
        return bool(self.site.text().strip() and self.email.text().strip() and self.token.text())

    def _client(self) -> JiraClient | None:
        """A client for the connection as entered, or None (after showing the
        connection form) if it isn't complete."""
        if not self._has_credentials():
            self._show_view(CONNECT)
            self._connect_message("Enter the site, email and API token first.")
            return None
        try:
            return JiraClient(self.site.text(), self.email.text().strip(), self.token.text())
        except ValueError as e:
            self._show_view(CONNECT)
            self._connect_message(str(e))
            return None

    def _quick_client(self) -> JiraClient | None:
        """A client of its own for a lookup (a session isn't shared between
        threads), or None when not connected."""
        if self.connection != "connected":
            return None
        try:
            return JiraClient(self.site.text(), self.email.text().strip(), self.token.text())
        except ValueError:
            return None

    def _start(self) -> None:
        """Connect with the remembered details, or ask for them."""
        self._set_connection("none")
        if self._has_credentials():
            self._show_view(EXPORT)
            self.sign_in(quiet=True)
        else:
            self._show_view(CONNECT)

    def sign_in(self, quiet: bool = False) -> None:
        if not self._has_credentials():
            missing = [
                name
                for name, field in (
                    ("site", self.site),
                    ("email", self.email),
                    ("token", self.token),
                )
                if not field.text().strip()
            ]
            self._connect_message(f"Enter the {_join(missing)} first.")
            return
        try:
            client = JiraClient(self.site.text(), self.email.text().strip(), self.token.text())
        except ValueError as e:
            self._connect_message(str(e))
            return
        self._save_settings()
        self._set_connection("connecting")
        self.connect_status.hide()

        def connected(me: dict) -> None:
            self.me = me.get("displayName") or ""
            self._set_connection("connected")
            self._log(f"Connected to {client.base} as {self.me or 'you'}", "ok")
            if self.stack.currentIndex() == CONNECT:
                self._show_view(self._previous_view)
            self._look_up_fields()
            self._look_up_query()

        def failed(message: str) -> None:
            self._set_connection("failed")
            self._show_view(CONNECT)
            self._connect_message(message)

        self._run(lambda _: client.myself(), connected, failed, quiet=quiet)

    def test_connection(self) -> None:  # the old name, kept for callers
        self.sign_in()

    def _connect_message(self, message: str) -> None:
        self.connect_status.setText(message)
        self.connect_status.setVisible(bool(message))

    def _set_connection(self, state: str) -> None:
        self.connection = state
        host = self._host() if self._site() else ""
        if state == "connected":
            self.chip.set_state("success", host, self.me, "Connected. Change the connection")
        elif state == "connecting":
            self.chip.set_state("warning", "Connecting…", "", host)
        elif state == "failed":
            self.chip.set_state("danger", "Can't connect", "", "Check the connection")
        else:
            self.chip.set_state("", "Not connected", "", "Connect to Jira")
        if state != "connected":
            self.match_count, self.sample = None, None
            self._show_sample()
        self._refresh_export()
        self._refresh_import()

    # --- export -----------------------------------------------------------

    def _export_view(self) -> QWidget:
        scroll = QScrollArea(widgetResizable=True)
        view = QWidget(objectName="view")
        scroll.setWidget(view)
        outer = QHBoxLayout(view)
        outer.setContentsMargins(20, 20, 20, 12)
        outer.setSpacing(20)
        left = QVBoxLayout()
        left.setSpacing(16)
        left.addWidget(self._query_card())
        left.addWidget(self._fields_card())
        left.addWidget(self._format_card())
        left.addStretch()
        outer.addLayout(left, 3)
        outer.addWidget(self._sample_card(), 2)
        return scroll

    def _query_card(self) -> QFrame:
        box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 16)
        col.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(label("Which issues", "h2"))
        head.addWidget(label("Any JQL. jirio counts the matches as you type.", "muted"))
        head.addStretch()
        col.addLayout(head)
        self.jql = QPlainTextEdit(objectName="jql")
        self.jql.setFont(theme.mono_font(0))
        self.jql.setFixedHeight(72)
        self.jql.setAccessibleName("JQL query")
        self.jql.setTabChangesFocus(True)
        self.jql.textChanged.connect(self._jql_changed)
        col.addWidget(self.jql)
        status = QHBoxLayout()
        status.setSpacing(12)
        self.jql_status = label("", "muted", True)
        self.jql_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status.addWidget(self.jql_status, 1)
        self.open_search_btn = button("See them in Jira", "link", "external")
        self.open_search_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.open_search_btn.clicked.connect(self._open_search)
        status.addWidget(self.open_search_btn)
        col.addLayout(status)
        return box

    def _fields_card(self) -> QFrame:
        box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(16, 14, 16, 14)
        head.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.fields_title = label("Fields", "h2")
        self.fields_title.setTextFormat(Qt.TextFormat.RichText)
        words.addWidget(self.fields_title)
        words.addWidget(label("Written in this order: it's the CSV column order.", "muted", True))
        head.addLayout(words, 1)
        choose = button("Choose fields…", "secondary", "plus")
        choose.setToolTip("Browse the fields on your Jira site, and set their order")
        choose.clicked.connect(self.choose_fields)
        head.addWidget(choose, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(head)
        col.addWidget(divider())

        formats = QHBoxLayout()
        formats.setContentsMargins(16, 10, 16, 10)
        formats.setSpacing(10)
        formats_label = label("Saved formats", "field")
        formats_label.setContentsMargins(0, 8, 0, 0)  # level with the first row of chips
        formats.addWidget(formats_label, 0, Qt.AlignmentFlag.AlignTop)
        chips = self.preset_chips = ChipBox()
        chips.setAccessibleName("Saved formats")
        self.preset_group = QButtonGroup(self)
        self.preset_group.setExclusive(False)  # a format is unpicked once the fields differ
        self.preset_group.buttonClicked.connect(lambda b: self.apply_preset(b.property("preset")))
        formats.addWidget(chips, 1)
        self.save_preset_btn = button("Save as format…", "ghost")
        self.save_preset_btn.clicked.connect(self.save_preset)
        self.delete_preset_btn = button("Delete", "ghost")
        self.delete_preset_btn.clicked.connect(self.delete_preset)
        formats.addWidget(self.save_preset_btn, 0, Qt.AlignmentFlag.AlignTop)
        formats.addWidget(self.delete_preset_btn, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(formats)
        col.addWidget(divider())

        body = QVBoxLayout()
        body.setContentsMargins(16, 12, 16, 14)
        body.setSpacing(10)
        self.field_chips = ChipBox()
        self.field_chips.setAccessibleName("Fields to export, in order")
        body.addWidget(self.field_chips)
        body.addSpacing(2)
        self.left_out = label("", "warning", True)
        self.left_out.hide()
        body.addWidget(self.left_out)
        self.fields = QLineEdit()
        self.fields.setAccessibleName("Fields, as text")
        self.fields.setToolTip(
            "Comma-separated field ids or names, e.g. summary, status, Story Points.\n"
            "parent.summary reads a linked issue's field; Epic=parent.summary names "
            "the CSV column.\n*all exports every field (JSON is best for that)."
        )
        self.fields.hide()
        self.fields.textChanged.connect(self._fields_changed)
        body.addWidget(self.fields)
        edit_row = QHBoxLayout()
        self.edit_fields_btn = button("Edit as text", "link")
        self.edit_fields_btn.setCheckable(True)
        self.edit_fields_btn.toggled.connect(self._edit_fields_as_text)
        edit_row.addWidget(self.edit_fields_btn)
        edit_row.addStretch()
        body.addLayout(edit_row)
        col.addLayout(body)
        self._refresh_presets()
        return box

    def _format_card(self) -> QFrame:
        box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 16)
        col.setSpacing(10)
        col.addWidget(label("File type", "h2"))
        row = QHBoxLayout()
        row.setSpacing(12)
        csv_card = ChoiceCard(
            "CSV",
            "Opens in Excel. Rich text becomes plain text. Edit it and import it back to update.",
        )
        json_card = ChoiceCard(
            "JSON",
            "Lossless: formatting, people and sprints kept. Best for moving issues between sites.",
        )
        self.fmt_csv, self.fmt_json = csv_card.radio, json_card.radio
        group = QButtonGroup(box)
        group.addButton(self.fmt_csv)
        group.addButton(self.fmt_json)
        self.fmt_json.setChecked(True)
        self.fmt_csv.toggled.connect(self._format_changed)
        row.addWidget(csv_card, 1)
        row.addWidget(json_card, 1)
        col.addLayout(row)
        return box

    def _sample_card(self) -> QFrame:
        box = card()
        box.setMinimumWidth(320)
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QVBoxLayout()
        head.setContentsMargins(16, 14, 16, 12)
        head.setSpacing(2)
        head.addWidget(label("The first issue, as it will be written", "h2"))
        self.sample_meta = label("", "muted", True)
        head.addWidget(self.sample_meta)
        col.addLayout(head)
        col.addWidget(divider())
        self.sample_stack = QStackedWidget()
        self.sample_empty = label("", "muted", True)
        self.sample_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sample_empty.setContentsMargins(24, 32, 24, 32)
        self.sample_table = QTableWidget(0, 2)
        self.sample_table.setHorizontalHeaderLabels(["Column", "Value"])
        self.sample_table.verticalHeader().setVisible(False)
        self.sample_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.sample_table.horizontalHeader().setStretchLastSection(True)
        self.sample_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.sample_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.sample_table.setShowGrid(False)
        self.sample_table.setWordWrap(False)
        self.sample_json = QPlainTextEdit(readOnly=True, objectName="storage")
        self.sample_json.setFont(theme.mono_font())
        for widget in (self.sample_empty, self.sample_table, self.sample_json):
            self.sample_stack.addWidget(widget)
        col.addWidget(self.sample_stack, 1)
        return box

    def _export_footer(self) -> QFrame:
        bar = QFrame(objectName="footer")
        row = QHBoxLayout(bar)
        row.setContentsMargins(24, 12, 24, 12)
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.export_summary = label("", "strong", True)
        self.export_detail = label("", "muted", True)
        words.addStretch()
        words.addWidget(self.export_summary)
        words.addWidget(self.export_detail)
        words.addStretch()
        row.addLayout(words, 1)
        self.export_progress = QProgressBar(textVisible=False)
        self.export_progress.setFixedWidth(200)
        self.export_progress.hide()
        row.addWidget(self.export_progress)
        self.open_folder_btn = button("Show in folder", "ghost", "folder")
        self.open_folder_btn.clicked.connect(self._open_saved_folder)
        self.open_folder_btn.hide()
        row.addWidget(self.open_folder_btn)
        self.export_btn = button("Export…", "primary")
        self.export_btn.setToolTip(PRIMARY_SHORTCUT)
        self.export_btn.clicked.connect(self.export)
        row.addWidget(self.export_btn)
        return bar

    # what the export will do

    def _requested(self) -> list[str]:
        return [f.strip() for f in self.fields.text().split(",") if f.strip()] or DEFAULT_FIELDS

    def _known(self) -> list[dict] | None:
        site = self._site()
        return self.known_fields.get(site) if site else None

    def _jql_changed(self) -> None:
        self.match_count = None
        self.export_note = ("", "")
        self._count_timer.start()
        self._refresh_export()

    def _fields_changed(self) -> None:
        self._sync_preset_chips()
        self._show_field_chips()
        self.export_note = ("", "")
        if self.sample is not None:
            self._count_timer.start()  # the first issue again, with these fields
        self._refresh_export()

    def _format_changed(self) -> None:
        self._sync_preset_chips()
        self.export_note = ("", "")
        self._show_sample()
        self._refresh_export()

    def _edit_fields_as_text(self, on: bool) -> None:
        self.fields.setVisible(on)
        self.edit_fields_btn.setText("Done" if on else "Edit as text")
        if on:
            self.fields.setFocus()

    def _field_name(self, entry: str) -> tuple[str, str]:
        """How a field entry reads on its chip: a name, and the path it
        reads (for a labelled or dotted entry) or ''."""
        name, token = split_entry(entry)
        if name:
            return name, token
        if "." in token or is_passthrough(token):
            return token, ""
        for field in self._known() or []:
            if (
                token in (field["id"], field.get("key"))
                or token.lower() == str(field.get("name") or "").lower()
            ):
                return field.get("name") or token, ""
        return token, ""

    def _show_field_chips(self) -> None:
        self.field_chips.clear()
        entries = self._requested()
        muted = theme.color("muted")
        for i, entry in enumerate(entries, 1):
            name, path = self._field_name(entry)
            text = f'<span style="color:{muted}">{i}</span>&nbsp; {html.escape(name)}'
            if path:
                text += f'&nbsp; <span style="color:{muted}">{html.escape(path)}</span>'
            chip = QLabel(text)
            chip.setProperty("chip", "field")
            chip.setTextFormat(Qt.TextFormat.RichText)
            chip.setToolTip(entry)
            self.field_chips.add(chip)
        self.fields_title.setText(
            f'Fields <span style="color:{muted}; font-weight:500">{len(entries)}</span>'
        )
        known = self._known()
        skipped = plan_fields(entries, known).skipped if known else []
        self.left_out.setText(_left_out(skipped))
        self.left_out.setVisible(bool(skipped))

    def _refresh_export(self) -> None:
        if not hasattr(self, "export_btn"):
            return  # still building the window
        jql = self.jql.toPlainText().strip()
        fmt = "CSV" if self.fmt_csv.isChecked() else "JSON"
        n = self.match_count
        fields = len(self._requested())
        busy = self._busy()

        # the query's status line
        status, role = self._query_status(jql, n)
        self.jql_status.setText(status)
        theme.set_prop(self.jql_status, "role", role)
        self.open_search_btn.setVisible(bool(jql) and bool(self._site()))

        # the footer
        issues = _count(n, "issue") if isinstance(n, int) else "the matching issues"
        preset = self._current_preset()
        if not jql:
            summary, detail = "Enter a JQL query to export", "Which issues to export, on the left."
        else:
            summary = f"Export {issues} as {fmt}, {_count(fields, 'field')} each"
            detail = (f"{preset} format. " if preset else "") + "You'll choose where to save it."
        note, note_role = self.export_note
        self._footer(self.export_summary, summary)
        self._footer(self.export_detail, note or detail, note_role or "muted")
        self.open_folder_btn.setVisible(bool(note) and note_role == "success")
        self.export_btn.setText(f"Export {issues}…" if isinstance(n, int) else "Export…")
        self.export_btn.setEnabled(bool(jql) and n != 0 and not busy)

    def _query_status(self, jql: str, n) -> tuple[str, str]:
        """The query's status line and its role."""
        if not jql:
            return "Enter a query, such as project = ABC ORDER BY key.", "muted"
        if self.connection != "connected":
            return "jirio counts the matches once it's connected.", "muted"
        if isinstance(n, int):
            if n == 0:
                return "No issues match this query.", "warning"
            return f"{_count(n, 'issue')} match" + ("es" if n == 1 else ""), "success"
        if self.jql_status.property("role") == "error":
            return self.jql_status.text(), "error"
        return "Counting…", "muted"

    def _look_up_query(self) -> None:
        """Count the query's matches, then read its first issue."""
        jql = self.jql.toPlainText().strip()
        client = self._quick_client()
        if not jql or client is None:
            return
        requested = self._requested()
        known = self._known()

        def counted(ok: bool, value) -> None:
            self._show_count(ok, value)
            if ok and value:
                self.lookups.run("sample", first_issue, sampled)
            else:
                self.sample = None
                self._show_sample()

        def first_issue():
            plan = plan_fields(requested, known if known is not None else client.fields())
            issue = next(iter(client.search(jql, plan.request, page_size=1)), None)
            if issue is not None:
                issue = {"key": issue["key"], "fields": issue.get("fields", {})}
            return plan, issue

        def sampled(ok: bool, value) -> None:
            self.sample = value if ok else None
            self._show_sample(None if ok else value)

        self.jql_status.setText("Counting…")
        theme.set_prop(self.jql_status, "role", "muted")
        self.lookups.run("count", lambda: client.count(jql), counted)

    def _show_count(self, ok: bool, value) -> None:
        """The query's match count, or why it couldn't be counted."""
        if ok:
            self.match_count = int(value)
        else:
            self.match_count = None
            self.jql_status.setText(value)
            theme.set_prop(self.jql_status, "role", "error")
        self._refresh_export()

    def _look_up_fields(self) -> None:
        client, site = self._quick_client(), self._site()
        if client is None or site in self.known_fields:
            return

        def loaded(ok: bool, value) -> None:
            if ok:
                self.known_fields[site] = value
                self._show_field_chips()

        self.lookups.run("fields", client.fields, loaded)

    def _show_sample(self, problem: str | None = None) -> None:
        if self.sample is None or self.sample[1] is None:
            if problem:
                text = f"Couldn't read the first issue: {problem}"
            elif self.connection != "connected":
                text = "Connect to see the first issue as it will be written."
            elif self.match_count == 0:
                text = "No issues match the query."
            else:
                text = "The first matching issue shows here, to check the fields."
            self.sample_empty.setText(text)
            self.sample_meta.setText("")
            self.sample_stack.setCurrentWidget(self.sample_empty)
            return
        plan, issue = self.sample
        self.sample_meta.setText(f"{issue['key']} · to check the fields before you export")
        if self.fmt_csv.isChecked():
            columns = csv_columns(plan, [issue])
            rows = [("key", issue["key"])] + [
                (c.label, flatten(select(issue["fields"].get(c.root), c.path))) for c in columns
            ]
            table = self.sample_table
            table.setRowCount(len(rows))
            muted = QColor(theme.color("muted"))
            for i, (name, value) in enumerate(rows):
                one_line = " ".join(value.split())
                name_item = QTableWidgetItem(name)
                name_item.setForeground(QColor(theme.color("text2")))
                value_item = QTableWidgetItem(one_line[:200] or "empty")
                value_item.setToolTip(value[:2000])
                if not one_line:
                    value_item.setForeground(muted)
                table.setItem(i, 0, name_item)
                table.setItem(i, 1, value_item)
            self.sample_stack.setCurrentWidget(table)
        else:
            text = json.dumps(issue, indent=2, ensure_ascii=False)
            self.sample_json.setPlainText(text[:20000])
            self.sample_stack.setCurrentWidget(self.sample_json)

    def _open_search(self) -> None:
        site = self._site()
        if site:
            url = QUrl(f"{site}/issues/")
            url.setQuery(QUrlQuery([("jql", self.jql.toPlainText().strip())]))
            QDesktopServices.openUrl(url)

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

    # saved formats

    def _refresh_presets(self, select_name: str = "") -> None:
        self.preset_chips.clear()
        for chip in self.preset_group.buttons():
            self.preset_group.removeButton(chip)
        for name in sorted(self.presets, key=str.lower):
            preset = self.presets[name]
            chip = QPushButton(f"{name}  ·  {preset.format.upper()}")
            chip.setProperty("kind", "pick")
            chip.setProperty("preset", name)
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(", ".join(preset.fields))
            self.preset_group.addButton(chip)
            self.preset_chips.add(chip)
        if not self.presets:
            self.preset_chips.add(label("None yet. Save the fields below as one.", "muted"))
        if select_name:
            self.apply_preset(select_name)
        self._sync_preset_chips()

    def _current_preset(self) -> str:
        """The saved format the fields and file type match, or ''."""
        fields = self._requested()
        fmt = "csv" if self.fmt_csv.isChecked() else "json"
        for name, preset in sorted(self.presets.items()):
            if preset.fields == fields and preset.format == fmt:
                return name
        return ""

    def _sync_preset_chips(self) -> None:
        if not hasattr(self, "fmt_csv"):
            return
        current = self._current_preset()
        for chip in self.preset_group.buttons():
            chip.setChecked(chip.property("preset") == current)
        self.delete_preset_btn.setEnabled(bool(current))

    def apply_preset(self, name: str = "") -> None:
        preset = self.presets.get(name or "")
        if preset:
            (self.fmt_csv if preset.format == "csv" else self.fmt_json).setChecked(True)
            self.fields.setText(", ".join(preset.fields))
        self._sync_preset_chips()

    def save_preset(self) -> None:
        fields = [f.strip() for f in self.fields.text().split(",") if f.strip()]
        if not fields:
            self._log("Choose some fields before saving a format.", "warn")
            return
        name, ok = QInputDialog.getText(
            self, "Save export format", "Name:", text=self._current_preset()
        )
        name = name.strip()
        if not ok or not name:
            return
        if name in self.presets and name != self._current_preset():
            answer = QMessageBox.question(self, "jirio", f"Replace the saved format '{name}'?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        fmt = "csv" if self.fmt_csv.isChecked() else "json"
        self.presets[name] = ExportPreset(fields, fmt)
        self.settings.setValue("presets", dump_presets(self.presets))
        self._refresh_presets()
        self._log(f"Saved export format '{name}' ({len(fields)} fields, {fmt.upper()})", "ok")

    def delete_preset(self) -> None:
        name = self._current_preset()
        if not name:
            return
        answer = QMessageBox.question(self, "jirio", f"Delete the saved format '{name}'?")
        if answer == QMessageBox.StandardButton.Yes:
            del self.presets[name]
            self.settings.setValue("presets", dump_presets(self.presets))
            self._refresh_presets()

    # exporting

    def export(self) -> None:
        jql = self.jql.toPlainText().strip()
        if not jql:
            self.jql.setFocus()
            return
        client = self._client()
        if not client:
            return
        csv_out = self.fmt_csv.isChecked()
        ext = "csv" if csv_out else "json"
        start = Path(self.settings.value("export_dir", "") or Path.home()) / f"jira-export.{ext}"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export to", str(start), f"{ext.upper()} (*.{ext})"
        )
        if not path:
            return
        self.settings.setValue("export_dir", str(Path(path).parent))
        self._save_settings()
        requested = self._requested()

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
                self._log("Left out: " + "; ".join(skipped), "warn")
            self._log(f"Exported {_count(count, 'issue')} to {path}", "ok")
            self.saved_path = path
            self.export_note = (f"Saved {_count(count, 'issue')} to {Path(path).name}.", "success")
            self._refresh_export()

        def failed(message: str) -> None:
            self.export_note = (f"Not exported: {message}", "error")
            self._refresh_export()

        self.export_note = ("", "")
        self._log(f"Exporting: {jql}")
        self._run(job, done, failed)

    def _open_saved_folder(self) -> None:
        if self.saved_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self.saved_path).parent)))

    # --- import -----------------------------------------------------------

    def _import_view(self) -> QWidget:
        view = QWidget(objectName="view")
        outer = QVBoxLayout(view)
        outer.setContentsMargins(20, 16, 20, 12)
        outer.setSpacing(16)

        top = QHBoxLayout()
        top.setSpacing(16)
        file_box = card()
        file_row = QHBoxLayout(file_box)
        file_row.setContentsMargins(12, 10, 12, 10)
        file_row.setSpacing(12)
        self.file_tile = tile("sheet", "neutral", 36)
        file_row.addWidget(self.file_tile)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.file_name = label("No file open", "strong")
        self.file_meta = label("A jirio .json or .csv export. Ctrl+O", "muted")
        words.addWidget(self.file_name)
        words.addWidget(self.file_meta)
        file_row.addLayout(words, 1)
        self.open_file_btn = button(OPEN_FILE, "secondary", "file")
        self.open_file_btn.clicked.connect(self.choose_import_file)
        file_row.addWidget(self.open_file_btn)
        top.addWidget(file_box, 1)

        mode_col = QVBoxLayout()
        mode_col.setSpacing(5)
        mode_col.addWidget(label("With these issues", "field"))
        self.mode = Segmented(
            ["Create new issues", "Update the issues they came from"], "With these issues"
        )
        self.mode_create, self.mode_update = self.mode.buttons
        self.mode.changed.connect(lambda _: self._on_mode_changed())
        mode_col.addWidget(self.mode)
        top.addLayout(mode_col)
        outer.addLayout(top)

        main = QHBoxLayout()
        main.setSpacing(20)
        main.addWidget(self._issues_card(), 3)
        side = QVBoxLayout()
        side.setContentsMargins(0, 0, 10, 0)
        side.setSpacing(16)
        side.addWidget(self._destination_card())
        side.addWidget(self._carry_card())
        side.addWidget(self._update_card())
        side.addWidget(self._label_card())
        side.addStretch()
        side_box = QWidget()
        side_box.setLayout(side)
        side_box.setMinimumWidth(300)
        side_box.setMaximumWidth(420)
        side_scroll = QScrollArea(widgetResizable=True)
        side_scroll.setWidget(side_box)
        side_scroll.setMinimumWidth(316)
        side_scroll.setMaximumWidth(436)
        main.addWidget(side_scroll, 2)
        outer.addLayout(main, 1)
        return view

    def _issues_card(self) -> QFrame:
        box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QVBoxLayout()
        head.setContentsMargins(16, 14, 16, 12)
        head.setSpacing(2)
        self.issues_title = label("Issues", "h2")
        self.issues_title.setTextFormat(Qt.TextFormat.RichText)
        self.issues_hint = label("", "muted", True)
        head.addWidget(self.issues_title)
        head.addWidget(self.issues_hint)
        col.addLayout(head)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Issue", "Summary", "Type", "Priority", "Result"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(RESULT_COLUMN, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.setWordWrap(True)
        self.table.cellDoubleClicked.connect(lambda row, _col: self.open_row_history(row))
        col.addWidget(self.table, 1)
        self.table_empty = label(
            "Open a jirio export: each row shows here, then what happened to it.", "muted", True
        )
        self.table_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_empty.setContentsMargins(24, 40, 24, 40)
        col.addWidget(self.table_empty)
        return box

    def _destination_card(self) -> QFrame:
        self.dest_card = box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 16)
        col.setSpacing(5)
        col.addWidget(label("Where they go", "h2"))
        col.addSpacing(6)
        self.project = QLineEdit(placeholderText="Project key, e.g. ABC")
        col.addWidget(self._field_label("Project", self.project))
        col.addWidget(self.project)
        col.addWidget(label("Each row becomes a new issue there, in batches of 50.", "muted", True))
        self.project.textChanged.connect(self._refresh_import)
        return box

    def _carry_card(self) -> QFrame:
        self.carry_card = box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 14)
        col.setSpacing(6)
        col.addWidget(label("Columns to copy", "h2"))
        col.addWidget(
            label(
                "Summary always comes. Each other column fills the field it names.", "muted", True
            )
        )
        col.addSpacing(4)
        self.carry: dict[str, QCheckBox] = {}
        self.carry_row = QVBoxLayout()  # kept by name: the standard fields
        self.carry_row.setSpacing(6)
        for name in IMPORTABLE_FIELDS:
            box_ = QCheckBox(CARRY_NAMES.get(name, name))
            box_.setChecked(True)
            self.carry[name] = box_
            self.carry_row.addWidget(box_)
        col.addLayout(self.carry_row)
        col.addSpacing(6)
        self.other_title = label("Other columns in the file", "field")
        col.addWidget(self.other_title)
        self.other_fields = self._column_list(
            "Each ticked column that names a field on the project's create screen is copied: "
            "parent, fix versions, custom fields…"
        )
        col.addWidget(self.other_fields)
        self.other_hint = label(
            "Status, people and dates start unticked: they can't be set on create, or refer "
            "to the source site.",
            "muted",
            True,
        )
        col.addWidget(self.other_hint)
        return box

    def _update_card(self) -> QFrame:
        self.update_card = box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 14)
        col.setSpacing(6)
        col.addWidget(label("Columns to update", "h2"))
        col.addWidget(
            label(
                "Matched on the key column. A blank cell leaves its field alone; status moves "
                "the issue through its workflow, after the edits.",
                "muted",
                True,
            )
        )
        col.addSpacing(4)
        self.update_columns = self._column_list("Each ticked column that names a field updates it")
        self.update_columns.itemChanged.connect(lambda _: self._plans_stale())
        col.addWidget(self.update_columns)
        col.addWidget(
            label(
                "Issue type can't change here: Jira needs a move for that. Issues stay in "
                "their projects.",
                "muted",
                True,
            )
        )
        return box

    def _label_card(self) -> QFrame:
        box = card()
        col = QVBoxLayout(box)
        col.setContentsMargins(16, 14, 16, 16)
        col.setSpacing(5)
        self.extra_label = QLineEdit(placeholderText="optional, e.g. imported-2026-12")
        self.extra_label_title = self._field_label("Label every new issue", self.extra_label)
        self.extra_label_help = label("", "muted", True)
        col.addWidget(self.extra_label_title)
        col.addWidget(self.extra_label)
        col.addWidget(self.extra_label_help)
        self.extra_label.textChanged.connect(self._refresh_import)
        return box

    def _import_footer(self) -> QFrame:
        bar = QFrame(objectName="footer")
        row = QHBoxLayout(bar)
        row.setContentsMargins(24, 12, 24, 12)
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.import_summary = label("", "strong", True)
        self.import_detail = label("", "muted", True)
        words.addStretch()
        words.addWidget(self.import_summary)
        words.addWidget(self.import_detail)
        words.addStretch()
        row.addLayout(words, 1)
        self.import_progress = QProgressBar(textVisible=False)
        self.import_progress.setFixedWidth(200)
        self.import_progress.hide()
        row.addWidget(self.import_progress)
        self.import_back = button("Back", "secondary")
        self.import_back.clicked.connect(self._cancel_confirm)
        self.import_back.hide()
        row.addWidget(self.import_back)
        self.import_btn = button(OPEN_FILE, "primary")
        self.import_btn.setToolTip(PRIMARY_SHORTCUT)
        self.import_btn.clicked.connect(self.run_import)
        row.addWidget(self.import_btn)
        return bar

    def _column_list(self, tooltip: str) -> QListWidget:
        columns = QListWidget()
        columns.setToolTip(tooltip)
        columns.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        columns.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        columns.setFixedHeight(40)
        return columns

    @staticmethod
    def _fit_list(columns: QListWidget) -> None:
        rows = columns.count()
        height = columns.sizeHintForRow(0) if rows else 30
        columns.setFixedHeight(min(max(rows, 1) * height + 6, 280))

    @staticmethod
    def _checked(columns: QListWidget) -> list[str]:
        return [
            item.data(Qt.ItemDataRole.UserRole)
            for item in (columns.item(i) for i in range(columns.count()))
            if item.checkState() == Qt.CheckState.Checked
        ]

    def _update_mode(self) -> bool:
        return self.mode.index() == 1

    def _on_mode_changed(self) -> None:
        update = self._update_mode()
        self.confirming = ""
        self.dest_card.setVisible(not update)
        self.carry_card.setVisible(not update)
        self.update_card.setVisible(update)
        self.extra_label_title.setText("Also add a label" if update else "Label every new issue")
        self.extra_label_help.setText(
            "Added to the issues that change, beside their own labels."
            if update
            else "To find them later, or bulk-delete them."
        )
        self.project.setEnabled(not update)
        self._plans_stale()

    def _fill_other_fields(self) -> None:
        self.other_fields.clear()
        for header in other_columns(self.rows):
            item = QListWidgetItem(header)
            item.setData(Qt.ItemDataRole.UserRole, header)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            ticked = ticked_by_default(header)
            item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
            self.other_fields.addItem(item)
        self._fit_list(self.other_fields)
        self.other_title.setVisible(self.other_fields.count() > 0)
        self.other_fields.setVisible(self.other_fields.count() > 0)
        self.other_hint.setVisible(self.other_fields.count() > 0)

    def _fill_update_columns(self) -> None:
        self.update_columns.blockSignals(True)
        self.update_columns.clear()
        for header in columns_in(self.rows):
            status = header.strip().lower() == "status"
            item = QListWidgetItem(f"{header} (via workflow transition)" if status else header)
            item.setData(Qt.ItemDataRole.UserRole, header)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.update_columns.addItem(item)
        self.update_columns.blockSignals(False)
        self._fit_list(self.update_columns)

    def choose_import_file(self) -> None:
        start = self.settings.value("import_dir", "") or str(Path.home())
        path, _ = QFileDialog.getOpenFileName(
            self, "Import from", start, "jirio export (*.json *.csv)"
        )
        if path:
            self.settings.setValue("import_dir", str(Path(path).parent))
            self.load_import_file(Path(path))

    def load_import_file(self, path: Path) -> None:
        try:
            rows = load_rows(path)
        except Exception as e:
            self._log(f"Couldn't read {path}: {e}", "error")
            self.file_meta.setText(f"Couldn't read {path.name}: {e}")
            theme.set_prop(self.file_meta, "role", "error")
            return
        self.rows = rows
        self.import_path = str(path)
        self.created_keys = {}
        self.plans = []
        self.confirming = ""
        self.file_name.setText(path.name)
        self.file_name.setFont(theme.mono_font(0))
        self.file_name.setToolTip(str(path))
        kind = "JSON" if path.suffix.lower() == ".json" else "CSV"
        self.file_meta.setText(
            f"{_count(len(rows), 'issue')} · {kind} · {_count(len(columns_in(rows)), 'column')}"
        )
        theme.set_prop(self.file_meta, "role", "muted")
        self.table.setRowCount(len(self.rows))
        for i, row in enumerate(self.rows):
            cells = [row.source_key, row.summary, row.issuetype, row.priority, ""]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if col == 0:
                    item.setFont(theme.mono_font())
                    item.setForeground(QColor(theme.color("text2")))
                self.table.setItem(i, col, item)
        self.table.resizeColumnToContents(0)
        self.table.setColumnWidth(0, max(self.table.columnWidth(0) + 16, 90))
        self._fill_update_columns()
        self._fill_other_fields()
        self.nav_import.set_count(len(self.rows))
        self._log(f"Loaded {_count(len(self.rows), 'issue')} from {path}")
        self._refresh_import()

    def _plans_stale(self) -> None:
        """The columns or mode changed: an earlier preview no longer holds."""
        if self.plans:
            self.plans = []
            for i in range(self.table.rowCount()):
                self._set_result(i, "", "muted")
        self.confirming = ""
        self._refresh_import()

    def _refresh_import(self) -> None:
        if not hasattr(self, "import_btn"):
            return  # still building the window
        update = self._update_mode()
        n = len(self.rows)
        busy = self._busy()
        self.table.setVisible(bool(n))
        self.table_empty.setVisible(not n)
        muted = theme.color("muted")
        self.issues_title.setText(
            f'Issues <span style="color:{muted}; font-weight:500">{n}</span>' if n else "Issues"
        )
        project = self.project.text().strip().upper()
        if update:
            hint = (
                "Compared with each issue as it is in Jira now. Double-click a row for its history."
            )
        else:
            hint = f"Each row becomes a new issue in {project or 'the project'}. "
            hint += "Keys are from the file. Double-click a created issue for its history."
        self.issues_hint.setText(hint if n else "")
        self.import_back.setVisible(bool(self.confirming) and not busy)
        summary, detail, action = self._import_footer_text(n, update, project)
        self._footer(self.import_summary, summary)
        self._footer(self.import_detail, detail)
        self.import_btn.setText(action)
        can = not busy and (not n or update or bool(project) or self.confirming == "create")
        self.import_btn.setEnabled(can)

    def _import_footer_text(self, n: int, update: bool, project: str) -> tuple[str, str, str]:
        """The import footer's (summary, detail, button text)."""
        host = self._host()
        extra = self.extra_label.text().strip()
        if not n:
            summary, detail, action = (
                "Open a file to import",
                "A jirio .json or .csv export: edit it in Excel first if you like.",
                OPEN_FILE,
            )
        elif self.confirming == "create":
            summary = f"Create {_count(n, 'issue')} in {project} on {host}?"
            detail = "Each row becomes a new issue" + (f", labelled {extra}" if extra else "")
            detail += ". Rows Jira refuses are listed under Result."
            action = f"Create {_count(n, 'issue')}"
        elif self.confirming == "update":
            todo = [p for p in self.plans if p.has_changes]
            summary = f"Send changes to {_count(len(todo), 'issue')}?"
            detail = (
                f"{_join([p.key for p in todo])}. jirio can't undo this, but each issue's "
                "History shows what changed."
            )
            action = f"Update {_count(len(todo), 'issue')}"
        elif not update:
            where = f" in {project}" if project else ""
            summary = f"Create {_count(n, 'issue')}{where}" + (
                f", labelled {extra}" if extra else ""
            )
            detail = (
                f"On {host}. You'll confirm first."
                if project
                else "Enter the project key under Where they go."
            )
            action = f"Create {_count(n, 'issue')}…"
        elif self.plans:
            summary, detail, action = self._previewed_footer(host)
        else:
            summary = f"Check {_count(n, 'issue')} for changes"
            detail = "jirio reads each issue and shows what would change. Nothing is sent yet."
            action = "Preview changes"
        return summary, detail, action

    def _previewed_footer(self, host: str) -> tuple[str, str, str]:
        """The import footer once an update has been previewed."""
        todo = [p for p in self.plans if p.has_changes]
        if not todo:
            return (
                "Nothing to update",
                "The file matches Jira for every column ticked.",
                "Preview changes",
            )
        moves = sum(1 for p in todo if p.transition)
        skipped = sum(1 for p in self.plans if p.error)
        unchanged = len(self.plans) - len(todo) - skipped
        summary = f"Update {_count(len(todo), 'issue')} on {host}"
        summary += f", moving {moves} to a new status" if moves else ""
        bits = []
        if unchanged:
            bits.append(f"{unchanged} with nothing to change")
        if skipped:
            bits.append(f"{skipped} skipped")
        detail = (", ".join(bits) + ". " if bits else "") + (
            "You'll confirm before anything is sent."
        )
        return summary, detail, f"Update {_count(len(todo), 'issue')}…"

    def _footer(self, widget: QLabel, text: str, role: str | None = None) -> None:
        widget.setText(text)
        widget.setVisible(bool(text))
        if role:
            theme.set_prop(widget, "role", role)

    def _cancel_confirm(self) -> None:
        if self.confirming:
            self.confirming = ""
            self._refresh_import()

    def run_import(self) -> None:
        if not self.rows:
            self.choose_import_file()
            return
        if self._update_mode():
            self.run_update()
            return
        project = self.project.text().strip().upper()
        if not project:
            self.project.setFocus()
            return
        if self.confirming != "create":
            if self._client():
                self.confirming = "create"
                self._refresh_import()
                self.import_btn.setFocus()
            return
        self.confirming = ""
        client = self._client()
        if not client:
            return
        self._save_settings()
        carry, extra, rows = self._carried(IMPORTABLE_FIELDS), self._extra_labels(), self.rows
        other, ignored = self._checked(self.other_fields), []
        self._log(f"Importing {_count(len(rows), 'issue')} into {project}")

        def done(results: list[ImportResult]) -> None:
            if ignored:
                self._log("Columns not used: " + "; ".join(ignored), "warn")
            self._show_import_results(results)

        self._run(
            lambda progress: import_rows(
                client, rows, project, carry, extra, progress, other, ignored
            ),
            done,
        )

    def _show_import_results(self, results: list[ImportResult]) -> None:
        ok = partial = 0
        for i, result in enumerate(results):
            if result.created_key:
                self.created_keys[i] = result.created_key
                ok += 1
                text = f"Created {result.created_key}"
                if result.notes:
                    partial += 1
                    text += "; not applied: " + "; ".join(result.notes)
                    self._log(
                        f"{result.created_key}: not applied: " + "; ".join(result.notes), "warn"
                    )
                self._set_result(i, text, "warning" if result.notes else "success")
            else:
                self._set_result(i, f"Failed: {result.error}", "danger")
                self._log(f"{result.row.source_key or f'row {i + 1}'}: {result.error}", "error")
        self._log(
            f"Created {ok} of {_count(len(results), 'issue')}"
            + (f" ({partial} with values not applied)" if partial else ""),
            "ok" if ok == len(results) else "warn",
        )
        self._refresh_import()

    def _carried(self, names: list[str]) -> list[str]:
        return [n for n in names if self.carry[n].isChecked()]

    def _extra_labels(self) -> list[str]:
        return [self.extra_label.text().strip()] if self.extra_label.text().strip() else []

    def run_update(self) -> None:
        """Read the current values and show what would change; once shown,
        ask in the footer, then apply."""
        todo = [p for p in self.plans if p.has_changes]
        if self.confirming == "update":
            self.confirming = ""
            client = self._client()
            if not client:
                return
            self._log(f"Updating {_count(len(todo), 'issue')}")
            self._run(
                lambda progress: apply_updates(client, self.plans, progress),
                self._show_update_results,
            )
            return
        if todo:
            self.confirming = "update"
            self._refresh_import()
            self.import_btn.setFocus()
            return
        client = self._client()
        if not client:
            return
        self._save_settings()
        headers = self._checked(self.update_columns)
        rows, extra = self.rows, self._extra_labels()

        def previewed(result) -> None:
            plans, ignored = result
            if ignored:
                self._log("Columns not used: " + "; ".join(ignored), "warn")
            self.plans = plans
            for i, plan in enumerate(plans):
                self._show_plan(i, plan)
            todo = [p for p in plans if p.has_changes]
            skipped = sum(1 for p in plans if p.error)
            partial = sum(1 for p in todo if p.notes)
            self._log(
                f"Preview: {len(todo)} to update ({partial} with values not applied), "
                f"{len(plans) - len(todo) - skipped} with nothing to change, {skipped} skipped"
            )
            self._refresh_import()

        self._log("Reading the current values to compare")
        self._run(
            lambda progress: prepare_updates(client, rows, headers, extra, progress), previewed
        )

    def _show_plan(self, row: int, plan: UpdatePlan) -> None:
        text = plan.describe()
        text = text[:1].upper() + text[1:]
        if plan.error:
            tone = "warning"
        elif plan.done:
            tone = "warning" if plan.notes else "success"
        elif plan.has_changes:
            tone = "accent"
        else:
            tone = "muted"
        self._set_result(row, text, tone)

    def _set_result(self, row: int, text: str, tone: str) -> None:
        item = QTableWidgetItem(text)
        item.setToolTip(text)  # results can be longer than the column
        item.setForeground(QColor(theme.color(tone)))  # accent, success, warning, danger, muted
        if tone in ("accent", "success", "danger"):
            font = item.font()
            font.setWeight(font.Weight.DemiBold if tone != "accent" else font.Weight.Medium)
            item.setFont(font)
        self.table.setItem(row, RESULT_COLUMN, item)
        self.table.resizeRowToContents(row)

    def _show_update_results(self, plans: list[UpdatePlan]) -> None:
        updated = 0
        for i, plan in enumerate(plans):
            if plan.done:
                updated += 1
                self._show_plan(i, plan)
            elif plan.error and (plan.fields or plan.transition):
                self._set_result(i, f"Failed: {plan.error}", "danger")
                self._log(f"{plan.key}: {plan.error}", "error")
        self._log(f"Updated {_count(updated, 'issue')}", "ok")
        self.plans = []  # applied: a new preview reads the issues afresh
        self._refresh_import()
        self._footer(self.import_summary, f"Updated {_count(updated, 'issue')}")
        self._footer(
            self.import_detail, "The Result column shows each row. Preview again to check."
        )

    # --- history ----------------------------------------------------------

    def _history_view(self) -> QWidget:
        view = QWidget(objectName="view")
        outer = QVBoxLayout(view)
        outer.setContentsMargins(20, 16, 20, 20)
        outer.setSpacing(16)

        top = QHBoxLayout()
        top.setSpacing(16)
        self.history_input = QLineEdit(placeholderText="Issue key, e.g. ABC-123")
        self.history_input.setAccessibleName("Issue key")
        self.history_input.setFont(theme.mono_font(0))
        self.history_input.setFixedWidth(200)
        search = QAction(self.history_input)
        search.setIcon(icons.icon("search", theme.color("muted")))
        self.history_input.addAction(search, QLineEdit.ActionPosition.LeadingPosition)
        self.history_input.returnPressed.connect(self.load_history)
        self.history_btn = button("Show history", "secondary")
        self.history_btn.clicked.connect(self.load_history)
        top.addWidget(self.history_input, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.history_btn, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        self.history_title = label("", "h2", True)
        self.history_title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.open_issue_btn = button("Open in Jira", "link", "external")
        self.open_issue_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.open_issue_btn.clicked.connect(self._open_issue)
        self.open_issue_btn.hide()
        title_row.addWidget(self.history_title, 1)
        title_row.addWidget(self.open_issue_btn, 0, Qt.AlignmentFlag.AlignTop)
        words.addLayout(title_row)
        self.history_meta = label(
            "Who changed what, and when. Enter an issue's key.", "muted", True
        )
        words.addWidget(self.history_meta)
        top.addLayout(words, 1)
        outer.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(20)

        changes = card()
        col = QVBoxLayout(changes)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(16, 12, 12, 12)
        self.changes_title = label("Changes", "h2")
        self.changes_title.setTextFormat(Qt.TextFormat.RichText)
        head.addWidget(self.changes_title, 1)
        self.history_field = QComboBox()
        self.history_field.setAccessibleName("Field")
        self.history_field.setMinimumWidth(170)
        self.history_field.setToolTip("Show the changes to one field only")
        self.history_field.currentIndexChanged.connect(self._fill_history_table)
        head.addWidget(self.history_field)
        col.addLayout(head)
        col.addWidget(divider())
        hint = label(
            "Select two edits to one field (Ctrl- or Shift-click) to see the change between them.",
            "muted",
            True,
        )
        hint.setContentsMargins(16, 8, 16, 8)
        col.addWidget(hint)
        col.addWidget(divider())
        self.history_table = QTableWidget(0, 3)
        self.history_table.setHorizontalHeaderLabels(["Field", "Change", "Who and when"])
        header = self.history_table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        rows = self.history_table.verticalHeader()
        rows.setVisible(False)
        rows.setDefaultSectionSize(self.fontMetrics().height() + 16)
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.history_table.setShowGrid(False)
        self.history_table.setWordWrap(False)
        self.history_table.itemSelectionChanged.connect(self._show_diff)
        col.addWidget(self.history_table, 1)
        split.addWidget(changes)

        diff = card()
        dcol = QVBoxLayout(diff)
        dcol.setContentsMargins(0, 0, 0, 0)
        dcol.setSpacing(0)
        dhead = QHBoxLayout()
        dhead.setContentsMargins(16, 10, 12, 10)
        dhead.setSpacing(12)
        dhead.addWidget(label("What changed", "h2"), 1)
        self.diff_all = QCheckBox("Unchanged lines")
        self.diff_all.toggled.connect(self._show_diff)
        dhead.addWidget(self.diff_all)
        self.diff_mode = Segmented(["Side by side", "Unified"], "Layout")
        self.diff_split, self.diff_unified = self.diff_mode.buttons
        self.diff_mode.changed.connect(lambda _: self._show_diff())
        dhead.addWidget(self.diff_mode)
        dcol.addLayout(dhead)
        dcol.addWidget(divider())
        self.diff_view = QTextBrowser(objectName="diff")
        self.diff_view.setOpenLinks(False)
        self.diff_view.document().setDocumentMargin(14)
        dcol.addWidget(self.diff_view, 1)
        split.addWidget(diff)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        split.setSizes([420, 640])
        outer.addWidget(split, 1)
        return view

    def open_row_history(self, row: int) -> None:
        """Show the history of the issue an import row created or updates. A
        source key in create mode may belong to another site, so it isn't used."""
        key = self.created_keys.get(row)
        if not key and self._update_mode() and row < len(self.rows):
            key = self.rows[row].source_key
        if not key:
            self._log(f"Row {row + 1}: no issue yet (create it, or switch to update)", "warn")
            return
        self.history_input.setText(key)
        self._show_view(HISTORY)
        self.load_history()

    def load_history(self) -> None:
        key = self.history_input.text().strip().upper()
        if not key:
            self.history_input.setFocus()
            return
        client = self._client()
        if not client:
            return

        def loaded(result) -> None:
            issue, changes = result
            self.history = changes
            self.history_key = issue.get("key", key)
            fields = issue.get("fields") or {}
            self.history_title.setText(f"{self.history_key}  {fields.get('summary') or ''}")
            people = {c.author for c in changes}
            meta = _count(len(changes), "change")
            if changes:
                meta += f" by {_count(len(people), 'person')}" if len(people) != 1 else ""
                meta += f" since {changes[0].when_local}"
            self.history_meta.setText(meta)
            self.open_issue_btn.show()
            names = sorted({c.field for c in changes}, key=lambda f: field_label(f).lower())
            self.history_field.blockSignals(True)
            self.history_field.clear()
            self.history_field.addItem(f"All fields ({len(names)})", "")
            for name in names:
                self.history_field.addItem(field_label(name), name)
            self.history_field.blockSignals(False)
            self._fill_history_table()
            self._log(f"{self.history_key}: {_count(len(changes), 'change')}")

        def failed(message: str) -> None:
            self.history_meta.setText(f"Couldn't read {key}: {message}")
            theme.set_prop(self.history_meta, "role", "error")

        theme.set_prop(self.history_meta, "role", "muted")
        self.history_meta.setText(f"Reading the history of {key}…")
        self._log(f"Reading the history of {key}")
        self._run(lambda progress: fetch_history(client, key, progress), loaded, failed)

    def _open_issue(self) -> None:
        if self.history_key and self._site():
            QDesktopServices.openUrl(QUrl(f"{self._site()}/browse/{self.history_key}"))

    def _fill_history_table(self) -> None:
        field = self.history_field.currentData() or ""
        shown = [(i, c) for i, c in enumerate(self.history) if not field or c.field == field]
        muted = QColor(theme.color("muted"))
        table = self.history_table
        table.blockSignals(True)
        table.clearSelection()
        table.setRowCount(len(shown))
        for row, (index, change) in enumerate(reversed(shown)):  # newest first
            summary = change.summary()
            cells = [field_label(change.field), summary, f"{change.author} · {change.when_local}"]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, index)
                if col == 0:
                    font = item.font()
                    font.setWeight(font.Weight.DemiBold)
                    item.setFont(font)
                if col == 2:
                    item.setForeground(muted)
                table.setItem(row, col, item)
            table.item(row, 1).setToolTip(summary)
        table.resizeColumnToContents(0)
        table.resizeColumnToContents(2)
        muted_hex = theme.color("muted")
        self.changes_title.setText(
            f'Changes <span style="color:{muted_hex}; font-weight:500">{len(shown)}</span>'
        )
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
            muted = theme.color("muted")
            self.diff_view.setHtml(
                f'<p style="color:{muted}">Load an issue to see its change history.</p>'
            )
            return
        dark = self.palette().color(QPalette.ColorRole.Base).lightness() < 128
        self.diff_view.setHtml(
            changes_html(
                self._selected_changes(),
                side_by_side=self.diff_mode.index() == 0,
                context=None if self.diff_all.isChecked() else CONTEXT_LINES,
                dark=dark,
            )
        )

    # --- activity ---------------------------------------------------------

    def _activity_panel(self) -> QFrame:
        panel = QFrame(objectName="activity")
        panel.setMinimumHeight(110)
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(24, 8, 16, 2)
        head.addWidget(label("Activity", "strong"))
        head.addStretch()
        copy = button("Copy", "ghost")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.log.toPlainText()))
        hide = button("Hide", "ghost")
        hide.clicked.connect(lambda: self.activity_btn.setChecked(False))
        head.addWidget(copy)
        head.addWidget(hide)
        col.addLayout(head)
        self.log = QTextBrowser(objectName="log")
        self.log.setOpenLinks(False)
        self.log.anchorClicked.connect(QDesktopServices.openUrl)
        self.log.document().setDocumentMargin(4)
        self.log.setViewportMargins(20, 0, 8, 8)
        col.addWidget(self.log)
        return panel

    def _show_activity(self, on: bool) -> None:
        self.activity.setVisible(on)
        if on:
            self.unseen, self.unseen_tone = 0, ""
            self.activity_btn.set_count(0)
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _log(self, message: str, kind: str = "info") -> None:
        """Add a line to Activity. kind: info, ok, warn or error."""
        c = theme.colors()
        symbol, role = {
            "ok": ("✓", "success"),
            "warn": ("!", "warning"),
            "error": ("✕", "danger"),
        }.get(kind, ("•", "muted"))
        time = datetime.now().strftime("%H:%M:%S")
        self.log.append(
            f'<span style="color:{c["muted"]}">{time}</span>&nbsp;&nbsp;'
            f'<b style="color:{c[role]}">{symbol}</b>&nbsp;&nbsp;{html.escape(message)}'
        )
        if kind in ("warn", "error") and not self.activity_btn.isChecked():
            self.unseen += 1
            if kind == "error" or not self.unseen_tone:
                self.unseen_tone = "danger" if kind == "error" else "warning"
            self.activity_btn.set_count(self.unseen, self.unseen_tone)

    # --- plumbing ---------------------------------------------------------

    def _busy(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _run(self, job, on_success, on_failure=None, quiet: bool = False) -> None:
        """Run a job off the UI thread. quiet: no progress bars or disabled
        buttons (for connecting)."""
        if self.worker and self.worker.isRunning():
            # Started from the previous job's success callback (preview ->
            # apply): that thread has emitted its result and is just exiting.
            self.worker.wait()
        worker = self.worker = Worker(job, self)
        if not quiet:
            self._set_busy(True)
            worker.progress.connect(self._on_progress)
        worker.succeeded.connect(on_success)
        worker.failed.connect(lambda msg: self._log(f"Error: {msg}", "error"))
        if on_failure is not None:
            worker.failed.connect(on_failure)
        # only the latest job's end clears the busy state
        worker.finished.connect(lambda: self._set_busy(False) if self.worker is worker else None)
        worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        for bar in (self.export_progress, self.import_progress):
            if total <= 0:
                bar.setRange(0, 0)  # unknown total: busy indicator
            else:
                bar.setRange(0, max(total, done))
                bar.setValue(done)
        if total > 0:
            self._footer(self.export_detail, f"Exporting… {done} of {_count(total, 'issue')}")
            self._footer(self.import_detail, f"Working… {done} of {total}")

    def _set_busy(self, busy: bool) -> None:
        self.connect_btn.setEnabled(not busy)
        self.history_btn.setEnabled(not busy)
        for bar in (self.export_progress, self.import_progress):
            bar.setVisible(busy)
            bar.setRange(0, 0)
        if busy:
            self.export_btn.setEnabled(False)
            self.import_btn.setEnabled(False)
            self.import_back.hide()
        else:
            self._refresh_export()
            self._refresh_import()

    def refresh_theme(self) -> None:
        """Redraw what isn't styled by the stylesheet after the colour scheme changes."""
        icons.refresh()
        self._paint_token_eye()
        self._show_field_chips()
        self._show_diff()
        self._refresh_export()
        self._refresh_import()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._save_settings()
        if self.worker and self.worker.isRunning():
            self.worker.wait(5000)
        self.lookups.stop()
        super().closeEvent(event)


def _left_out(skipped: list[str]) -> str:
    """The fields plan_fields left out, as one sentence."""
    if not skipped:
        return ""
    missing = " (not on this Jira site)"
    if all(s.endswith(missing) for s in skipped):
        names = [s[: -len(missing)] for s in skipped]
        verb = "isn't a field" if len(names) == 1 else "aren't fields"
        return f"Left out: {_join(names)} {verb} on this site. Saved formats keep them."
    return "Left out: " + "; ".join(skipped) + "."


def _count(n: int, noun: str) -> str:
    plural = "people" if noun == "person" else f"{noun}s"
    return f"1 {noun}" if n == 1 else f"{n} {plural}"


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    if len(items) <= 3:
        return ", ".join(items[:-1]) + " and " + items[-1]
    return f"{items[0]}, {items[1]} and {len(items) - 2} more"


def _keychain() -> str:
    if sys.platform == "darwin":
        return "Keychain"
    if sys.platform.startswith("win"):
        return "Windows Credential Manager"
    return "the system keyring"


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("jirio")
    theme.apply(app)
    window = MainWindow()

    def scheme_changed() -> None:
        theme.apply(app)
        window.refresh_theme()

    app.styleHints().colorSchemeChanged.connect(scheme_changed)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
