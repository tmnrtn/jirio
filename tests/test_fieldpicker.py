from jirio.exporter import field_token
from jirio.fieldspec import resolve_root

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
    assert resolve_root("status", KNOWN) == ("status", "")
    assert resolve_root("Team", KNOWN)[0] is None


def test_tokens_resolve_back_to_the_same_fields():
    tokens = [field_token(f, KNOWN) for f in KNOWN]
    assert [resolve_root(t, KNOWN)[0] for t in tokens] == [f["id"] for f in KNOWN]


def test_dialog_add_remove_and_order(qapp):
    from jirio.fieldpicker import ID_ROLE, FieldPickerDialog

    dialog = FieldPickerDialog(KNOWN, ["summary", "Story Points", "bogus"])
    try:
        _exercise(dialog, ID_ROLE)
    finally:
        dialog.deleteLater()
        qapp.processEvents()


def _exercise(dialog, ID_ROLE):  # noqa: N803 (Qt constant)
    assert dialog.selected_tokens() == ["summary", "Story Points", "bogus"]
    available = {dialog.available.item(i).data(ID_ROLE) for i in range(dialog.available.count())}
    assert "summary" not in available
    assert "status" in available
    assert "*all" in available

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


def test_dialog_keeps_paths_and_labels(qapp):
    from jirio.fieldpicker import FieldPickerDialog

    known = [*KNOWN, {"id": "parent", "key": "parent", "name": "Parent", "custom": False}]
    entries = ["summary", "Epic=parent.summary", "*navigable", "Nope"]
    dialog = FieldPickerDialog(known, entries)
    try:
        assert dialog.selected_tokens() == entries
        texts = [dialog.chosen.item(i).text() for i in range(dialog.chosen.count())]
        assert "path into Parent" in texts[1]
        assert "not on this Jira site" in texts[3]

        dialog.custom.setText("Epic Type=parent.issuetype.name, status")
        dialog._add_custom()
        assert dialog.selected_tokens()[-2:] == ["Epic Type=parent.issuetype.name", "status"]
    finally:
        dialog.deleteLater()
        qapp.processEvents()
