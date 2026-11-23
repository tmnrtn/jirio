"""Dialog for choosing (and ordering) the fields to export."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from .exporter import field_token
from .fieldspec import is_passthrough, resolve_root, split_entry

ALL_FIELDS = {"id": "*all", "name": "All fields", "custom": False}
ID_ROLE = Qt.ItemDataRole.UserRole  # a plain field: its id
ENTRY_ROLE = Qt.ItemDataRole.UserRole + 1  # anything else: the entry as typed


def describe(field: dict) -> str:
    kind = (field.get("schema") or {}).get("type", "")
    origin = "custom" if field.get("custom") else "system"
    detail = " · ".join(
        p for p in (field["id"], origin if field["id"] != "*all" else "", kind) if p
    )
    return f"{field.get('name') or field['id']}   ({detail})"


class FieldPickerDialog(QDialog):
    """Two lists: every field on the site (filterable) and the chosen ones, in
    export order (the CSV column order)."""

    def __init__(self, known: list[dict], current: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Choose fields to export")
        self.resize(820, 520)
        self.known = sorted(known, key=lambda f: ((f.get("name") or f["id"]).lower(), f["id"]))
        self.by_id = {f["id"]: f for f in [ALL_FIELDS, *self.known]}

        self.filter = QLineEdit(placeholderText="Filter by name, id or type…")
        self.filter.textChanged.connect(self._refresh_available)
        self.available = QListWidget()
        self.available.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.available.itemDoubleClicked.connect(lambda _: self._add())
        self.chosen = QListWidget()
        self.chosen.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.chosen.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.chosen.itemDoubleClicked.connect(lambda _: self._remove())
        self.custom = QLineEdit(placeholderText="Path or labelled entry, e.g. Epic=parent.summary")
        self.custom.setToolTip(
            "parent.summary reads a field of the linked parent issue; fixVersions.name every "
            "version's name.\nPrefix Label= to name the CSV column."
        )
        self.custom.returnPressed.connect(self._add_custom)
        add_custom = QPushButton("Add")
        add_custom.clicked.connect(self._add_custom)
        custom_row = QHBoxLayout()
        custom_row.addWidget(self.custom)
        custom_row.addWidget(add_custom)

        buttons = QVBoxLayout()
        for label, slot in (
            ("Add →", self._add),
            ("← Remove", self._remove),
            ("Move up", lambda: self._move(-1)),
            ("Move down", lambda: self._move(1)),
        ):
            button = QPushButton(label)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        buttons.addStretch()

        grid = QGridLayout()
        grid.addWidget(QLabel(f"Available ({len(self.known)} fields on this site)"), 0, 0)
        grid.addWidget(QLabel("Export, in this order"), 0, 2)
        grid.addWidget(self.filter, 1, 0)
        grid.addWidget(self.available, 2, 0)
        grid.addLayout(buttons, 2, 1)
        grid.addWidget(self.chosen, 1, 2, 2, 1)
        grid.addLayout(custom_row, 3, 2)

        ok_cancel = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_cancel.accepted.connect(self.accept)
        ok_cancel.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(ok_cancel)

        for entry in current:
            self._append_entry(entry)
        self._refresh_available()

    def _chosen_ids(self) -> list[str]:
        ids = (self.chosen.item(i).data(ID_ROLE) for i in range(self.chosen.count()))
        return [i for i in ids if i]

    def _append_entry(self, entry: str) -> None:
        """A plain field by id or name becomes that field; a path, labelled
        entry, passthrough (*all, -field) or unknown name is kept as typed."""
        entry = entry.strip()
        label, token = split_entry(entry)
        if not token:
            return
        plain = not label and "." not in token and not is_passthrough(token)
        if plain or token == "*all":
            field_id, _ = resolve_root(token, [ALL_FIELDS, *self.known])
            if field_id:
                if field_id not in self._chosen_ids():
                    self._append_chosen(field_id)
                return
        note = "" if is_passthrough(token) else self._entry_note(token)
        item = QListWidgetItem(f"{entry}   ({note})" if note else entry)
        item.setData(ENTRY_ROLE, entry)
        self.chosen.addItem(item)

    def _entry_note(self, token: str) -> str:
        root = token.split(".")[0].strip()
        field_id, why = resolve_root(root, self.known)
        if not field_id:
            return why
        field = self.by_id[field_id]
        return f"path into {field.get('name') or field_id}" if "." in token else field_id

    def _append_chosen(self, field_id: str) -> None:
        item = QListWidgetItem(describe(self.by_id[field_id]))
        item.setData(ID_ROLE, field_id)
        self.chosen.addItem(item)

    def _add_custom(self) -> None:
        for entry in self.custom.text().split(","):
            self._append_entry(entry)
        self.custom.clear()
        self._refresh_available()

    def _refresh_available(self) -> None:
        needle = self.filter.text().strip().lower()
        chosen = set(self._chosen_ids())
        self.available.clear()
        for field in [ALL_FIELDS, *self.known]:
            text = describe(field)
            if field["id"] in chosen or (needle and needle not in text.lower()):
                continue
            item = QListWidgetItem(text)
            item.setData(ID_ROLE, field["id"])
            self.available.addItem(item)

    def _add(self) -> None:
        for item in self.available.selectedItems():
            self._append_chosen(item.data(ID_ROLE))
        self._refresh_available()

    def _remove(self) -> None:
        for item in self.chosen.selectedItems():
            self.chosen.takeItem(self.chosen.row(item))
        self._refresh_available()

    def _move(self, step: int) -> None:
        rows = sorted((self.chosen.row(i) for i in self.chosen.selectedItems()), reverse=step > 0)
        stuck: set[int] = set()  # selected rows already at the edge keep their order
        for row in rows:
            target = row + step
            if not 0 <= target < self.chosen.count() or target in stuck:
                stuck.add(row)
                continue
            self.chosen.insertItem(target, self.chosen.takeItem(row))
            self.chosen.item(target).setSelected(True)

    def selected_tokens(self) -> list[str]:
        """The chosen entries as written in the Fields box."""
        tokens = []
        for i in range(self.chosen.count()):
            item = self.chosen.item(i)
            field_id = item.data(ID_ROLE)
            tokens.append(
                field_token(self.by_id[field_id], self.known) if field_id else item.data(ENTRY_ROLE)
            )
        return tokens
