import pytest


@pytest.fixture
def window(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    # QSettings("jirio", "jirio") uses the native format: point both at tmp_path
    for fmt in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):
        QSettings.setPath(fmt, QSettings.Scope.UserScope, str(tmp_path))

    from jirio.app import MainWindow

    win = MainWindow()
    try:
        yield win
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()


def test_main_window_builds(window):
    from jirio.app import CONNECT

    assert len(window.nav.buttons()) == 3
    assert "summary" in window.fields.text()
    # a first run seeds the built-in Release format, and it persists
    assert window.presets["Release"].format == "csv"
    assert "Release" in window.settings.value("presets")
    # no saved connection: the Connect screen comes first, with no footer
    assert window.stack.currentIndex() == CONNECT
    assert window.footers.isHidden()
    assert window.chip.site.text() == "Not connected"


def test_saved_format_chips_follow_the_fields(window):
    window.apply_preset("Release")
    assert window.fmt_csv.isChecked()
    assert window._current_preset() == "Release"
    chips = {b.property("preset"): b for b in window.preset_group.buttons()}
    assert chips["Release"].isChecked()
    assert window.delete_preset_btn.isEnabled()

    window.fields.setText(window.fields.text() + ", Team")  # an edit unpicks the format
    assert window._current_preset() == ""
    assert not chips["Release"].isChecked()
    assert not window.delete_preset_btn.isEnabled()
    assert window.field_chips.count() == len(window._requested())


def test_field_chips_read_names_and_paths(window):
    window.known_fields[window._site() or "x"] = []
    window.fields.setText("summary, Epic=parent.summary")
    assert window._field_name("Epic=parent.summary") == ("Epic", "parent.summary")
    assert window._field_name("parent.summary") == ("parent.summary", "")


def test_export_footer_says_what_will_happen(window):
    window.jql.setPlainText("project = ABC")
    window.fmt_csv.setChecked(True)
    window.match_count = 42
    window._refresh_export()
    assert window.export_btn.text() == "Export 42 issues…"
    assert "as CSV" in window.export_summary.text()
    assert window.export_btn.isEnabled()
    window.match_count = 0
    window._refresh_export()
    assert not window.export_btn.isEnabled()
    window.jql.setPlainText("")
    window._refresh_export()
    assert not window.export_btn.isEnabled()


def test_import_modes(window):
    from jirio.importer import ImportRow

    assert window.import_btn.text() == "Open file…"  # nothing loaded yet
    window.rows = [ImportRow("A-1", "s", values={"summary": "s", "status": "Done"})]
    window.mode_update.setChecked(True)
    assert window.import_btn.text() == "Preview changes"
    assert not window.project.isEnabled()
    assert not window.update_card.isHidden()
    assert window.carry_card.isHidden()
    assert window.dest_card.isHidden()

    window.mode_create.setChecked(True)
    assert window.update_card.isHidden()
    assert not window.carry_card.isHidden()
    assert window.import_btn.text() == "Create 1 issue…"
    assert not window.import_btn.isEnabled()  # no project yet
    window.project.setText("abc")
    assert window.import_btn.isEnabled()
    assert window.import_summary.text() == "Create 1 issue in ABC"


def test_update_preview_then_confirm_in_the_footer(window):
    from jirio.importer import ImportRow
    from jirio.updater import UpdatePlan

    rows = [ImportRow(f"A-{i}", "s") for i in range(3)]
    window.rows = rows
    window.table.setRowCount(3)
    window.mode_update.setChecked(True)
    window.plans = [
        UpdatePlan(rows[0], "A-0", fields={"x": 1}, names={"x": "Story Points"}),
        UpdatePlan(rows[1], "A-1"),
        UpdatePlan(rows[2], "A-2", error="not found"),
    ]
    for i, plan in enumerate(window.plans):
        window._show_plan(i, plan)
    window._refresh_import()
    assert window.import_btn.text() == "Update 1 issue…"
    assert "1 with nothing to change, 1 skipped" in window.import_detail.text()
    assert window.table.item(0, 4).text() == "Will change: Story Points"
    assert window.table.item(2, 4).text() == "Skip: not found"

    window.run_update()  # asks first, in the footer
    assert window.confirming == "update"
    assert window.import_btn.text() == "Update 1 issue"
    assert "A-0" in window.import_detail.text()
    window._cancel_confirm()
    assert window.confirming == ""
    assert window.import_btn.text() == "Update 1 issue…"

    window.update_columns.addItem("x")  # a change of columns drops the preview
    window._plans_stale()
    assert window.plans == []
    assert window.import_btn.text() == "Preview changes"


def test_column_lists(window):
    from jirio.importer import ImportRow

    window.rows = [ImportRow("A-1", "s", values={"Summary": "s", "status": "Done"})]
    window._fill_update_columns()
    texts = [window.update_columns.item(i).text() for i in range(2)]
    assert texts == ["Summary", "status (via workflow transition)"]

    window.rows = [
        ImportRow("A-1", "s", values={"summary": "s", "parent": "A-0", "status": "Done"})
    ]
    window._fill_other_fields()
    assert window.other_fields.count() == 2  # summary is always copied
    assert window._checked(window.other_fields) == ["parent"]  # status starts unticked


def test_history_list_uses_field_names(window):
    from jirio.history import Change

    window.history = [
        Change("1", "2026-11-20T10:15:30.000+0000", "Priya", "assignee", "A", "B"),
        Change("2", "2026-11-21T10:15:30.000+0000", "Sam", "duedate", "", "2026-12-01"),
    ]
    window._fill_history_table()
    assert window.history_table.rowCount() == 2
    assert window.history_table.item(0, 0).text() == "Due date"  # newest first
    assert window.history_table.item(1, 0).text() == "Assignee"
    assert "Assignee" in window.diff_view.toPlainText() or window._selected_changes()


def test_connection_chip_and_activity(window):
    window.site.setText("acme.atlassian.net")
    window.me = "Tom"
    window._set_connection("connected")
    assert window.chip.site.text() == "acme.atlassian.net"
    assert window.chip.who.text() == "Tom"

    window.activity_btn.setChecked(False)
    window._log("Something failed", "error")
    assert window.activity_btn.count_label.text() == "1"
    window.activity_btn.setChecked(True)
    assert window.activity_btn.count_label.isHidden()
    assert "Something failed" in window.log.toPlainText()


def test_field_label():
    from jirio.history import field_label

    assert field_label("assignee") == "Assignee"
    assert field_label("duedate") == "Due date"
    assert field_label("Fix Version") == "Fix Version"
    assert field_label("Story Points") == "Story Points"
