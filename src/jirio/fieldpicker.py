"""Dialog for choosing (and ordering) the fields to export."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from .exporter import field_token, resolve_fields

ALL_FIELDS = {"id": "*all", "name": "All fields", "custom": False}
ID_ROLE = Qt.ItemDataRole.UserRole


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

        ok_cancel = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_cancel.accepted.connect(self.accept)
        ok_cancel.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(ok_cancel)

        for field_id in resolve_fields(current, self.known):
            self._append_chosen(field_id)
        self._refresh_available()

    def _chosen_ids(self) -> list[str]:
        return [self.chosen.item(i).data(ID_ROLE) for i in range(self.chosen.count())]

    def _append_chosen(self, field_id: str) -> None:
        field = self.by_id.get(field_id)
        text = describe(field) if field else f"{field_id}   (not found on this site)"
        item = QListWidgetItem(text)
        item.setData(ID_ROLE, field_id)
        self.chosen.addItem(item)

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
        """The chosen fields as written in the Fields box."""
        tokens = []
        for field_id in self._chosen_ids():
            field = self.by_id.get(field_id)
            tokens.append(field_token(field, self.known) if field else field_id)
        return tokens
