def test_main_window_builds(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))

    from jirio.app import MainWindow

    window = MainWindow()
    try:
        assert window.tabs.count() == 2
        assert "summary" in window.fields.text()
        # a first run seeds the built-in Release format, and it persists
        assert window.presets["Release"].format == "csv"
        assert "Release" in window.settings.value("presets")
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
