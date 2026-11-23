import os

import pytest

from jirio.exporter import field_token, resolve_fields

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

KNOWN = [
    {"id": "summary", "key": "summary", "name": "Summary", "custom": False},
    {"id": "status", "key": "status", "name": "Status", "custom": False},
    {
        "id": "customfield_1",
        "key": "customfield_1",
        "name": "Story Points",
        "custom": True,
        "schema": {"type": "number"},
    },
    # two custom fields sharing a name: only the id is unambiguous
    {"id": "customfield_2", "key": "customfield_2", "name": "Team", "custom": True},
    {"id": "customfield_3", "key": "customfield_3", "name": "Team", "custom": True},
    # a custom field named like a system field id
    {"id": "customfield_4", "key": "customfield_4", "name": "status", "custom": True},
]


def test_field_token_prefers_readable_unambiguous_names():
    by_id = {f["id"]: f for f in KNOWN}
    assert field_token(by_id["summary"], KNOWN) == "summary"
    assert field_token(by_id["customfield_1"], KNOWN) == "Story Points"
    assert field_token(by_id["customfield_2"], KNOWN) == "customfield_2"
    assert field_token(by_id["customfield_4"], KNOWN) == "customfield_4"


def test_resolve_prefers_ids_over_names():
    assert resolve_fields(["status"], KNOWN) == ["status"]


def test_tokens_resolve_back_to_the_same_fields():
    tokens = [field_token(f, KNOWN) for f in KNOWN]
    assert resolve_fields(tokens, KNOWN) == [f["id"] for f in KNOWN]


def test_dialog_add_remove_and_order():
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from jirio.fieldpicker import ID_ROLE, FieldPickerDialog

    dialog = FieldPickerDialog(KNOWN, ["summary", "Story Points", "bogus"])
    assert dialog.selected_tokens() == ["summary", "Story Points", "bogus"]
    available = {dialog.available.item(i).data(ID_ROLE) for i in range(dialog.available.count())}
    assert "summary" not in available and "status" in available and "*all" in available

    dialog.filter.setText("status")
    assert {dialog.available.item(i).data(ID_ROLE) for i in range(dialog.available.count())} == {
        "status",
        "customfield_4",
    }
    for i in range(dialog.available.count()):
        item = dialog.available.item(i)
        item.setSelected(item.data(ID_ROLE) == "status")
    dialog._add()
    assert dialog.selected_tokens()[-1] == "status"

    dialog.chosen.item(3).setSelected(True)  # status
    dialog._move(-1)
    dialog._move(-1)
    assert dialog.selected_tokens() == ["summary", "status", "Story Points", "bogus"]

    dialog.chosen.clearSelection()
    dialog.chosen.item(3).setSelected(True)
    dialog._remove()
    assert dialog.selected_tokens() == ["summary", "status", "Story Points"]
    dialog.close()
    app.processEvents()
