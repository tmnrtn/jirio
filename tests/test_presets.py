from jirio.presets import ExportPreset, dump_presets, load_presets


def test_round_trip():
    presets = {"Weekly": ExportPreset(["summary", "Story Points"], "csv")}
    assert load_presets(dump_presets(presets)) == presets


def test_malformed_input_is_skipped():
    assert load_presets(None) == {}
    assert load_presets("not json") == {}
    assert load_presets("[1, 2]") == {}
    raw = '{"ok": {"fields": ["summary"], "format": "xml"}, "bad": {"fields": "summary"}}'
    assert load_presets(raw) == {"ok": ExportPreset(["summary"], "json")}
