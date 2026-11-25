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
        window.mode_create.setChecked(True)
        assert window.import_btn.text() == "Create issues"
        assert not form.isRowVisible(window.update_columns)
        assert form.isRowVisible(window.carry_row)

        from jirio.importer import ImportRow

        window.rows = [ImportRow("A-1", "s", values={"Summary": "s", "status": "Done"})]
        window._fill_update_columns()
        texts = [window.update_columns.item(i).text() for i in range(2)]
        assert texts == ["Summary", "status (via workflow transition)"]
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
