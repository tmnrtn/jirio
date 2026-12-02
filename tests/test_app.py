def test_main_window_builds(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))

    from jirio.app import MainWindow

    window = MainWindow()
    try:
        assert window.tabs.count() == 3
        assert "summary" in window.fields.text()
        # a first run seeds the built-in Release format, and it persists
        assert window.presets["Release"].format == "csv"
        assert "Release" in window.settings.value("presets")

        form = window.import_form
        window.mode_update.setChecked(True)
        assert window.import_btn.text() == "Preview updates…"
        assert not window.project.isEnabled()
        assert form.isRowVisible(window.update_columns)
        assert not form.isRowVisible(window.carry_row)
        assert not form.isRowVisible(window.other_fields)
        window.mode_create.setChecked(True)
        assert window.import_btn.text() == "Create issues"
        assert not form.isRowVisible(window.update_columns)
        assert form.isRowVisible(window.carry_row)
        assert form.isRowVisible(window.other_fields)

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
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
