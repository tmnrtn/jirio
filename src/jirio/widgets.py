"""The building blocks of the window: labels and buttons in a theme role,
cards, segmented controls, choice cards and a flow layout for chips. The same
pieces as confluio's, so the two apps look and behave alike."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QToolButton,
    QWidget,
    QWidgetItem,
)

from . import icons, theme


def label(text: str = "", role: str | None = None, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    if wrap:  # a wrapped label otherwise reports a one-line height in some layouts
        widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return widget


def button(text: str, kind: str = "secondary", icon: str | None = None) -> QPushButton:
    widget = QPushButton(text)
    widget.setProperty("kind", kind)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon:
        role = {"primary": "on_accent", "link": "accent"}.get(kind, "text2")
        icons.set_icon(widget, icon, role)
    return widget


def icon_button(icon: str, name: str, role: str = "muted") -> QToolButton:
    """A small icon-only button; name is what screen readers say and the tooltip."""
    widget = QToolButton()
    widget.setProperty("kind", "icon")
    widget.setToolTip(name)
    widget.setAccessibleName(name)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    icons.set_icon(widget, icon, role, 16, 2)
    return widget


def card() -> QFrame:
    frame = QFrame()
    frame.setProperty("card", True)
    return frame


def divider() -> QFrame:
    line = QFrame()
    line.setProperty("divider", True)
    line.setFixedHeight(1)
    return line


def tile(icon: str, tone: str = "neutral", size: int = 32) -> QLabel:
    """An icon on a tinted square, as at the start of a list row."""
    widget = QLabel()
    widget.setFixedSize(size, size)
    widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
    set_tile(widget, icon, tone)
    return widget


TILE_ICON_ROLE = {
    "neutral": "text2",
    "accent": "on_accent_tint",
    "success": "success",
    "warning": "warning",
    "danger": "danger",
}


def set_tile(widget: QLabel, icon: str, tone: str) -> None:
    theme.set_prop(widget, "tile", tone)
    thick = 2.4 if icon in ("check", "x") else 1.8
    icons.set_icon(widget, icon, TILE_ICON_ROLE[tone], widget.width() // 2, thick)


def badge(text: str = "", kind: str = "neutral") -> QLabel:
    widget = QLabel(text)
    widget.setProperty("badge", kind)
    widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return widget


def set_badge(widget: QLabel, text: str, kind: str) -> None:
    widget.setText(text)
    widget.setVisible(bool(text))
    theme.set_prop(widget, "badge", kind)


def _transparent(widget: QWidget) -> QWidget:
    widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return widget


def _bold_width(widget: QWidget, text: str) -> int:
    font = QFont(widget.font())
    font.setWeight(QFont.Weight.Bold)
    return QFontMetrics(font).horizontalAdvance(text)


class CountButton(QPushButton):
    """A button with an icon, a label and a count pill (hidden at 0): the
    header's tabs and Activity button."""

    def __init__(self, text: str, icon: str, kind: str = "nav"):
        super().__init__()
        self.setProperty("kind", kind)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._text = text
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 12, 0)
        row.setSpacing(8)
        self.icon_label = _transparent(QLabel())
        self.text_label = _transparent(label(text, "secondary"))
        self.count_label = _transparent(label("", "count"))
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_label.setMinimumWidth(20)
        self.count_label.setFixedHeight(18)
        self.count_label.hide()
        row.addWidget(self.icon_label)
        row.addWidget(self.text_label)
        row.addWidget(self.count_label)
        self._icon = icon
        self.toggled.connect(self._restyle)
        self._restyle()
        self.setAccessibleName(text)

    def _restyle(self) -> None:
        on = self.isChecked()
        theme.set_prop(self.text_label, "role", "strong" if on else "secondary")
        icons.set_icon(self.icon_label, self._icon, "text" if on else "text2")
        self._fit()

    def set_count(self, count: int, tone: str = "") -> None:
        self.count_label.setText(str(count))
        self.count_label.setVisible(count > 0)
        theme.set_prop(self.count_label, "tone", tone)
        self.setAccessibleName(f"{self._text}, {count}" if count else self._text)
        self._fit()

    def _fit(self) -> None:
        self.setMinimumWidth(self.layout().sizeHint().width())

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        hint = self.layout().sizeHint()
        return QSize(hint.width(), max(hint.height(), 32))


class ConnectionChip(QPushButton):
    """The header's connection status, which opens the connection form."""

    def __init__(self):
        super().__init__()
        self.setProperty("kind", "chip")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 10, 0)
        row.setSpacing(8)
        self.dot = _transparent(label("", "dot"))
        self.dot.setFixedSize(8, 8)
        self.site = _transparent(label("", "strong"))
        self.who = _transparent(label("", "muted"))
        self.chevron = _transparent(QLabel())
        icons.set_icon(self.chevron, "chevron-down", "muted", 14, 2)
        for widget in (self.dot, self.site, self.who, self.chevron):
            row.addWidget(widget)

    def set_state(self, tone: str, site: str, who: str = "", tip: str = "") -> None:
        theme.set_prop(self.dot, "tone", tone)
        self.site.setText(site)
        self.who.setText(who)
        self.who.setVisible(bool(who))
        self.setToolTip(tip)
        self.setAccessibleName(f"Connection: {site} {who}. {tip}".strip())
        self.setMinimumWidth(self.layout().sizeHint().width())

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        hint = self.layout().sizeHint()
        return QSize(hint.width(), 34)


class Segmented(QFrame):
    """Two or more exclusive choices drawn as one control."""

    changed = Signal(int)

    def __init__(self, choices: list[str], name: str = ""):
        super().__init__()
        self.setProperty("segmented", True)
        self.setAccessibleName(name)
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self.group = QButtonGroup(self)
        self.buttons: list[QPushButton] = []
        for i, text in enumerate(choices):
            choice = button(text, "segment")
            choice.setCheckable(True)
            choice.setMinimumWidth(_bold_width(choice, text) + 28)  # it's bold when checked
            self.group.addButton(choice, i)
            self.buttons.append(choice)
            row.addWidget(choice)
        self.buttons[0].setChecked(True)
        self.group.idToggled.connect(lambda i, on: on and self.changed.emit(i))

    def index(self) -> int:
        return self.group.checkedId()

    def set_index(self, index: int) -> None:
        self.buttons[index].setChecked(True)


class ChoiceCard(QFrame):
    """A radio button with a description under it, the whole card clickable;
    extra (such as a checkbox) shows inside it."""

    def __init__(self, title: str, description: str, extra: QWidget | None = None):
        super().__init__()
        self.setProperty("choice", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        grid = QGridLayout(self)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(4)
        self.radio = QRadioButton(title)
        font = self.radio.font()
        font.setWeight(font.Weight.DemiBold)
        self.radio.setFont(font)
        self.description = label(description, "secondary", wrap=True)
        self.description.setContentsMargins(26, 0, 0, 0)
        grid.addWidget(self.radio, 0, 0)
        grid.addWidget(self.description, 1, 0)
        if extra is not None:
            extra.setContentsMargins(26, 6, 0, 0)
            grid.addWidget(extra, 2, 0)
        self.radio.toggled.connect(lambda on: theme.set_prop(self, "checked", on))

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.radio.setChecked(True)
        self.radio.setFocus()
        super().mousePressEvent(event)


class FlowLayout(QLayout):
    """Lays its widgets out in rows, wrapping to the next row when one is
    full: for chips."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 8):
        super().__init__(parent)
        self._items: list = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802 (Qt override)
        self._items.append(item)

    def addWidget(self, widget: QWidget) -> None:  # noqa: N802 (Qt override)
        self.addChildWidget(widget)
        self.addItem(QWidgetItem(widget))

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802 (Qt override)
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802 (Qt override)
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def clear(self) -> None:
        """Remove and delete every widget."""
        while self._items:
            widget = self._items.pop().widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.invalidate()

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802 (Qt override)
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt override)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt override)
        return self._place(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 (Qt override)
        super().setGeometry(rect)
        self._place(rect, move=True)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 (Qt override)
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _place(self, rect: QRect, move: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line = area.x(), area.y(), 0
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            if x + hint.width() > area.right() + 1 and line > 0:
                x, y, line = area.x(), y + line + self._spacing, 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line = max(line, hint.height())
        return y + line - rect.y() + margins.bottom()


class ChipBox(QWidget):
    """Chips that wrap onto as many rows as they need. (A flow layout's
    height for its width isn't always asked for inside a scroll area, so the
    box sets its own minimum height as it resizes.)"""

    def __init__(self, spacing: int = 6):
        super().__init__()
        self.flow = FlowLayout(self, spacing)

    def add(self, widget: QWidget) -> None:
        self.flow.addWidget(widget)
        self._fit()

    def clear(self) -> None:
        self.flow.clear()
        self._fit()

    def count(self) -> int:
        return self.flow.count()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        height = self.flow.heightForWidth(max(self.width(), 1))
        if height != self.minimumHeight():
            self.setMinimumHeight(height)
