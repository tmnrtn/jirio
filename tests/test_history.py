import json

import responses

from jirio.client import JiraClient
from jirio.history import (
    LIGHT,
    Change,
    changes_html,
    diff_html,
    diff_rows,
    fetch_history,
    line_counts,
    net_changes,
    parse_changelog,
)

BASE = "https://acme.atlassian.net/rest/api/3"


def client():
    return JiraClient("acme", "me@example.com", "tok", sleep=lambda _: None)


def entry(id_, created, author, *items):
    return {"id": id_, "created": created, "author": {"displayName": author}, "items": list(items)}


def item(field, old, new, **raw):
    return {"field": field, "fromString": old, "toString": new, **raw}


HISTORIES = [
    entry(
        "10",
        "2026-11-01T09:00:00.000+0000",
        "Ann",
        item("status", "To Do", "In Progress"),
        item("description", "Line one\nLine two", "Line one\nLine 2\nLine three"),
    ),
    entry("11", "2026-11-02T09:00:00.000+0000", "Bob", item("assignee", None, "Bob")),
    entry(
        "12",
        "2026-11-03T09:00:00.000+0000",
        "Bob",
        item("description", "Line one\nLine 2\nLine three", "Line one!\nLine 2\nLine three"),
    ),
]


@responses.activate
def test_fetch_history_pages_through_the_changelog():
    responses.get(f"{BASE}/issue/A-1", json={"key": "A-1", "fields": {"summary": "Thing"}})
    responses.get(
        f"{BASE}/issue/A-1/changelog",
        json={"values": HISTORIES[:2], "total": 3, "isLast": False},
    )
    responses.get(
        f"{BASE}/issue/A-1/changelog", json={"values": HISTORIES[2:], "total": 3, "isLast": True}
    )
    seen = []

    issue, changes = fetch_history(client(), "A-1", lambda done, total: seen.append((done, total)))

    assert issue["fields"]["summary"] == "Thing"
    assert [c.field for c in changes] == ["status", "description", "assignee", "description"]
    assert seen == [(2, 3), (3, 3)]
    assert "startAt=2" in responses.calls[2].request.url
    assert "fields=summary" in responses.calls[0].request.url


def test_parse_falls_back_to_raw_values_and_sorts_oldest_first():
    changes = parse_changelog(
        [
            entry("2", "2026-11-02T00:00:00.000+0000", "B", item("Sprint", "", "S2")),
            {
                "id": "1",
                "created": "2026-11-01T00:00:00.000+0000",
                "items": [{"field": "Parent", "from": "100", "to": None}],
            },
        ]
    )
    assert [(c.field, c.old, c.new, c.author) for c in changes] == [
        ("Parent", "100", "", "(unknown)"),
        ("Sprint", "", "S2", "B"),
    ]


def test_summaries():
    def summary(old, new):
        return Change("1", "", "", "f", old, new).summary()

    assert summary("To Do", "Done") == "To Do → Done"
    assert summary("", "Bob") == "set to Bob"
    assert summary("Bob", "") == "cleared (was Bob)"
    assert summary("a\nb", "a\nc\nd") == "edited (+2 −1 lines)"
    assert summary("", "a\nb") == "set (2 lines)"


def test_line_counts():
    assert line_counts("a\nb\nc", "a\nB\nc\nd") == (2, 1)
    assert line_counts("", "") == (0, 0)


def test_edited_line_highlights_only_the_changed_words():
    rows = diff_rows("the quick brown fox", "the slow brown fox", 3, LIGHT)
    assert [r.kind for r in rows] == ["replace"]
    assert f'background-color:{LIGHT["del_word"]}">quick</span>' in rows[0].old
    assert f'background-color:{LIGHT["ins_word"]}">slow</span>' in rows[0].new
    assert rows[0].old.startswith("the ")
    assert "brown fox" in rows[0].new


def test_unrelated_lines_are_a_delete_and_an_insert_not_a_word_soup():
    rows = diff_rows("alpha beta", "completely different", 3, LIGHT)
    assert [r.kind for r in rows] == ["delete", "insert"]


def _adf_table(local_id, *cells):
    """A one-row table as the changelog holds it: ADF JSON in a wiki macro."""
    row = {
        "type": "tableRow",
        "attrs": {"localId": local_id},
        "content": [
            {
                "type": "tableCell",
                "attrs": {"localId": f"{local_id}{n}"},
                "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
            }
            for n, text in enumerate(cells)
        ],
    }
    return "{adf:display=block}\n" + json.dumps({"type": "table", "content": [row]}) + "\n{adf}"


def test_changelog_adf_macros_are_read_as_text():
    def change(old, new):
        stamp = "2026-11-01T09:00:00.000+0000"
        return parse_changelog([entry("1", stamp, "Ann", item("AC", old, new))])[0]

    edited = change(_adf_table("1", "a"), _adf_table("2", "a", "b"))
    assert (edited.old, edited.new) == ("a", "a | b")
    ids_only = change(_adf_table("1", "a", "b"), _adf_table("2", "a", "b"))
    assert "No difference" in diff_html(ids_only.old, ids_only.new)


def test_very_long_lines_skip_the_word_diff():
    old = " ".join(f"w{i}" for i in range(3000))  # ~17,000 characters
    rows = diff_rows(old, old + " more", 3, LIGHT)
    assert [r.kind for r in rows] == ["delete", "insert"]
    assert "<span" not in rows[0].old + rows[1].new


def test_long_unchanged_runs_fold():
    old = "\n".join(f"line {i}" for i in range(1, 21))
    new = old.replace("line 10", "line ten")
    rows = diff_rows(old, new, 3, LIGHT)
    kinds = [r.kind for r in rows]
    # 9 unchanged before the edit: 3 kept, 6 folded; 10 after: 3 kept, 7 folded
    assert kinds == ["fold"] + ["equal"] * 3 + ["replace"] + ["equal"] * 3 + ["fold"]
    assert (rows[0].folded, rows[-1].folded) == (6, 7)
    assert rows[1].old_no == 7
    assert rows[-2].new_no == 13

    assert "fold" not in {r.kind for r in diff_rows(old, new, None, LIGHT)}


def test_short_runs_are_not_folded():
    old = "a\nb\nc\nd\ne\nf\ng\nh"
    new = "A\nb\nc\nd\ne\nf\ng\nH"
    assert "fold" not in {r.kind for r in diff_rows(old, new, 3, LIGHT)}


def test_html_escapes_and_marks_sides():
    side = diff_html("<b>old</b>", "<b>new</b>")
    assert "&lt;b&gt;" in side
    assert "<b>old" not in side
    unified = diff_html("keep\nold", "keep\nnew", side_by_side=False)
    assert "− " in unified
    assert "+ " in unified
    assert "  keep" in unified
    assert "No difference" in diff_html("same", "same")


def test_dark_palette():
    assert LIGHT["ins_line"] not in diff_html("a", "b", dark=True)


def test_net_change_merges_edits_to_one_field():
    changes = parse_changelog(HISTORIES)
    descriptions = [c for c in changes if c.field == "description"]
    [(field, old, new, group)] = net_changes(list(reversed(descriptions)))
    assert field == "description"
    assert old == "Line one\nLine two"
    assert new == "Line one!\nLine 2\nLine three"
    assert len(group) == 2

    page = changes_html(changes)
    assert page.count("<h3>") == 3  # status, description, assignee
    assert "2 changes" in page
    assert "Ann, Bob" in page


def test_history_tab(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))

    from jirio.app import MainWindow

    window = MainWindow()
    try:
        window.history = parse_changelog(HISTORIES)
        window.history_field.addItem("All fields", "")
        window.history_field.addItem("description", "description")
        window._fill_history_table()
        table = window.history_table
        assert table.rowCount() == 4
        # newest first, and the newest is selected and shown
        assert table.item(0, 0).text() == "Description"  # as Jira labels it
        assert "Line one!" in window.diff_view.toPlainText()

        window.history_field.setCurrentIndex(1)
        assert table.rowCount() == 2
        table.selectAll()
        shown = window.diff_view.toPlainText()
        assert "2 changes" in shown
        assert "Line two" in shown
        assert "Line one!" in shown

        window.diff_unified.setChecked(True)
        assert "+ Line three" in window.diff_view.toPlainText()
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_changelog_request_shape():
    with responses.RequestsMock() as mock:
        mock.get(f"{BASE}/issue/A-1/changelog", json={"values": [], "total": 0})
        pages = list(client().changelog("A-1", page_size=50))
        assert pages == [{"values": [], "total": 0}]
        assert "maxResults=50" in mock.calls[0].request.url


def test_import_row_opens_its_history(qapp, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))

    from jirio.app import HISTORY, MainWindow
    from jirio.importer import ImportResult, ImportRow

    window = MainWindow()
    loaded = []
    monkeypatch.setattr(window, "load_history", lambda: loaded.append(window.history_input.text()))
    try:
        window.rows = [ImportRow("OLD-1", "a"), ImportRow("OLD-2", "b")]
        window.table.setRowCount(2)

        window.open_row_history(0)  # create mode, nothing created yet: source keys aren't used
        assert loaded == []

        window._show_import_results(
            [ImportResult(window.rows[0], "NEW-7"), ImportResult(window.rows[1], "", "bad")]
        )
        window.open_row_history(0)
        assert loaded == ["NEW-7"]
        assert window.stack.currentIndex() == HISTORY

        window.mode_update.setChecked(True)
        window.open_row_history(1)  # update mode: the row's key is the issue
        assert loaded == ["NEW-7", "OLD-2"]
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
