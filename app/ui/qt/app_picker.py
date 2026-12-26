"""Choosing the apps a sitting allows, without typing executable names.

He asked how to exclude an app from a sitting, was told to type `code.exe` into
a comma-separated field, and said "make it easier". The field is now what it
should have been: the allowed apps as chips he can remove with one click, and a
picker that lists what is running with its real name and icon.

Only running processes are listed. That is the honest list: it is what the app
can see, with the icon it can actually read, and it is what he is looking at
when he decides. Anything not running right now is one typed name away, which
stays as the fallback rather than the main path. An app already listed is kept
and shown even when it is not running, so nothing he chose disappears.
"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from app.core.rules.matcher import normalize_executable
from app.i18n import tr
from app.ui.qt.icons import (IconCache, executable_icon_key,
                             running_executable_paths, resolve_executable)

__all__ = ["AppChips", "FlowLayout", "running_choices"]

#: Qt's "no maximum": what a chip's width limit is before the field sets one.
_NO_LIMIT = 16777215


class FlowLayout(QLayout):
    """Lays chips out in reading order and wraps to the next line.

    A row of QHBoxLayout chips runs off the edge of the form once a sitting
    allows more than three or four apps, and the dialog cannot scroll
    sideways. Wrapping keeps every chip visible and clickable at any count.

    Reading order means the layout direction: in Arabic the first chip starts
    at the right edge and the row fills leftwards. The minimum width is the
    widest chip's *minimum*, not its natural width, so the field can always
    shrink to the column it is given and the chips elide instead of hanging
    outside it.
    """

    def __init__(self, parent: QWidget | None = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802 - Qt's own name
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802 - Qt's own name
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802 - Qt's own name
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientations:  # noqa: N802
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt's own name
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - Qt's own name
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt's own name
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt's own name
        size = QSize()
        for item in self._items:
            if item.isEmpty():
                continue
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(),
                            margins.top() + margins.bottom())

    def _rtl(self) -> bool:
        parent = self.parentWidget()
        return parent is not None and parent.layoutDirection() == Qt.RightToLeft

    @staticmethod
    def _hint(item) -> QSize:
        """What the item wants, never more than it is allowed to take."""
        hint = item.sizeHint()
        limit = item.maximumSize().width()
        if limit > 0:
            hint.setWidth(min(hint.width(), limit))
        return hint

    def _layout(self, rect: QRect, *, apply: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(),
                             -margins.right(), -margins.bottom())
        rtl = self._rtl()
        cursor = area.right() if rtl else area.x()
        y, line_height = area.y(), 0
        for item in self._items:
            if item.isEmpty():
                # A chip parked in the pool while its app is not allowed: it
                # keeps its place in the pool, not in the row.
                continue
            hint = self._hint(item)
            width, height = hint.width(), hint.height()
            if rtl:
                if cursor - width < area.x() and line_height > 0:
                    cursor = area.right()
                    y += line_height + self._spacing
                    line_height = 0
                left = cursor - width + 1
                if apply:
                    item.setGeometry(QRect(QPoint(left, y), hint))
                cursor = left - self._spacing - 1
            else:
                if cursor + width > area.right() + 1 and line_height > 0:
                    cursor = area.x()
                    y += line_height + self._spacing
                    line_height = 0
                if apply:
                    item.setGeometry(QRect(QPoint(cursor, y), hint))
                cursor += width + self._spacing
            line_height = max(line_height, height)
        return y + line_height - rect.y() + margins.bottom()


def _ticked(name: str, on: bool) -> str:
    """The tick lives in the words: the menu's own check mark is not drawn."""
    return f"✓  {name}" if on else f"     {name}"


def running_choices(icons: IconCache | None = None) -> list[tuple[str, str, QIcon]]:
    """(exe name, path, icon) for what is running now, sorted by name."""
    out: list[tuple[str, str, QIcon]] = []
    for exe, path in sorted(running_executable_paths().items()):
        try:
            name = normalize_executable(exe)
        except ValueError:  # not something a sitting could name; skip it
            continue
        icon = QIcon()
        if icons is not None:
            key = executable_icon_key(path, exe)
            pixmap = icons.get(key) or icons.store_executable(key, path)
            if pixmap is not None:
                icon = QIcon(pixmap)
        out.append((name, path, icon))
    return out


class _AppChip(QPushButton):
    """One allowed app: its name, its icon, and one click to drop it.

    A chip is configured and reused, never thrown away: removing one from the
    row and deleting it while it is still a child of the row's layout left Qt
    holding a layout item for a destroyed widget, and the next event loop
    crashed on it. A pool of chips costs less than a rebuild anyway.
    """

    #: What the chip needs at its smallest: the close mark, its padding and a
    #: couple of characters. It is the floor the field is allowed to shrink to,
    #: so a long executable name can never push the widget out of its column.
    MIN_WIDTH = 64
    #: Room the close mark and the button's own padding take from the text.
    CLOSE_WIDTH = 34

    def __init__(self, on_remove) -> None:
        super().__init__()
        self.setObjectName("Chip")
        self.setProperty("role", "muted")
        self.setCursor(Qt.PointingHandCursor)
        self._on_remove = on_remove
        self._app = ""
        self._room = 0
        # A button's default policy makes its own size hint its minimum, which
        # would hand the field a floor as wide as the longest name. Preferred
        # lets it shrink to its minimum hint, and the row wraps or elides there.
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.clicked.connect(self._clicked)

    @property
    def app(self) -> str:
        return self._app

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt's own name
        return QSize(self.MIN_WIDTH, super().minimumSizeHint().height())

    def set_room(self, width: int) -> None:
        """The most this chip may take, so its name can be elided to fit."""
        self._room = max(0, int(width))
        self.setMaximumWidth(self._room or _NO_LIMIT)
        self._apply_text()

    def set_app(self, executable: str, icon: QIcon | None) -> None:
        self._app = executable
        self.setToolTip(tr("study.apps_remove", app=executable))
        self.setIcon(icon or QIcon())
        if icon is not None:
            self.setIconSize(QSize(16, 16))
        self._apply_text()

    def _apply_text(self) -> None:
        """The name, elided to the room the chip has; the × always survives."""
        name = self._app
        room = self._room or _NO_LIMIT
        text = f"{name}  ×"
        metrics = self.fontMetrics()
        budget = room - self.CLOSE_WIDTH
        if budget > 0 and metrics.horizontalAdvance(text) > budget:
            text = f"{metrics.elidedText(name, Qt.ElideRight, budget)}  ×"
        self.setText(text)

    def _clicked(self) -> None:
        if self._app:
            self._on_remove(self._app)


class AppChips(QWidget):
    """The allowed apps: chips, a picker, and a typed fallback."""

    changed = Signal()

    def __init__(self, executables: Iterable[str] = (), parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icons = IconCache()
        self._values: list[str] = []
        #: Every chip widget ever built for this field, and the ones on show.
        self._pool: list[_AppChip] = []
        self._shown: list[_AppChip] = []
        for item in executables:
            self._remember(str(item))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        self.chip_row = FlowLayout(spacing=6)
        outer.addLayout(self.chip_row)
        outer.setSizeConstraint(QVBoxLayout.SetMinimumSize)
        self.empty_label = QLabel(tr("study.apps_none"))
        self.empty_label.setObjectName("Hint")
        outer.addWidget(self.empty_label)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.pick_button = QPushButton(tr("study.apps_pick"))
        self.pick_button.setObjectName("Ghost")
        self.pick_button.setCursor(Qt.PointingHandCursor)
        self.pick_button.clicked.connect(self.open_picker)
        row.addWidget(self.pick_button)
        self.type_button = QPushButton(tr("study.apps_type"))
        self.type_button.setObjectName("Ghost")
        self.type_button.setCursor(Qt.PointingHandCursor)
        self.type_button.clicked.connect(self.show_typed)
        row.addWidget(self.type_button)
        row.addStretch(1)
        outer.addLayout(row)
        # The typed name gets its own line, so a field appearing does not shove
        # the two buttons around mid-dialog.
        self.typed = QLineEdit()
        self.typed.setPlaceholderText(tr("study.apps_type_hint"))
        self.typed.setVisible(False)
        self.typed.returnPressed.connect(self.add_typed)
        outer.addWidget(self.typed)

        self._rebuild()

    # ------------------------------------------------------------------ data
    def values(self) -> tuple[str, ...]:
        return tuple(self._values)

    def set_values(self, executables: Iterable[str]) -> None:
        self._values = []
        for item in executables:
            self._remember(str(item))
        self._rebuild()

    def _remember(self, executable: str) -> None:
        # The sitting stores the canonical name (`code.exe`, never `code` or a
        # full path), so the chips and the picker compare the same thing the
        # matcher will compare when the sitting runs.
        try:
            name = normalize_executable(executable)
        except ValueError:
            return
        if name not in {value.lower() for value in self._values}:
            self._values.append(name)

    def add(self, executable: str) -> None:
        before = len(self._values)
        self._remember(executable)
        if len(self._values) != before:
            self._rebuild()
            self.changed.emit()

    def remove(self, executable: str) -> None:
        self._values = [value for value in self._values
                        if value.lower() != executable.lower()]
        self._rebuild()
        self.changed.emit()

    # ------------------------------------------------------------------- ui
    def _rebuild(self) -> None:
        """Draw the allowed apps, reusing the chips that are already there.

        Adding or removing an app configures a chip and parks the rest; no
        widget is created or destroyed by a change, so a chip can never be
        deleted out from under the layout that is holding it.
        """
        while len(self._pool) < len(self._values):
            chip = _AppChip(self.remove)
            self._pool.append(chip)
            self.chip_row.addWidget(chip)
        room = self._room()
        for chip, executable in zip(self._pool, self._values):
            chip.set_app(executable, self._icon(executable))
            chip.set_room(room)
            chip.setVisible(True)
        for chip in self._pool[len(self._values):]:
            chip.setVisible(False)
        self._shown = self._pool[:len(self._values)]
        self.empty_label.setVisible(not self._values)
        self.chip_row.invalidate()
        self.updateGeometry()
        self._fit_height()

    def chip(self, executable: str):
        """The chip for one allowed app, or None when it is not allowed."""
        try:
            name = normalize_executable(executable)
        except ValueError:
            return None
        for widget in self._shown:
            if widget.app == name:
                return widget
        return None

    def chip_widgets(self) -> list:
        """The chips on show, in the order they are drawn."""
        return list(self._shown)

    def _room(self) -> int:
        """How wide one chip may be: the field's own width, never more."""
        return max(_AppChip.MIN_WIDTH, self.width())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt's own name
        super().resizeEvent(event)
        room = self._room()
        for chip in self._shown:
            chip.set_room(room)
        self._fit_height()

    def _fit_height(self) -> None:
        """Ask the wrapping layout how tall it is at this width.

        QFormLayout asks a row for a single height hint and never re-asks after
        a width change, so a row of chips that grows a second line would be cut
        off. Setting the minimum here keeps every line inside the dialog.
        """
        if not self._values:
            self.setMinimumHeight(0)
            return
        self.setMinimumHeight(self.chip_row.heightForWidth(max(self.width(), 240)))

    def _icon(self, executable: str) -> QIcon | None:
        """The app's own icon, read once and cached in the profile."""
        path = resolve_executable(executable, running_executable_paths())
        if not path:
            return None
        key = executable_icon_key(path, executable)
        pixmap = self._icons.get(key) or self._icons.store_executable(key, path)
        return QIcon(pixmap) if pixmap is not None else None

    def _pick(self, action, executable: str, on: bool) -> None:
        """A tick in the popup adds the app; clearing it drops the app."""
        if on:
            self.add(executable)
        else:
            self.remove(executable)
        action.setText(_ticked(executable, on))

    def show_typed(self) -> None:
        self.typed.setVisible(True)
        self.typed.setFocus()

    def add_typed(self) -> None:
        text = self.typed.text().strip()
        if not text:
            return
        # A pasted path is accepted as its own name: that is what the rules and
        # the matcher compare against.
        name = text.replace("\\", "/").rsplit("/", 1)[-1]
        self.add(name)
        self.typed.clear()
        self.typed.setVisible(False)

    def open_picker(self) -> QMenu:
        """One popup, what is running now, ticked and unticked in place."""
        menu = self.picker_menu()
        menu.exec(self.pick_button.mapToGlobal(self.pick_button.rect().bottomLeft()))
        return menu

    def picker_menu(self) -> QMenu:
        """The popup's contents, built without opening it (tests read it)."""
        menu = QMenu(self)
        choices = running_choices(self._icons)
        if not choices:
            action = menu.addAction(tr("study.apps_none_running"))
            action.setEnabled(False)
        else:
            allowed = {value.lower() for value in self._values}
            for exe, _path, icon in choices:
                name = normalize_executable(exe)
                action = menu.addAction(icon, _ticked(name, name in allowed))
                action.setCheckable(True)
                action.setChecked(name in allowed)
                action.toggled.connect(
                    lambda on, picked=name, item=action:
                    self._pick(item, picked, on))
        menu.addSeparator()
        menu.addAction(tr("study.apps_type"), self.show_typed)
        return menu
